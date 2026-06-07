from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from app.models.entities import Inbound, Material, Order, Tray

SAFE_CAPACITY = 0.9


@dataclass
class TraySnapshot:
    tray_code: str
    location_status: str
    biz_status: str
    manual_locked: bool
    inventories: dict[str, float] = field(default_factory=dict)


def build_tray_snapshots(trays: list[Tray]) -> dict[str, TraySnapshot]:
    state: dict[str, TraySnapshot] = {}
    for tray in trays:
        snapshot = TraySnapshot(
            tray_code=tray.tray_code,
            location_status=tray.location_status,
            biz_status=tray.biz_status,
            manual_locked=tray.manual_locked,
        )
        for inventory in tray.inventories:
            if inventory.qty > 0:
                snapshot.inventories[inventory.material.material_code] = int(inventory.qty)
        state[snapshot.tray_code] = snapshot
    return state


def clone_state(state: dict[str, TraySnapshot]) -> dict[str, TraySnapshot]:
    return {
        code: TraySnapshot(
            tray_code=item.tray_code,
            location_status=item.location_status,
            biz_status=item.biz_status,
            manual_locked=item.manual_locked,
            inventories=dict(item.inventories),
        )
        for code, item in state.items()
    }


def is_available_tray(tray: TraySnapshot) -> bool:
    return tray.location_status == "ASRS" and tray.biz_status == "AVAL" and not tray.manual_locked


def tray_total_volume(tray: TraySnapshot, material_map: dict[str, Material]) -> float:
    total = 0.0
    for material_code, qty in tray.inventories.items():
        material = material_map.get(material_code)
        if material is None:
            continue
        total += qty * material.unit_volume
    return total


def tray_fill_ratio(tray: TraySnapshot, material_map: dict[str, Material]) -> float:
    return tray_total_volume(tray, material_map) / SAFE_CAPACITY if SAFE_CAPACITY else 0.0


def remaining_capacity_qty(
    tray: TraySnapshot,
    material_map: dict[str, Material],
    material_code: str,
) -> int:
    material = material_map[material_code]
    free_volume = SAFE_CAPACITY - tray_total_volume(tray, material_map)
    if free_volume <= 0:
        return 0
    return int(free_volume / material.unit_volume)


def can_fit_additional_qty(
    tray: TraySnapshot,
    material_map: dict[str, Material],
    material_code: str,
    qty: float,
) -> bool:
    material = material_map[material_code]
    return tray_total_volume(tray, material_map) + (qty * material.unit_volume) <= SAFE_CAPACITY + 1e-9


def find_single_material_target(
    state: dict[str, TraySnapshot],
    material_map: dict[str, Material],
    material_code: str,
    exclude_tray_code: str,
    qty: float,
) -> TraySnapshot | None:
    candidates = []
    for tray in state.values():
        if tray.tray_code == exclude_tray_code or not is_available_tray(tray):
            continue
        if tray.inventories and set(tray.inventories) != {material_code}:
            continue
        if can_fit_additional_qty(tray, material_map, material_code, qty):
            candidates.append(tray)
    candidates.sort(key=lambda item: tray_fill_ratio(item, material_map))
    return candidates[0] if candidates else None


def dominant_target_tray(state: dict[str, TraySnapshot], material_code: str) -> TraySnapshot | None:
    candidates = [
        tray for tray in state.values() if is_available_tray(tray) and tray.inventories.get(material_code, 0) > 0
    ]
    candidates.sort(key=lambda item: item.inventories.get(material_code, 0), reverse=True)
    return candidates[0] if candidates else None


def dominant_source_tray(state: dict[str, TraySnapshot], material_code: str) -> TraySnapshot | None:
    candidates = [
        tray
        for tray in state.values()
        if is_available_tray(tray)
        and set(tray.inventories) == {material_code}
        and tray.inventories.get(material_code, 0) > 0
    ]
    candidates.sort(key=lambda item: item.inventories.get(material_code, 0), reverse=True)
    return candidates[0] if candidates else None


def next_generated_code(state: dict[str, TraySnapshot], prefix: str = "NEW") -> int:
    numbers = []
    token = f"{prefix}-"
    for code in state:
        if code.startswith(token):
            try:
                numbers.append(int(code.split("-", 1)[1]))
            except ValueError:
                continue
    return (max(numbers) + 1) if numbers else 1


def allocate_inbounds(
    state: dict[str, TraySnapshot],
    inbounds: list[Inbound],
    material_map: dict[str, Material],
    generated_tasks: list[dict[str, Any]],
) -> None:
    counter = next_generated_code(state)
    for inbound in inbounds:
        material_code = inbound.material.material_code
        remaining = int(inbound.qty)
        candidates = [
            tray
            for tray in state.values()
            if is_available_tray(tray) and tray.inventories.get(material_code, 0) > 0
        ]
        candidates.sort(key=lambda tray: tray_fill_ratio(tray, material_map))

        for tray in candidates:
            free_qty = remaining_capacity_qty(tray, material_map, material_code)
            if free_qty <= 0:
                continue
            moved = min(remaining, free_qty)
            tray.inventories[material_code] = int(tray.inventories.get(material_code, 0) + moved)
            remaining = remaining - moved
            generated_tasks.append(
                {
                    "task_type": "PUTAWAY",
                    "source_tray_code": None,
                    "target_tray_code": tray.tray_code,
                    "material_code": material_code,
                    "qty": moved,
                    "detail": f"Allocate inbound {inbound.inbound_code} to existing tray {tray.tray_code}.",
                    "released_tray": False,
                }
            )
            if remaining <= 0:
                break

        if remaining > 0:
            material = material_map[material_code]
            per_tray_capacity_qty = int(SAFE_CAPACITY / material.unit_volume) if material.unit_volume > 0 else 0
            while remaining > 0 and per_tray_capacity_qty > 0:
                assign_qty = min(remaining, per_tray_capacity_qty)
                tray_code = f"NEW-{counter:04d}"
                counter += 1
                state[tray_code] = TraySnapshot(
                    tray_code=tray_code,
                    location_status="ASRS",
                    biz_status="AVAL",
                    manual_locked=False,
                    inventories={material_code: assign_qty},
                )
                generated_tasks.append(
                    {
                        "task_type": "PUTAWAY",
                        "source_tray_code": None,
                        "target_tray_code": tray_code,
                        "material_code": material_code,
                        "qty": assign_qty,
                        "detail": f"Create new tray {tray_code} for inbound {inbound.inbound_code}.",
                        "released_tray": False,
                    }
                )
                remaining = remaining - assign_qty


def isolate_no_demand_materials(
    state: dict[str, TraySnapshot],
    material_map: dict[str, Material],
    generated_tasks: list[dict[str, Any]],
) -> None:
    counter = next_generated_code(state)
    for tray in list(state.values()):
        if not is_available_tray(tray) or len(tray.inventories) <= 1:
            continue
        no_demand_materials = [
            code
            for code in tray.inventories
            if not material_map.get(code, Material(material_code=code, name=code, unit_volume=1, is_key=True)).is_key
        ]
        for material_code in no_demand_materials:
            qty = int(tray.inventories.get(material_code, 0))
            if qty <= 0:
                continue
            target = find_single_material_target(state, material_map, material_code, tray.tray_code, qty)
            if target is None:
                target_code = f"NEW-{counter:04d}"
                counter += 1
                target = TraySnapshot(
                    tray_code=target_code,
                    location_status="ASRS",
                    biz_status="AVAL",
                    manual_locked=False,
                    inventories={},
                )
                state[target_code] = target
            target.inventories[material_code] = int(target.inventories.get(material_code, 0) + qty)
            del tray.inventories[material_code]
            generated_tasks.append(
                {
                    "task_type": "ISOLATE_NO_DEMAND",
                    "source_tray_code": tray.tray_code,
                    "target_tray_code": target.tray_code,
                    "material_code": material_code,
                    "qty": qty,
                    "detail": f"Move no-demand material {material_code} to a dedicated tray.",
                    "released_tray": len(tray.inventories) == 0,
                }
            )


def apply_order_directed_merge(
    state: dict[str, TraySnapshot],
    orders: list[Order],
    material_map: dict[str, Material],
    generated_tasks: list[dict[str, Any]],
) -> None:
    pair_counter: Counter[tuple[str, str]] = Counter()
    for order in orders:
        materials = sorted({line.material.material_code for line in order.lines})
        for pair in combinations(materials, 2):
            pair_counter[pair] += 1

    for (material_a, material_b), _score in pair_counter.most_common():
        tray_a = dominant_target_tray(state, material_a)
        tray_b = dominant_source_tray(state, material_b)
        if tray_a is None or tray_b is None or tray_a.tray_code == tray_b.tray_code:
            continue
        qty = int(tray_b.inventories.get(material_b, 0))
        if qty <= 0 or not can_fit_additional_qty(tray_a, material_map, material_b, qty):
            continue
        tray_a.inventories[material_b] = int(tray_a.inventories.get(material_b, 0) + qty)
        del tray_b.inventories[material_b]
        generated_tasks.append(
            {
                "task_type": "MERGE",
                "source_tray_code": tray_b.tray_code,
                "target_tray_code": tray_a.tray_code,
                "material_code": material_b,
                "qty": qty,
                "detail": f"Merge high-frequency pair ({material_a}, {material_b}) into tray {tray_a.tray_code}.",
                "released_tray": len(tray_b.inventories) == 0,
            }
        )


def greedy_pick_count(
    state: dict[str, TraySnapshot],
    demand: dict[str, float],
) -> tuple[int, bool]:
    remaining = {key: value for key, value in demand.items() if value > 0}
    used: set[str] = set()
    available_trays = [tray for tray in state.values() if tray.inventories]

    while remaining:
        best_tray: TraySnapshot | None = None
        best_score = 0.0
        for tray in available_trays:
            score = sum(min(qty, remaining.get(code, 0)) for code, qty in tray.inventories.items())
            if score > best_score and tray.tray_code not in used:
                best_score = score
                best_tray = tray
        if best_tray is None or best_score <= 0:
            return len(used), False
        used.add(best_tray.tray_code)
        for material_code, qty in best_tray.inventories.items():
            if material_code not in remaining:
                continue
            remaining[material_code] = round(remaining[material_code] - qty, 6)
            if remaining[material_code] <= 0:
                del remaining[material_code]

    return len(used), True


def build_order_comparisons(
    before_state: dict[str, TraySnapshot],
    after_state: dict[str, TraySnapshot],
    orders: list[Order],
) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    for order in orders:
        demand = {line.material.material_code: line.qty for line in order.lines}
        before_count, before_ok = greedy_pick_count(before_state, demand)
        after_count, after_ok = greedy_pick_count(after_state, demand)
        comparisons.append(
            {
                "order_code": order.order_code,
                "before_pallet_count": before_count,
                "after_pallet_count": after_count,
                "improvement": before_count - after_count,
                "before_fulfilled": before_ok,
                "after_fulfilled": after_ok,
            }
        )
    return comparisons


def solve_heuristic_optimization(
    trays: list[Tray],
    orders: list[Order],
    inbounds: list[Inbound],
    material_map: dict[str, Material],
) -> dict[str, Any]:
    before_state = build_tray_snapshots(trays)
    after_state = clone_state(before_state)
    generated_tasks: list[dict[str, Any]] = []

    allocate_inbounds(after_state, inbounds, material_map, generated_tasks)
    isolate_no_demand_materials(after_state, material_map, generated_tasks)
    apply_order_directed_merge(after_state, orders, material_map, generated_tasks)
    comparisons = build_order_comparisons(before_state, after_state, orders)

    before_tray_count = sum(1 for t in before_state.values() if t.inventories)
    after_tray_count = sum(1 for t in after_state.values() if t.inventories)
    emptied_codes = {
        code for code, t in before_state.items()
        if t.inventories and (code not in after_state or not after_state[code].inventories)
    }

    return {
        "solver": "heuristic",
        "before_state": before_state,
        "after_state": after_state,
        "order_comparisons": comparisons,
        "tasks": generated_tasks,
        "summary": {
            "before_total_pallets": before_tray_count,
            "after_total_pallets": after_tray_count,
            "released_trays": len(emptied_codes),
            "generated_task_count": len(generated_tasks),
        },
    }
