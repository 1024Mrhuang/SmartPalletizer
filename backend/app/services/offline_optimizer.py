from __future__ import annotations

import csv
import json
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pulp import LpBinary, LpContinuous, LpMinimize, LpProblem, LpStatus, LpVariable, PULP_CBC_CMD, lpSum, value
from sqlalchemy.orm import Session, joinedload

from app.core.database import SessionLocal
from app.core.tasks import task_registry
from app.models.entities import Inbound, Material, OfflineOptimizationRun, Order, OrderLine, Task, Tray, TrayInventory
from app.services.heuristic_optimizer import SAFE_CAPACITY, TraySnapshot, build_tray_snapshots, is_available_tray, solve_heuristic_optimization

DEFAULT_TRANSFER_PENALTY = 0.01
DEFAULT_SOLVER_TIME_LIMIT = 60
POSITIVE_EPSILON = 1e-4


@dataclass
class SolverConfig:
    solver: str = "mip"
    transfer_penalty: float = DEFAULT_TRANSFER_PENALTY
    solver_time_limit: int = DEFAULT_SOLVER_TIME_LIMIT
    candidate_tray_limit: int | None = None
    order_weights: dict[str, float] = field(default_factory=dict)


def create_run_record(db: Session, task_id: str) -> OfflineOptimizationRun:
    run = OfflineOptimizationRun(task_id=task_id, status="PENDING")
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def run_offline_optimization(
    task_id: str,
    solver: str = "mip",
    config_data: dict[str, Any] | None = None,
) -> None:
    db = SessionLocal()
    try:
        task_registry.update(task_id, status="RUNNING", progress=5, message="加载仓库数据")
        run = db.query(OfflineOptimizationRun).filter(OfflineOptimizationRun.task_id == task_id).first()
        if run is None:
            return

        materials = db.query(Material).all()
        material_map = {item.material_code: item for item in materials}
        orders = db.query(Order).options(joinedload(Order.lines).joinedload(OrderLine.material)).all()
        inbounds = db.query(Inbound).options(joinedload(Inbound.material)).all()
        trays = (
            db.query(Tray)
            .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
            .all()
        )

        if not inbounds:
            task_registry.update(task_id, status="SUCCEEDED", progress=100, message="无待入库物料", result={"tasks": [], "summary": {"inbound_count": 0, "new_tray_count": 0, "material_type_count": 0, "generated_task_count": 0}})
            run.status = "SUCCEEDED"
            run.summary_json = json.dumps({"status": "SUCCEEDED", "tasks": [], "summary": {"inbound_count": 0, "new_tray_count": 0, "material_type_count": 0, "generated_task_count": 0}}, ensure_ascii=False)
            db.commit()
            db.close()
            return

        run.status = "RUNNING"
        db.commit()
        task_registry.update(task_id, progress=15, message="计算订单净需求缺口")

        # ================================================================
        # 启发式算法：订单级集合覆盖 + 容量约束装箱
        #
        # 目标函数（等价于 MIP 的 min Σ Σ weight_order * y_order_tray）：
        #   最小化每个订单占用的新托盘数
        #
        # 算法流程：
        #   Phase 1: 已有库存按订单顺序分配，扣减得到各订单净缺口
        #   Phase 2: 按订单逐个组盘 — 同一订单的净缺物料优先放入同一托盘
        #            剩余空间允许其他订单物料共用（托盘共享不惩罚）
        #   Phase 3: 无需求物料单独托盘
        # ================================================================

        # 已有立库可用库存（仅ASRS+AVAL+未锁定）
        existing_supply: dict[str, float] = {}
        for tray in trays:
            if tray.location_status != "ASRS" or tray.biz_status != "AVAL" or tray.manual_locked:
                continue
            for inv in tray.inventories:
                existing_supply[inv.material.material_code] = existing_supply.get(inv.material.material_code, 0) + inv.qty

        # 入库物料池
        inbound_pool: dict[str, int] = {}
        for inbound in inbounds:
            code = inbound.material.material_code
            inbound_pool[code] = inbound_pool.get(code, 0) + int(inbound.qty)

        # Phase 1: 已有库存逐订单分配 → 净缺口
        remaining_existing = dict(existing_supply)
        order_shortfall: list[tuple[str, dict[str, float], float]] = []  # [(order_code, {mat: qty}, total_volume)]

        for order in orders:
            shortfall: dict[str, float] = {}
            total_vol = 0.0
            for line in order.lines:
                code = line.material.material_code
                mat = material_map.get(code)
                if mat is None or not mat.is_key:
                    continue
                qty = line.qty
                covered = min(qty, remaining_existing.get(code, 0))
                remaining_existing[code] = remaining_existing.get(code, 0) - covered
                net = qty - covered
                if net > 0:
                    shortfall[code] = shortfall.get(code, 0) + net
                    total_vol += net * mat.unit_volume
            if shortfall:
                order_shortfall.append((order.order_code, shortfall, total_vol))

        # 按缺口总体积降序（大订单优先组盘）
        order_shortfall.sort(key=lambda x: x[2], reverse=True)

        generated_tasks: list[dict[str, Any]] = []
        tray_counter = 1

        def make_tray_code(idx: int) -> str:
            return f"NEW-{idx:04d}"

        def tray_volume(items: dict[str, int]) -> float:
            return sum(qty * material_map[code].unit_volume for code, qty in items.items())

        def can_add(items: dict[str, int], code: str, qty: int) -> bool:
            return tray_volume(items) + qty * material_map[code].unit_volume <= SAFE_CAPACITY + 1e-6

        # Phase 2: 订单级组盘
        # trays_info: [{items: {mat: qty}, orders: set}] — 每个托盘记录物料和关联订单
        tray_data: list[dict[str, Any]] = []  # {items: {mat: int}, orders: set}

        # 跟踪每个订单已经分配到哪些托盘
        order_trays: dict[str, list[int]] = {}

        for order_code, shortfall, _ in order_shortfall:
            # 该订单需要补充的物料，按体积降序（大件优先）
            needed = sorted(shortfall.items(), key=lambda x: material_map[x[0]].unit_volume, reverse=True)
            order_tray_indices: list[int] = []

            for mat_code, need_qty in needed:
                total_need = int(need_qty)
                remaining = total_need
                placed = 0

                # Step A: 优先放入该订单已有的托盘
                for idx in order_tray_indices:
                    if remaining <= 0:
                        break
                    td = tray_data[idx]
                    fit = remaining
                    while fit > 0 and not can_add(td["items"], mat_code, fit):
                        fit -= 1
                    if fit > 0:
                        td["items"][mat_code] = td["items"].get(mat_code, 0) + fit
                        remaining -= fit
                        placed += fit

                # Step B: 仍有剩余 → 尝试放入其他订单的托盘（允许跨订单共用，不增加目标函数）
                if remaining > 0:
                    for idx, td in enumerate(tray_data):
                        if idx in order_tray_indices:
                            continue
                        fit = remaining
                        while fit > 0 and not can_add(td["items"], mat_code, fit):
                            fit -= 1
                        if fit > 0:
                            td["items"][mat_code] = td["items"].get(mat_code, 0) + fit
                            td["orders"].add(order_code)
                            remaining -= fit
                            placed += fit
                            order_tray_indices.append(idx)
                        if remaining <= 0:
                            break

                # Step C: 仍有剩余 → 开新托盘
                while remaining > 0:
                    new_idx = len(tray_data)
                    new_items: dict[str, int] = {}
                    per_tray_max = int(SAFE_CAPACITY / material_map[mat_code].unit_volume) if material_map[mat_code].unit_volume > 0 else remaining
                    fit = min(remaining, per_tray_max)
                    if fit <= 0:
                        fit = remaining
                    new_items[mat_code] = fit
                    tray_data.append({"items": new_items, "orders": {order_code}})
                    order_tray_indices.append(new_idx)
                    remaining -= fit
                    placed += fit

                # 从入库池扣除已组盘的量
                inbound_pool[mat_code] = inbound_pool.get(mat_code, 0) - placed

            order_trays[order_code] = order_tray_indices

        # ================================================================
        # Phase 2B: ALNS 自适应大规模邻域搜索
        #
        # 在贪心初始解基础上，通过破坏-修复循环探索更优解。
        # 目标函数：最小化 Σ|order_trays[order]|（订单-托盘配对总数）
        #
        # 破坏算子（3种）：
        #   random      — 随机移除 K 个托盘
        #   worst_fill  — 移除填充率最低的 K 个托盘
        #   order_scope — 移除某个订单关联的所有托盘
        #
        # 修复算子（2种）：
        #   order_first — 同订单物料优先同盘
        #   volume_first— 大体积物料优先装箱
        #
        # 接受准则：模拟退火（Metropolis）
        # ================================================================
        import random as _random
        import math as _math
        import copy as _copy

        _ALNS_ITERS = 300
        _INIT_TEMP = 5.0
        _COOLING = 0.99
        _DESTROY_RATIO = 0.12

        # 算子权重（自适应调整）
        _destroy_w = {"random": 1.0, "worst_fill": 1.0, "order_scope": 1.0}
        _repair_w = {"order_first": 1.0, "volume_first": 1.0}
        _weight_decay = 0.9
        _score_boost = 1.5

        def _clone_state() -> tuple[list, dict]:
            td = [{"items": dict(t["items"]), "orders": set(t["orders"])} for t in tray_data]
            return td, _rebuild_order_trays(td)

        def _rebuild_order_trays(td: list) -> dict[str, list[int]]:
            ot: dict[str, list[int]] = {}
            for i, t in enumerate(td):
                for o in t["orders"]:
                    ot.setdefault(o, []).append(i)
            return ot

        def _obj(ot: dict) -> int:
            return sum(len(v) for v in ot.values())

        def _tray_vol(items: dict[str, int]) -> float:
            return sum(qty * material_map[code].unit_volume for code, qty in items.items())

        def _can_add(items: dict[str, int], code: str, qty: int) -> bool:
            return _tray_vol(items) + qty * material_map[code].unit_volume <= SAFE_CAPACITY + 1e-6

        def _repack_order_first(td: list, pool: dict[str, int], ot: dict[str, list[int]]) -> list:
            """修复：按订单分组，同订单物料优先同盘"""
            order_mats: dict[str, list[tuple[str, int]]] = {}
            for mat_code, qty in pool.items():
                found = False
                for ocode, indices in ot.items():
                    for i in indices:
                        if i < len(td) and mat_code in td[i]["items"]:
                            order_mats.setdefault(ocode, []).append((mat_code, qty))
                            found = True
                            break
                    if found:
                        break
                if not found:
                    order_mats.setdefault("__orphan__", []).append((mat_code, qty))

            for order_code, materials in order_mats.items():
                mats_sorted = sorted(materials, key=lambda x: material_map[x[0]].unit_volume, reverse=True)
                order_used_trays: list[int] = []
                if order_code != "__orphan__":
                    order_used_trays = ot.get(order_code, [])[:]

                for mat_code, need_qty in mats_sorted:
                    placed = 0
                    to_place = need_qty
                    for i in list(order_used_trays):
                        if i >= len(td) or to_place <= 0:
                            continue
                        fit = to_place
                        while fit > 0 and not _can_add(td[i]["items"], mat_code, fit):
                            fit -= 1
                        if fit > 0:
                            td[i]["items"][mat_code] = td[i]["items"].get(mat_code, 0) + fit
                            td[i]["orders"].add(order_code)
                            to_place -= fit
                            placed += fit
                    if to_place > 0:
                        for i, t in enumerate(td):
                            if i in order_used_trays or to_place <= 0:
                                continue
                            fit = to_place
                            while fit > 0 and not _can_add(t["items"], mat_code, fit):
                                fit -= 1
                            if fit > 0:
                                t["items"][mat_code] = t["items"].get(mat_code, 0) + fit
                                t["orders"].add(order_code)
                                order_used_trays.append(i)
                                to_place -= fit
                                placed += fit
                    while to_place > 0:
                        new_items: dict[str, int] = {}
                        max_fit = int(SAFE_CAPACITY / material_map[mat_code].unit_volume) if material_map[mat_code].unit_volume > 0 else to_place
                        fit = min(to_place, max_fit)
                        if fit <= 0:
                            fit = to_place
                        new_items[mat_code] = fit
                        td.append({"items": new_items, "orders": {order_code}})
                        order_used_trays.append(len(td) - 1)
                        to_place -= fit
                        placed += fit
                    pool[mat_code] = max(0, pool.get(mat_code, 0) - placed)
            return td

        def _repack_volume_first(td: list, pool: dict[str, int], ot: dict[str, list[int]]) -> list:
            """修复：按体积降序，优先放入填充率最低的已有托盘"""
            mats_sorted = sorted(pool.items(), key=lambda x: material_map[x[0]].unit_volume, reverse=True)
            for mat_code, need_qty in mats_sorted:
                placed = 0
                to_place = need_qty
                if to_place <= 0:
                    continue
                candidates = sorted(
                    [(i, _tray_vol(t["items"])) for i, t in enumerate(td)],
                    key=lambda x: x[1],
                )
                for i, _vol in candidates:
                    if to_place <= 0:
                        break
                    fit = to_place
                    while fit > 0 and not _can_add(td[i]["items"], mat_code, fit):
                        fit -= 1
                    if fit > 0:
                        td[i]["items"][mat_code] = td[i]["items"].get(mat_code, 0) + fit
                        to_place -= fit
                        placed += fit
                while to_place > 0:
                    new_items: dict[str, int] = {}
                    max_fit = int(SAFE_CAPACITY / material_map[mat_code].unit_volume) if material_map[mat_code].unit_volume > 0 else to_place
                    fit = min(to_place, max_fit)
                    if fit <= 0:
                        fit = to_place
                    new_items[mat_code] = fit
                    primary_order = "__orphan__"
                    for ocode, indices in ot.items():
                        for idx in indices:
                            if idx < len(td) and mat_code in td[idx]["items"]:
                                primary_order = ocode
                                break
                        if primary_order != "__orphan__":
                            break
                    td.append({"items": new_items, "orders": {primary_order}})
                    to_place -= fit
                    placed += fit
                pool[mat_code] = max(0, pool.get(mat_code, 0) - placed)
            return td

        # 初始解
        _best_td = _copy.deepcopy(tray_data)
        _best_ot = _rebuild_order_trays(_best_td)
        _best_obj = _obj(_best_ot)
        _current_obj = _best_obj
        _temp = _INIT_TEMP

        for _iter in range(_ALNS_ITERS):
            # 轮盘赌选算子
            r = _random.random() * sum(_destroy_w.values())
            cum = 0; _d_op = "random"
            for n, w in _destroy_w.items():
                cum += w
                if r <= cum: _d_op = n; break
            r = _random.random() * sum(_repair_w.values())
            cum = 0; _r_op = "order_first"
            for n, w in _repair_w.items():
                cum += w
                if r <= cum: _r_op = n; break

            td, ot = _clone_state()
            n_destroy = max(1, int(len(td) * _DESTROY_RATIO))
            _pool: dict[str, int] = {}

            # 破坏
            if _d_op == "random":
                indices = _random.sample(range(len(td)), min(n_destroy, len(td)))
            elif _d_op == "worst_fill":
                scored = sorted([(i, _tray_vol(t["items"])) for i, t in enumerate(td) if t["items"]], key=lambda x: x[1])
                indices = [i for i, _v in scored[:n_destroy]]
            else:  # order_scope
                if ot:
                    ocode = _random.choice(list(ot.keys()))
                    indices = list(ot[ocode])
                else:
                    indices = _random.sample(range(len(td)), min(n_destroy, len(td)))

            for i in sorted(set(indices), reverse=True):
                if i >= len(td):
                    continue
                for mat, qty in td[i]["items"].items():
                    _pool[mat] = _pool.get(mat, 0) + qty
                del td[i]

            # 修复
            ot = _rebuild_order_trays(td)
            if _r_op == "order_first":
                td = _repack_order_first(td, _pool, ot)
            else:
                td = _repack_volume_first(td, _pool, ot)

            td = [t for t in td if t["items"]]

            new_ot = _rebuild_order_trays(td)
            new_obj = _obj(new_ot)
            delta = new_obj - _current_obj

            if delta <= 0 or _random.random() < _math.exp(-delta / max(_temp, 1e-6)):
                _current_obj = new_obj
                tray_data, order_trays = td, new_ot
                if new_obj < _best_obj:
                    _best_obj = new_obj
                    _best_td = _copy.deepcopy(td)
                    _best_ot = new_ot
                    _destroy_w[_d_op] += _score_boost
                    _repair_w[_r_op] += _score_boost

            for w in _destroy_w:
                _destroy_w[w] = max(0.1, _destroy_w[w] * _weight_decay)
            for w in _repair_w:
                _repair_w[w] = max(0.1, _repair_w[w] * _weight_decay)
            _temp *= _COOLING

        # 取最优解
        tray_data = _best_td
        order_trays = _best_ot
        task_registry.update(task_id, progress=65, message=f"ALNS优化完成，目标值={_best_obj}")

        # Phase 3: 通用物料合并组盘（非齐套物料，同类可混放，最小化托盘数）
        no_demand = {code for code, mat in material_map.items() if not mat.is_key}
        general_pool: dict[str, int] = {}
        for code in sorted(no_demand):
            qty = inbound_pool.get(code, 0)
            if qty > 0:
                general_pool[code] = int(qty)

        if general_pool:
            # FFD bin packing: 按体积降序，依次尝试放入已有通用托盘或开新盘
            general_trays: list[dict[str, Any]] = []  # {items: {mat: int}}
            sorted_general = sorted(general_pool.items(),
                                    key=lambda x: material_map[x[0]].unit_volume, reverse=True)

            for code, total_qty in sorted_general:
                remaining = total_qty
                while remaining > 0:
                    placed = False
                    # 尝试放入已有通用托盘
                    for gt in general_trays:
                        fit = remaining
                        while fit > 0 and _tray_vol(gt["items"]) + fit * material_map[code].unit_volume > SAFE_CAPACITY + 1e-6:
                            fit -= 1
                        if fit > 0:
                            gt["items"][code] = gt["items"].get(code, 0) + fit
                            remaining -= fit
                            placed = True
                            break
                    if not placed:
                        # 开新通用托盘
                        max_fit = int(SAFE_CAPACITY / material_map[code].unit_volume) if material_map[code].unit_volume > 0 else remaining
                        fit = min(remaining, max_fit)
                        if fit <= 0:
                            fit = remaining
                        general_trays.append({"items": {code: fit}})
                        remaining -= fit
                general_pool[code] = remaining

            # 生成通用托盘任务
            for gt in general_trays:
                if not gt["items"]:
                    continue
                tray_code = make_tray_code(tray_counter)
                tray_counter += 1
                mats_on_tray = list(gt["items"].keys())
                for code in mats_on_tray:
                    mat_qty = gt["items"][code]
                    generated_tasks.append({
                        "task_type": "PUTAWAY",
                        "source_tray_code": None,
                        "target_tray_code": tray_code,
                        "material_code": code,
                        "qty": int(mat_qty),
                        "detail": f"{material_map[code].name}（{code}）通用物料合并至托盘 {tray_code}。",
                        "released_tray": False,
                    })

        # 生成任务清单
        for idx, td in enumerate(tray_data):
            if not td["items"]:
                continue
            tray_code = make_tray_code(tray_counter)
            tray_counter += 1
            td["tray_code"] = tray_code
            mats_on_tray = list(td["items"].keys())
            related_orders = ", ".join(sorted(td["orders"]))
            for code in mats_on_tray:
                mat_qty = td["items"][code]
                generated_tasks.append({
                    "task_type": "PUTAWAY",
                    "source_tray_code": None,
                    "target_tray_code": tray_code,
                    "material_code": code,
                    "qty": int(mat_qty),
                    "detail": f"{material_map[code].name}（{code}）组盘至 {tray_code}，关联订单：{related_orders}。",
                    "released_tray": False,
                })

        new_tray_codes = sorted({t["target_tray_code"] for t in generated_tasks if t.get("target_tray_code")})
        after_count = len(new_tray_codes)

        general_tray_count = len([t for t in generated_tasks if "通用物料" in str(t.get("detail", "")) and t.get("target_tray_code")])
        general_tray_set = {t["target_tray_code"] for t in generated_tasks if "通用物料" in str(t.get("detail", ""))}
        demand_tray_count = after_count - len(general_tray_set)

        # 按订单统计已有/新增托盘
        order_existing_trays: dict[str, set[str]] = {}
        for tray in trays:
            if tray.location_status != "ASRS" or tray.biz_status != "AVAL" or tray.manual_locked:
                continue
            tray_mats = {inv.material.material_code for inv in tray.inventories}
            for order in orders:
                order_mats = {line.material.material_code for line in order.lines}
                if tray_mats & order_mats:
                    order_existing_trays.setdefault(order.order_code, set()).add(tray.tray_code)

        comparisons: list[dict[str, Any]] = []
        for order in orders:
            ocode = order.order_code
            existing_count = len(order_existing_trays.get(ocode, set()))
            order_indices = order_trays.get(ocode, [])
            new_codes = set()
            for i in order_indices:
                tc = tray_data[i].get("tray_code")
                if tc:
                    new_codes.add(tc)
            new_count = len(new_codes)
            comparisons.append({
                "order_code": ocode,
                "existing_tray_count": existing_count,
                "new_tray_count": new_count,
                "total_tray_count": existing_count + new_count,
            })

        result = {
            "solver": "order-centric-heuristic",
            "order_comparisons": comparisons,
            "tasks": generated_tasks,
            "summary": {
                "inbound_count": len(inbounds),
                "new_tray_count": after_count,
                "demand_tray_count": demand_tray_count,
                "general_tray_count": len(general_tray_set),
                "material_type_count": len({t.get("material_code") for t in generated_tasks}),
                "generated_task_count": len(generated_tasks),
            },
        }

        task_registry.update(task_id, progress=85, message="生成托盘任务清单")
        persist_tasks(db, task_id, result["tasks"])

        # 标记入库单为已处理，防止重复优化
        db.query(Inbound).filter(Inbound.status == "PENDING").update({"status": "PROCESSED"})
        db.commit()

        summary = {
            "task_id": task_id,
            "status": "SUCCEEDED",
            "solver": result["solver"],
            "order_comparisons": result["order_comparisons"],
            "tasks": result["tasks"],
            "summary": result["summary"],
        }
        run = db.query(OfflineOptimizationRun).filter(OfflineOptimizationRun.task_id == task_id).first()
        if run is not None:
            run.status = "SUCCEEDED"
            run.summary_json = json.dumps(summary, ensure_ascii=False)
            db.commit()
        task_registry.update(task_id, status="SUCCEEDED", progress=100, message="入库组盘优化完成", result=summary)
    except Exception as exc:
        traceback.print_exc()
        db.rollback()
        run = db.query(OfflineOptimizationRun).filter(OfflineOptimizationRun.task_id == task_id).first()
        if run is not None:
            run.status = "FAILED"
            run.summary_json = json.dumps({"error": str(exc)}, ensure_ascii=False)
            db.commit()
        task_registry.update(task_id, status="FAILED", error=str(exc), message="入库组盘优化失败")
    finally:
        db.close()


def solve_mip_optimization(
    trays: list[Tray],
    orders: list[Order],
    inbounds: list[Inbound],
    material_map: dict[str, Material],
    solver_config: SolverConfig | None = None,
    artifact_prefix: str | None = None,
) -> dict[str, Any]:
    config = solver_config or SolverConfig()
    selected_trays, selection_meta = select_candidate_trays(
        trays,
        orders,
        inbounds,
        material_map,
        config.candidate_tray_limit,
    )
    before_state = build_tray_snapshots(selected_trays)
    active_tray_codes = [tray.tray_code for tray in selected_trays]
    reserve_tray_codes = _build_reserve_tray_codes(selected_trays, inbounds, material_map)
    all_tray_codes = active_tray_codes + reserve_tray_codes
    material_codes = sorted(material_map)
    demand_map = _build_demand_map(orders)
    inbound_map = _build_inbound_map(inbounds)
    initial_inventory = _build_initial_inventory(before_state, material_codes, active_tray_codes)
    supply_map = {
        code: inbound_map.get(code, 0.0) + sum(initial_inventory.get((code, tray_code), 0.0) for tray_code in active_tray_codes)
        for code in material_codes
    }
    no_demand_codes = [code for code, material in material_map.items() if not material.is_key]
    shortage_info = _cap_demand_to_supply(demand_map, supply_map)
    all_fulfilled = len(shortage_info) == 0

    problem = LpProblem("smart_palletizer_offline_mip", LpMinimize)

    q = {
        (material_code, tray_code): LpVariable(f"q__{material_code}__{tray_code}", lowBound=0, cat=LpContinuous)
        for material_code in material_codes
        for tray_code in all_tray_codes
    }
    alloc = {
        (material_code, tray_code): LpVariable(f"alloc__{material_code}__{tray_code}", lowBound=0, cat=LpContinuous)
        for material_code in material_codes
        if inbound_map.get(material_code, 0) > 0
        for tray_code in all_tray_codes
    }
    trans = {
        (material_code, source_tray_code, target_tray_code): LpVariable(
            f"trans__{material_code}__{source_tray_code}__{target_tray_code}",
            lowBound=0,
            cat=LpContinuous,
        )
        for material_code in material_codes
        for source_tray_code in active_tray_codes
        if initial_inventory.get((material_code, source_tray_code), 0) > 0
        for target_tray_code in all_tray_codes
        if source_tray_code != target_tray_code
    }
    x = {
        (order.order_code, material_code, tray_code): LpVariable(
            f"x__{order.order_code}__{material_code}__{tray_code}",
            lowBound=0,
            cat=LpContinuous,
        )
        for order in orders
        for material_code in demand_map[order.order_code]
        for tray_code in all_tray_codes
    }
    y = {
        (order.order_code, tray_code): LpVariable(
            f"y__{order.order_code}__{tray_code}",
            lowBound=0,
            upBound=1,
            cat=LpBinary,
        )
        for order in orders
        for tray_code in all_tray_codes
    }
    u = {
        (material_code, tray_code): LpVariable(
            f"u__{material_code}__{tray_code}",
            lowBound=0,
            upBound=1,
            cat=LpBinary,
        )
        for material_code in no_demand_codes
        for tray_code in all_tray_codes
    }

    for material_code, inbound_qty in inbound_map.items():
        problem += lpSum(alloc[(material_code, tray_code)] for tray_code in all_tray_codes) == inbound_qty

    for material_code in material_codes:
        for source_tray_code in active_tray_codes:
            outgoing = [
                trans[(material_code, source_tray_code, target_tray_code)]
                for target_tray_code in all_tray_codes
                if (material_code, source_tray_code, target_tray_code) in trans
            ]
            if outgoing:
                problem += lpSum(outgoing) <= initial_inventory.get((material_code, source_tray_code), 0.0)

    for material_code in material_codes:
        for tray_code in all_tray_codes:
            incoming = [
                trans[(material_code, source_tray_code, tray_code)]
                for source_tray_code in active_tray_codes
                if (material_code, source_tray_code, tray_code) in trans
            ]
            outgoing = [
                trans[(material_code, tray_code, target_tray_code)]
                for target_tray_code in all_tray_codes
                if (material_code, tray_code, target_tray_code) in trans
            ]
            problem += q[(material_code, tray_code)] == (
                initial_inventory.get((material_code, tray_code), 0.0)
                + alloc.get((material_code, tray_code), 0.0)
                + lpSum(incoming)
                - lpSum(outgoing)
            )

    for order in orders:
        for material_code, qty in demand_map[order.order_code].items():
            problem += lpSum(x[(order.order_code, material_code, tray_code)] for tray_code in all_tray_codes) == qty
            for tray_code in all_tray_codes:
                problem += x[(order.order_code, material_code, tray_code)] <= qty * y[(order.order_code, tray_code)]

    for material_code in material_codes:
        for tray_code in all_tray_codes:
            order_usage = [
                x[(order.order_code, material_code, tray_code)]
                for order in orders
                if (order.order_code, material_code, tray_code) in x
            ]
            if order_usage:
                problem += lpSum(order_usage) <= q[(material_code, tray_code)]

    for tray_code in all_tray_codes:
        problem += lpSum(material_map[material_code].unit_volume * q[(material_code, tray_code)] for material_code in material_codes) <= SAFE_CAPACITY

    for material_code in no_demand_codes:
        big_m = max(supply_map.get(material_code, 0.0), 1.0)
        for tray_code in all_tray_codes:
            problem += q[(material_code, tray_code)] <= big_m * u[(material_code, tray_code)]
            problem += q[(material_code, tray_code)] >= POSITIVE_EPSILON * u[(material_code, tray_code)]

    for tray_code in all_tray_codes:
        if no_demand_codes:
            problem += lpSum(u[(material_code, tray_code)] for material_code in no_demand_codes) <= 1

    for tray_code in all_tray_codes:
        for isolated_code in no_demand_codes:
            for material_code in material_codes:
                if material_code == isolated_code:
                    continue
                big_m = max(supply_map.get(material_code, 0.0), 1.0)
                problem += q[(material_code, tray_code)] <= big_m * (1 - u[(isolated_code, tray_code)])

    order_weights = {
        order.order_code: config.order_weights.get(order.order_code, 1.0)
        for order in orders
    }
    problem += (
        lpSum(order_weights[order.order_code] * y[(order.order_code, tray_code)] for order in orders for tray_code in all_tray_codes)
        + config.transfer_penalty * lpSum(variable for variable in trans.values())
    )

    started_at = time.perf_counter()
    solver = PULP_CBC_CMD(msg=False, timeLimit=config.solver_time_limit)
    status = problem.solve(solver)
    runtime_seconds = round(time.perf_counter() - started_at, 4)
    solver_status = LpStatus[status]
    if solver_status not in {"Optimal", "Not Solved", "Undefined", "Integer Feasible"}:
        raise ValueError(f"MIP solver failed with status {solver_status}.")

    after_state = _extract_solution_state(q, active_tray_codes, reserve_tray_codes)
    affected_materials = set(shortage_info.keys())
    comparisons: list[dict[str, Any]] = []
    for order in orders:
        before_count, before_ok = solve_fixed_order_pallet_minimization(before_state, order, time_limit=config.solver_time_limit)
        after_count = int(round(sum(value(y[(order.order_code, tray_code)]) or 0.0 for tray_code in all_tray_codes)))
        order_fulfilled = not any(line.material.material_code in affected_materials for line in order.lines)
        comparisons.append(
            {
                "order_code": order.order_code,
                "before_pallet_count": before_count,
                "after_pallet_count": after_count,
                "improvement": before_count - after_count,
                "before_fulfilled": before_ok,
                "after_fulfilled": order_fulfilled,
                "weight": order_weights[order.order_code],
            }
        )

    tasks = _extract_solution_tasks(
        alloc=alloc,
        trans=trans,
        before_state=before_state,
        after_state=after_state,
        material_map=material_map,
    )
    artifact_paths = _export_mip_artifacts(
        artifact_prefix=artifact_prefix,
        q=q,
        alloc=alloc,
        trans=trans,
        x=x,
        y=y,
        u=u,
        config=config,
        selection_meta=selection_meta,
        solver_status=solver_status,
    )
    before_tray_count = sum(1 for t in before_state.values() if t.inventories)
    after_tray_count = sum(1 for t in after_state.values() if t.inventories)
    emptied_codes = {
        code for code, t in before_state.items()
        if t.inventories and (code not in after_state or not after_state[code].inventories)
    }

    return {
        "solver": "mip",
        "before_state": before_state,
        "after_state": after_state,
        "order_comparisons": comparisons,
        "tasks": tasks,
        "summary": {
            "before_total_pallets": before_tray_count,
            "after_total_pallets": after_tray_count,
            "released_trays": len(emptied_codes),
            "generated_task_count": len(tasks),
            "objective_value": round(value(problem.objective) or 0.0, 4),
            "solver_status": solver_status,
            "runtime_seconds": runtime_seconds,
            "transfer_penalty": config.transfer_penalty,
            "solver_time_limit": config.solver_time_limit,
            "candidate_trays_selected": selection_meta["selected_count"],
            "candidate_tray_limit": config.candidate_tray_limit,
            "selection_meta": selection_meta,
            "before_fulfilled_orders": sum(1 for item in comparisons if item["before_fulfilled"]),
            "after_fulfilled_orders": sum(1 for item in comparisons if item["after_fulfilled"]),
            "all_fulfilled": all_fulfilled,
            "supply_shortages": shortage_info,
            "artifact_paths": artifact_paths,
        },
    }


def solve_fixed_order_pallet_minimization(
    state: dict[str, TraySnapshot],
    order: Order,
    time_limit: int = DEFAULT_SOLVER_TIME_LIMIT,
) -> tuple[int, bool]:
    demand = {line.material.material_code: line.qty for line in order.lines}
    tray_codes = [code for code, snapshot in state.items() if snapshot.inventories]
    if not tray_codes:
        return 0, False

    problem = LpProblem(f"order_eval_{order.order_code}", LpMinimize)
    x = {
        (material_code, tray_code): LpVariable(
            f"eval_x__{order.order_code}__{material_code}__{tray_code}",
            lowBound=0,
            cat=LpContinuous,
        )
        for material_code in demand
        for tray_code in tray_codes
    }
    y = {
        tray_code: LpVariable(f"eval_y__{order.order_code}__{tray_code}", lowBound=0, upBound=1, cat=LpBinary)
        for tray_code in tray_codes
    }
    problem += lpSum(y[tray_code] for tray_code in tray_codes)

    for material_code, qty in demand.items():
        problem += lpSum(x[(material_code, tray_code)] for tray_code in tray_codes) == qty
        for tray_code in tray_codes:
            inventory_qty = state[tray_code].inventories.get(material_code, 0.0)
            problem += x[(material_code, tray_code)] <= inventory_qty
            problem += x[(material_code, tray_code)] <= qty * y[tray_code]

    status = problem.solve(PULP_CBC_CMD(msg=False, timeLimit=time_limit))
    if LpStatus[status] != "Optimal":
        return 0, False
    return int(round(sum(value(y[tray_code]) or 0.0 for tray_code in tray_codes))), True


def persist_tasks(db: Session, task_id: str, generated_tasks: list[dict[str, Any]]) -> None:
    db.query(Task).filter(Task.task_group_id == task_id).delete()
    for item in generated_tasks:
        db.add(
            Task(
                task_group_id=task_id,
                task_type=item["task_type"],
                source_tray_code=item.get("source_tray_code"),
                target_tray_code=item.get("target_tray_code"),
                material_code=item.get("material_code"),
                qty=item.get("qty"),
                status="PENDING",
                detail_json=json.dumps(item, ensure_ascii=False),
            )
        )
    db.commit()


def _build_demand_map(orders: list[Order]) -> dict[str, dict[str, float]]:
    return {
        order.order_code: {line.material.material_code: line.qty for line in order.lines}
        for order in orders
    }


def _build_inbound_map(inbounds: list[Inbound]) -> dict[str, float]:
    inbound_map: dict[str, float] = {}
    for inbound in inbounds:
        code = inbound.material.material_code
        inbound_map[code] = inbound_map.get(code, 0.0) + inbound.qty
    return inbound_map


def _build_initial_inventory(
    state: dict[str, TraySnapshot],
    material_codes: list[str],
    tray_codes: list[str],
) -> dict[tuple[str, str], float]:
    inventory: dict[tuple[str, str], float] = {}
    for tray_code in tray_codes:
        tray = state.get(tray_code)
        for material_code in material_codes:
            inventory[(material_code, tray_code)] = tray.inventories.get(material_code, 0.0) if tray else 0.0
    return inventory


def _cap_demand_to_supply(
    demand_map: dict[str, dict[str, float]],
    supply_map: dict[str, float],
) -> dict[str, dict[str, float]]:
    total_demand: dict[str, float] = {}
    for order_demand in demand_map.values():
        for material_code, qty in order_demand.items():
            total_demand[material_code] = total_demand.get(material_code, 0.0) + qty

    shortage_info: dict[str, dict[str, float]] = {}
    for material_code, total_qty in total_demand.items():
        supply = supply_map.get(material_code, 0.0)
        if total_qty > supply + POSITIVE_EPSILON:
            scale = supply / total_qty if total_qty > 0 else 0.0
            shortage_info[material_code] = {
                "demand": total_qty,
                "supply": supply,
                "shortage": total_qty - supply,
            }
            for order_demand in demand_map.values():
                if material_code in order_demand:
                    order_demand[material_code] = round(order_demand[material_code] * scale, 6)

    return shortage_info


def _extract_solution_state(
    q: dict[tuple[str, str], LpVariable],
    active_tray_codes: list[str],
    reserve_tray_codes: list[str],
) -> dict[str, TraySnapshot]:
    after_state: dict[str, TraySnapshot] = {}
    for tray_code in active_tray_codes + reserve_tray_codes:
        snapshot = TraySnapshot(
            tray_code=tray_code,
            location_status="ASRS",
            biz_status="AVAL",
            manual_locked=False,
            inventories={},
        )
        for (material_code, target_tray_code), variable in q.items():
            if target_tray_code != tray_code:
                continue
            quantity = value(variable) or 0.0
            if quantity > POSITIVE_EPSILON:
                snapshot.inventories[material_code] = round(quantity, 6)
        if snapshot.inventories:
            after_state[tray_code] = snapshot
    return after_state


def _extract_solution_tasks(
    alloc: dict[tuple[str, str], LpVariable],
    trans: dict[tuple[str, str, str], LpVariable],
    before_state: dict[str, TraySnapshot],
    after_state: dict[str, TraySnapshot],
    material_map: dict[str, Material],
) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    emptied_trays = {
        tray_code
        for tray_code, snapshot in before_state.items()
        if snapshot.inventories and tray_code not in after_state
    }

    for (material_code, tray_code), variable in alloc.items():
        quantity = value(variable) or 0.0
        if quantity <= POSITIVE_EPSILON:
            continue
        tasks.append(
            {
                "task_type": "PUTAWAY",
                "source_tray_code": None,
                "target_tray_code": tray_code,
                "material_code": material_code,
                "qty": int(round(quantity)),
                "detail": f"Allocate inbound {material_code} to tray {tray_code}.",
                "released_tray": False,
            }
        )

    for (material_code, source_tray_code, target_tray_code), variable in trans.items():
        quantity = value(variable) or 0.0
        if quantity <= POSITIVE_EPSILON:
            continue
        task_type = "ISOLATE_NO_DEMAND" if not material_map[material_code].is_key else "TRANSFER"
        tasks.append(
            {
                "task_type": task_type,
                "source_tray_code": source_tray_code,
                "target_tray_code": target_tray_code,
                "material_code": material_code,
                "qty": int(round(quantity)),
                "detail": f"Transfer {material_code} from {source_tray_code} to {target_tray_code}.",
                "released_tray": source_tray_code in emptied_trays,
            }
        )

    tasks.sort(key=lambda item: (item["task_type"], item.get("source_tray_code") or "", item.get("target_tray_code") or ""))
    return tasks


def _build_reserve_tray_codes(
    trays: list[Tray],
    inbounds: list[Inbound],
    material_map: dict[str, Material],
) -> list[str]:
    import math

    existing = {tray.tray_code for tray in trays}

    total_volume = 0.0
    for tray in trays:
        for inv in tray.inventories:
            mat = material_map.get(inv.material.material_code)
            if mat:
                total_volume += inv.qty * mat.unit_volume
    for inbound in inbounds:
        mat = material_map.get(inbound.material.material_code)
        if mat:
            total_volume += inbound.qty * mat.unit_volume

    active_capacity = len(trays) * SAFE_CAPACITY
    needed = max(4, int(math.ceil((total_volume - active_capacity) / SAFE_CAPACITY)))

    reserve_codes: list[str] = []
    counter = 1
    while len(reserve_codes) < needed:
        code = f"RESERVE-{counter:03d}"
        counter += 1
        if code not in existing:
            reserve_codes.append(code)
    return reserve_codes


def _tray_to_snapshot(tray: Tray) -> TraySnapshot:
    return TraySnapshot(
        tray_code=tray.tray_code,
        location_status=tray.location_status,
        biz_status=tray.biz_status,
        manual_locked=tray.manual_locked,
        inventories={},
    )


def select_candidate_trays(
    trays: list[Tray],
    orders: list[Order],
    inbounds: list[Inbound],
    material_map: dict[str, Material],
    candidate_tray_limit: int | None,
) -> tuple[list[Tray], dict[str, Any]]:
    if not candidate_tray_limit or candidate_tray_limit >= len(trays):
        return trays, {
            "selected_count": len(trays),
            "original_count": len(trays),
            "expanded_for_supply": False,
            "selected_tray_codes": [tray.tray_code for tray in trays],
        }

    demand_totals: dict[str, float] = {}
    for order in orders:
        for line in order.lines:
            code = line.material.material_code
            demand_totals[code] = demand_totals.get(code, 0.0) + line.qty
    inbound_codes = {inbound.material.material_code for inbound in inbounds if inbound.qty > 0}
    no_demand_codes = {code for code, material in material_map.items() if not material.is_key}
    relevant_codes = set(demand_totals) | inbound_codes | no_demand_codes

    scored: list[tuple[float, Tray]] = []
    for tray in trays:
        score = 0.0
        inventory_codes = set()
        for inventory in tray.inventories:
            code = inventory.material.material_code
            inventory_codes.add(code)
            if code in demand_totals:
                score += min(inventory.qty, demand_totals[code]) * 10
            if code in inbound_codes:
                score += inventory.qty * 2
            if code in no_demand_codes:
                score += inventory.qty * 3
        score += len(inventory_codes & relevant_codes) * 5
        scored.append((score, tray))
    scored.sort(key=lambda item: (item[0], item[1].tray_code), reverse=True)

    selected: list[Tray] = [tray for _, tray in scored[:candidate_tray_limit]]
    selected_codes = {tray.tray_code for tray in selected}
    expanded = False
    if demand_totals:
        missing = _missing_demand_coverage(selected, demand_totals)
        for _score, tray in scored[candidate_tray_limit:]:
            if not missing:
                break
            tray_codes = {inventory.material.material_code for inventory in tray.inventories}
            if tray_codes & set(missing):
                selected.append(tray)
                selected_codes.add(tray.tray_code)
                missing = _missing_demand_coverage(selected, demand_totals)
                expanded = True

    selected.sort(key=lambda tray: tray.tray_code)
    return selected, {
        "selected_count": len(selected),
        "original_count": len(trays),
        "expanded_for_supply": expanded,
        "selected_tray_codes": [tray.tray_code for tray in selected],
    }


def _missing_demand_coverage(trays: list[Tray], demand_totals: dict[str, float]) -> dict[str, float]:
    coverage = {code: 0.0 for code in demand_totals}
    for tray in trays:
        for inventory in tray.inventories:
            code = inventory.material.material_code
            if code in coverage:
                coverage[code] += inventory.qty
    return {
        code: qty - coverage.get(code, 0.0)
        for code, qty in demand_totals.items()
        if qty - coverage.get(code, 0.0) > 1e-6
    }


def _build_solver_config(solver: str, config_data: dict[str, Any] | None) -> SolverConfig:
    payload = config_data or {}
    return SolverConfig(
        solver=solver,
        transfer_penalty=float(payload.get("transfer_penalty", DEFAULT_TRANSFER_PENALTY)),
        solver_time_limit=int(payload.get("solver_time_limit", DEFAULT_SOLVER_TIME_LIMIT)),
        candidate_tray_limit=payload.get("candidate_tray_limit"),
        order_weights={key: float(value) for key, value in (payload.get("order_weights") or {}).items()},
    )


def _export_mip_artifacts(
    artifact_prefix: str | None,
    q: dict[tuple[str, str], LpVariable],
    alloc: dict[tuple[str, str], LpVariable],
    trans: dict[tuple[str, str, str], LpVariable],
    x: dict[tuple[str, str, str], LpVariable],
    y: dict[tuple[str, str], LpVariable],
    u: dict[tuple[str, str], LpVariable],
    config: SolverConfig,
    selection_meta: dict[str, Any],
    solver_status: str,
) -> dict[str, str]:
    if not artifact_prefix:
        return {}

    artifact_dir = Path(__file__).resolve().parents[2] / "artifacts" / artifact_prefix
    artifact_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}

    config_path = artifact_dir / "solver_config.json"
    config_path.write_text(
        json.dumps(
            {
                "solver": config.solver,
                "transfer_penalty": config.transfer_penalty,
                "solver_time_limit": config.solver_time_limit,
                "candidate_tray_limit": config.candidate_tray_limit,
                "order_weights": config.order_weights,
                "solver_status": solver_status,
                "selection_meta": selection_meta,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    paths["solver_config"] = str(config_path)

    variable_specs = {
        "q.csv": [("material_code", "tray_code", "qty")],
        "alloc.csv": [("material_code", "tray_code", "qty")],
        "trans.csv": [("material_code", "source_tray_code", "target_tray_code", "qty")],
        "x.csv": [("order_code", "material_code", "tray_code", "qty")],
        "y.csv": [("order_code", "tray_code", "used")],
        "u.csv": [("material_code", "tray_code", "active")],
    }
    _write_variable_csv(artifact_dir / "q.csv", variable_specs["q.csv"][0], q)
    _write_variable_csv(artifact_dir / "alloc.csv", variable_specs["alloc.csv"][0], alloc)
    _write_variable_csv(artifact_dir / "trans.csv", variable_specs["trans.csv"][0], trans)
    _write_variable_csv(artifact_dir / "x.csv", variable_specs["x.csv"][0], x)
    _write_variable_csv(artifact_dir / "y.csv", variable_specs["y.csv"][0], y)
    _write_variable_csv(artifact_dir / "u.csv", variable_specs["u.csv"][0], u)

    for filename in variable_specs:
        paths[filename.replace(".csv", "")] = str(artifact_dir / filename)
    return paths


def _write_variable_csv(path: Path, headers: tuple[str, ...], variables: dict[tuple[Any, ...], LpVariable]) -> None:
    with path.open("w", encoding="utf-8", newline="") as file_obj:
        writer = csv.writer(file_obj)
        writer.writerow(headers)
        for key, variable in variables.items():
            variable_value = value(variable) or 0.0
            if variable_value <= POSITIVE_EPSILON:
                continue
            writer.writerow([*key, round(variable_value, 6)])
