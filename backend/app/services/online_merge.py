from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session, joinedload

from app.models.entities import Material, Order, OrderLine, Tray, TrayInventory
from app.services.heuristic_optimizer import SAFE_CAPACITY, TraySnapshot, can_fit_additional_qty, tray_total_volume


def _load_available_trays(db: Session) -> list[Tray]:
    return (
        db.query(Tray)
        .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
        .filter(Tray.location_status == "ASRS", Tray.biz_status == "AVAL", Tray.manual_locked == False)
        .order_by(Tray.tray_code.asc())
        .all()
    )


def _tray_snapshot(tray: Tray) -> TraySnapshot:
    return TraySnapshot(
        tray_code=tray.tray_code,
        location_status=tray.location_status,
        biz_status=tray.biz_status,
        manual_locked=tray.manual_locked,
        inventories={
            inv.material.material_code: inv.qty for inv in tray.inventories if inv.qty > 0
        },
    )


def _suggestions_from_pairs(
    snapshots: list[TraySnapshot],
    material_map: dict[str, Material],
    candidate_pairs: list[tuple[TraySnapshot, TraySnapshot]],
    limit: int = 5,
) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    for left, right in candidate_pairs:
        if left.tray_code == right.tray_code:
            continue
        if not right.inventories:
            continue
        # 检查所有材料能否合并
        ok = True
        for mat_code, qty in right.inventories.items():
            if not can_fit_additional_qty(left, material_map, mat_code, qty):
                ok = False
                break
        if not ok:
            continue
        left_vol = tray_total_volume(left, material_map)
        right_vol = tray_total_volume(right, material_map)
        suggestions.append({
            "source_tray_code": right.tray_code,
            "target_tray_code": left.tray_code,
            "materials": [
                {"material_code": c, "qty": q} for c, q in sorted(right.inventories.items())
            ],
            "released_trays": 1,
            "target_load_percent": round((left_vol + right_vol) / SAFE_CAPACITY * 100, 2),
        })
    suggestions.sort(key=lambda item: (-item["released_trays"], -item["target_load_percent"]))
    return suggestions[:limit]


def get_merge_suggestions(db: Session, mode: str = "kit", limit: int = 5) -> list[dict[str, Any]]:
    trays = _load_available_trays(db)
    materials = db.query(Material).all()
    material_map = {m.material_code: m for m in materials}
    snapshots = [_tray_snapshot(t) for t in trays if _tray_snapshot(t).inventories]
    snapshot_by_code = {s.tray_code: s for s in snapshots}

    # ================================================================
    # Mode "kit" — 齐套合并：同一订单的物料尽量合到一个托盘
    # ================================================================
    if mode == "kit":
        from datetime import datetime, timedelta, timezone

        orders = db.query(Order).options(joinedload(Order.lines).joinedload(OrderLine.material)).all()

        # 过滤：仅保留预计开工时间在3天内的订单
        now = datetime.utcnow()
        cutoff = now + timedelta(days=3)
        active_orders = [
            o for o in orders
            if o.start_time is not None and o.start_time <= cutoff
        ]

        # 按订单建托盘-物料索引
        order_tray_mats: dict[str, dict[str, set[str]]] = {}

        for tray in trays:
            tray_mats = {inv.material.material_code for inv in tray.inventories if inv.qty > 0}
            for order in active_orders:
                order_mats = {line.material.material_code for line in order.lines}
                if tray_mats & order_mats:
                    order_tray_mats.setdefault(order.order_code, {})[tray.tray_code] = tray_mats & order_mats

        # 对每个订单，找可合并的托盘对
        candidate_pairs: list[tuple[TraySnapshot, TraySnapshot]] = []
        for ocode, tray_mats in order_tray_mats.items():
            tray_codes = list(tray_mats)
            for i in range(len(tray_codes)):
                for j in range(i + 1, len(tray_codes)):
                    left = snapshot_by_code.get(tray_codes[i])
                    right = snapshot_by_code.get(tray_codes[j])
                    if left and right:
                        candidate_pairs.append((left, right))

        return _suggestions_from_pairs(snapshots, material_map, candidate_pairs, limit)

    # ================================================================
    # Mode "general" — 通用合并：非齐套（无需求）物料尽量合到一个托盘
    # ================================================================
    else:
        no_demand_codes = {m.material_code for m in materials if not m.is_key}

        # 找出只含通用物料的托盘
        general_trays = []
        for s in snapshots:
            if s.inventories and set(s.inventories).issubset(no_demand_codes):
                general_trays.append(s)

        # 所有通用托盘两两配对
        candidate_pairs: list[tuple[TraySnapshot, TraySnapshot]] = []
        for i in range(len(general_trays)):
            for j in range(i + 1, len(general_trays)):
                candidate_pairs.append((general_trays[i], general_trays[j]))

        return _suggestions_from_pairs(snapshots, material_map, candidate_pairs, limit)


def execute_merge_suggestions(db: Session, selection: list[dict[str, str]]) -> dict[str, Any]:
    applied = 0
    for item in selection:
        source = db.query(Tray).filter(Tray.tray_code == item["source_tray_code"]).first()
        target = db.query(Tray).filter(Tray.tray_code == item["target_tray_code"]).first()
        if source is None or target is None:
            continue
        if source.location_status != "ASRS" or source.biz_status != "AVAL" or source.manual_locked:
            continue
        if target.location_status != "ASRS" or target.biz_status != "AVAL" or target.manual_locked:
            continue

        source_map = {r.material_id: r for r in source.inventories if r.qty > 0}
        target_map = {r.material_id: r for r in target.inventories if r.qty > 0}

        material_rows = db.query(Material).filter(
            Material.id.in_(set(source_map) | set(target_map))
        ).all()
        mat_by_id = {r.id: r for r in material_rows}
        mat_by_code = {r.material_code: r for r in material_rows}

        source_snap = TraySnapshot(
            tray_code=source.tray_code, location_status=source.location_status,
            biz_status=source.biz_status, manual_locked=source.manual_locked,
            inventories={mat_by_id[mid].material_code: r.qty for mid, r in source_map.items()},
        )
        target_snap = TraySnapshot(
            tray_code=target.tray_code, location_status=target.location_status,
            biz_status=target.biz_status, manual_locked=target.manual_locked,
            inventories={mat_by_id[mid].material_code: r.qty for mid, r in target_map.items()},
        )

        # 逐物料检查容量
        ok = True
        for mat_code, qty in source_snap.inventories.items():
            if not can_fit_additional_qty(target_snap, mat_by_code, mat_code, qty):
                ok = False
                break
        if not ok:
            continue

        # 执行合并
        for material_id, src_inv in source_map.items():
            if material_id in target_map:
                target_map[material_id].qty = target_map[material_id].qty + src_inv.qty
            else:
                db.add(TrayInventory(tray_id=target.id, material_id=material_id, qty=src_inv.qty))
            src_inv.qty = 0

        source.biz_status = "AVAL"
        source.manual_locked = False
        applied += 1

    db.commit()
    return {"applied_count": applied}
