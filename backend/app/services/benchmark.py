from __future__ import annotations

import json
import time
from pathlib import Path
import random
from statistics import mean
from types import SimpleNamespace
from typing import Any

import matplotlib
from sqlalchemy.orm import Session, joinedload

from app.models.entities import Inbound, Material, Order, OrderLine, Tray, TrayInventory
from app.services.heuristic_optimizer import is_available_tray, solve_heuristic_optimization
from app.services.offline_optimizer import SolverConfig, select_candidate_trays, solve_mip_optimization

matplotlib.use("Agg")
from matplotlib import pyplot as plt


def generate_solver_benchmark(db: Session, config_data: dict[str, Any] | None = None) -> dict[str, Any]:
    materials = db.query(Material).all()
    material_map = {item.material_code: item for item in materials}
    trays = (
        db.query(Tray)
        .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
        .order_by(Tray.tray_code.asc())
        .all()
    )
    orders = db.query(Order).options(joinedload(Order.lines).joinedload(OrderLine.material)).all()
    inbounds = db.query(Inbound).options(joinedload(Inbound.material)).all()
    active_trays = [tray for tray in trays if is_available_tray(_tray_stub(tray))]
    solver_config = SolverConfig(
        solver="mip",
        transfer_penalty=float((config_data or {}).get("transfer_penalty", 0.01)),
        solver_time_limit=int((config_data or {}).get("solver_time_limit", 60)),
        candidate_tray_limit=(config_data or {}).get("candidate_tray_limit"),
        order_weights={key: float(value) for key, value in ((config_data or {}).get("order_weights") or {}).items()},
    )
    selected_trays, selection_meta = select_candidate_trays(
        active_trays,
        orders,
        inbounds,
        material_map,
        solver_config.candidate_tray_limit,
    )

    heuristic_started = time.perf_counter()
    heuristic_result = solve_heuristic_optimization(selected_trays, orders, inbounds, material_map)
    heuristic_runtime = round(time.perf_counter() - heuristic_started, 4)

    mip_result = solve_mip_optimization(
        active_trays,
        orders,
        inbounds,
        material_map,
        solver_config=solver_config,
        artifact_prefix="benchmark_mip",
    )

    artifact_dir = Path(__file__).resolve().parents[2] / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "config": {
            "transfer_penalty": solver_config.transfer_penalty,
            "solver_time_limit": solver_config.solver_time_limit,
            "candidate_tray_limit": solver_config.candidate_tray_limit,
            "order_weights": solver_config.order_weights,
        },
        "selection_meta": selection_meta,
        "heuristic": {
            **heuristic_result["summary"],
            "runtime_seconds": heuristic_runtime,
            "candidate_trays_selected": selection_meta["selected_count"],
        },
        "mip": mip_result["summary"],
        "comparison": {
            "after_pallet_gap": heuristic_result["summary"]["after_total_pallets"] - mip_result["summary"]["after_total_pallets"],
            "generated_task_gap": heuristic_result["summary"]["generated_task_count"] - mip_result["summary"]["generated_task_count"],
            "runtime_gap_seconds": round(heuristic_runtime - mip_result["summary"]["runtime_seconds"], 4),
        },
        "orders": [
            {
                "order_code": order_comparison["order_code"],
                "heuristic_before": next(
                    item["before_pallet_count"]
                    for item in heuristic_result["order_comparisons"]
                    if item["order_code"] == order_comparison["order_code"]
                ),
                "heuristic_after": next(
                    item["after_pallet_count"]
                    for item in heuristic_result["order_comparisons"]
                    if item["order_code"] == order_comparison["order_code"]
                ),
                "mip_before": order_comparison["before_pallet_count"],
                "mip_after": order_comparison["after_pallet_count"],
                "weight": order_comparison.get("weight", 1.0),
            }
            for order_comparison in mip_result["order_comparisons"]
        ],
    }

    chart_path = artifact_dir / "solver_comparison.png"
    summary_path = artifact_dir / "solver_comparison.json"
    _render_comparison_chart(
        chart_path=chart_path,
        heuristic_summary=heuristic_result["summary"],
        mip_summary=mip_result["summary"],
    )
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "summary": summary,
        "chart_path": str(chart_path),
        "summary_path": str(summary_path),
    }


def generate_stability_analysis(db: Session, config_data: dict[str, Any] | None = None) -> dict[str, Any]:
    config_data = config_data or {}
    materials = db.query(Material).all()
    trays = (
        db.query(Tray)
        .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
        .order_by(Tray.tray_code.asc())
        .all()
    )
    orders = db.query(Order).options(joinedload(Order.lines).joinedload(OrderLine.material)).all()
    inbounds = db.query(Inbound).options(joinedload(Inbound.material)).all()
    active_trays = [tray for tray in trays if is_available_tray(_tray_stub(tray))]

    base_config = SolverConfig(
        solver="mip",
        transfer_penalty=float(config_data.get("transfer_penalty", 0.01)),
        solver_time_limit=int(config_data.get("solver_time_limit", 60)),
        candidate_tray_limit=config_data.get("candidate_tray_limit"),
        order_weights={key: float(value) for key, value in (config_data.get("order_weights") or {}).items()},
    )
    demand_pct = float(config_data.get("demand_perturbation_pct", 0.05))
    volume_pct = float(config_data.get("volume_perturbation_pct", 0.05))
    inbound_pct = float(config_data.get("inbound_perturbation_pct", 0.1))
    include_mixed = bool(config_data.get("include_mixed_scenario", True))
    random_seed = int(config_data.get("random_seed", 42))

    scenario_specs: list[dict[str, Any]] = [
        {"name": "baseline", "kind": "baseline"},
        {"name": "demand_plus", "kind": "demand", "factor": 1 + demand_pct},
        {"name": "demand_minus", "kind": "demand", "factor": max(0.01, 1 - demand_pct)},
        {"name": "volume_plus", "kind": "volume", "factor": 1 + volume_pct},
        {"name": "volume_minus", "kind": "volume", "factor": max(0.01, 1 - volume_pct)},
        {"name": "inbound_plus", "kind": "inbound", "factor": 1 + inbound_pct},
        {"name": "inbound_minus", "kind": "inbound", "factor": max(0.01, 1 - inbound_pct)},
    ]
    if include_mixed:
        scenario_specs.append(
            {
                "name": "mixed_noise",
                "kind": "mixed",
                "demand_pct": demand_pct,
                "volume_pct": volume_pct,
                "inbound_pct": inbound_pct,
                "random_seed": random_seed,
            }
        )

    scenario_results: list[dict[str, Any]] = []
    for scenario in scenario_specs:
        material_map, scenario_trays, scenario_orders, scenario_inbounds = _clone_dataset(
            materials,
            active_trays,
            orders,
            inbounds,
        )
        _apply_scenario(
            scenario,
            material_map=material_map,
            trays=scenario_trays,
            orders=scenario_orders,
            inbounds=scenario_inbounds,
        )
        heuristic_result = _run_solver_safely(
            solver_name="heuristic",
            solve_fn=lambda: solve_heuristic_optimization(scenario_trays, scenario_orders, scenario_inbounds, material_map),
        )
        mip_result = _run_solver_safely(
            solver_name="mip",
            solve_fn=lambda: solve_mip_optimization(
                scenario_trays,
                scenario_orders,
                scenario_inbounds,
                material_map,
                solver_config=base_config,
                artifact_prefix=f"stability_{scenario['name']}_mip",
            ),
        )
        scenario_results.append(
            {
                "scenario": scenario["name"],
                "kind": scenario["kind"],
                "heuristic": heuristic_result,
                "mip": mip_result,
            }
        )

    artifact_dir = Path(__file__).resolve().parents[2] / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    summary = _build_stability_summary(
        scenario_results=scenario_results,
        config=base_config,
        demand_pct=demand_pct,
        volume_pct=volume_pct,
        inbound_pct=inbound_pct,
        include_mixed=include_mixed,
        random_seed=random_seed,
    )
    chart_path = artifact_dir / "stability_analysis.png"
    summary_path = artifact_dir / "stability_analysis.json"
    diagnosis_path = artifact_dir / "stability_analysis_report.md"
    _render_stability_chart(chart_path, scenario_results)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    diagnosis_path.write_text(_render_diagnosis_markdown(summary), encoding="utf-8")
    return {
        "summary": summary,
        "chart_path": str(chart_path),
        "summary_path": str(summary_path),
        "diagnosis_path": str(diagnosis_path),
    }


def _render_comparison_chart(
    chart_path: Path,
    heuristic_summary: dict[str, Any],
    mip_summary: dict[str, Any],
) -> None:
    labels = ["Before pallets", "After pallets", "Generated tasks"]
    heuristic_values = [
        heuristic_summary["before_total_pallets"],
        heuristic_summary["after_total_pallets"],
        heuristic_summary["generated_task_count"],
    ]
    mip_values = [
        mip_summary["before_total_pallets"],
        mip_summary["after_total_pallets"],
        mip_summary["generated_task_count"],
    ]

    plt.figure(figsize=(9, 5))
    x_positions = range(len(labels))
    width = 0.35
    plt.bar([position - width / 2 for position in x_positions], heuristic_values, width=width, label="Heuristic")
    plt.bar([position + width / 2 for position in x_positions], mip_values, width=width, label="MIP")
    plt.xticks(list(x_positions), labels)
    plt.ylabel("Value")
    plt.title("SmartPalletizer Solver Comparison")
    plt.legend()
    plt.tight_layout()
    plt.savefig(chart_path)
    plt.close()


def _render_stability_chart(chart_path: Path, scenario_results: list[dict[str, Any]]) -> None:
    labels = [item["scenario"] for item in scenario_results]
    heuristic_values = [
        float("nan")
        if item["heuristic"]["status"] != "SUCCEEDED"
        else item["heuristic"]["summary"]["after_total_pallets"]
        for item in scenario_results
    ]
    mip_values = [
        float("nan")
        if item["mip"]["status"] != "SUCCEEDED"
        else item["mip"]["summary"]["after_total_pallets"]
        for item in scenario_results
    ]
    plt.figure(figsize=(10, 5))
    x_positions = list(range(len(labels)))
    plt.plot(x_positions, heuristic_values, marker="o", label="Heuristic")
    plt.plot(x_positions, mip_values, marker="s", label="MIP")
    plt.xticks(x_positions, labels, rotation=20)
    plt.ylabel("After pallets")
    plt.title("Stability Analysis Across Perturbation Scenarios")
    plt.legend()
    plt.tight_layout()
    plt.savefig(chart_path)
    plt.close()


def _run_solver_safely(solver_name: str, solve_fn) -> dict[str, Any]:
    started_at = time.perf_counter()
    try:
        result = solve_fn()
        runtime_seconds = round(time.perf_counter() - started_at, 4)
        return {
            "solver": solver_name,
            "status": "SUCCEEDED",
            "summary": {
                **result["summary"],
                "runtime_seconds": runtime_seconds,
            },
            "order_comparisons": result["order_comparisons"],
        }
    except Exception as exc:  # pragma: no cover - diagnostic branch
        runtime_seconds = round(time.perf_counter() - started_at, 4)
        return {
            "solver": solver_name,
            "status": "FAILED",
            "error": str(exc),
            "summary": {"runtime_seconds": runtime_seconds},
            "order_comparisons": [],
        }


def _build_stability_summary(
    scenario_results: list[dict[str, Any]],
    config: SolverConfig,
    demand_pct: float,
    volume_pct: float,
    inbound_pct: float,
    include_mixed: bool,
    random_seed: int,
) -> dict[str, Any]:
    heuristic_successes = [item for item in scenario_results if item["heuristic"]["status"] == "SUCCEEDED"]
    mip_successes = [item for item in scenario_results if item["mip"]["status"] == "SUCCEEDED"]
    shared_successes = [
        item
        for item in scenario_results
        if item["heuristic"]["status"] == "SUCCEEDED" and item["mip"]["status"] == "SUCCEEDED"
    ]
    heuristic_after_values = [item["heuristic"]["summary"]["after_total_pallets"] for item in heuristic_successes]
    mip_after_values = [item["mip"]["summary"]["after_total_pallets"] for item in mip_successes]
    gap_values = [
        item["heuristic"]["summary"]["after_total_pallets"] - item["mip"]["summary"]["after_total_pallets"]
        for item in shared_successes
    ]

    risk_flags: list[str] = []
    if len(mip_successes) < len(scenario_results):
        risk_flags.append("MIP becomes infeasible or fails under some small perturbations.")
    if gap_values and max(abs(gap) for gap in gap_values) >= 2:
        risk_flags.append("Heuristic-vs-MIP pallet gap changes materially across scenarios.")
    if heuristic_after_values and (max(heuristic_after_values) - min(heuristic_after_values)) >= 3:
        risk_flags.append("Heuristic results vary noticeably under small input perturbations.")
    if mip_after_values and (max(mip_after_values) - min(mip_after_values)) >= 3:
        risk_flags.append("MIP results vary noticeably under small input perturbations.")
    diagnosis = _build_diagnosis(
        scenario_count=len(scenario_results),
        heuristic_success_count=len(heuristic_successes),
        mip_success_count=len(mip_successes),
        heuristic_range=_value_range(heuristic_after_values),
        mip_range=_value_range(mip_after_values),
        shared_feasible_max_abs_gap=(round(max(abs(gap) for gap in gap_values), 4) if gap_values else None),
        risk_flags=risk_flags,
    )

    return {
        "config": {
            "transfer_penalty": config.transfer_penalty,
            "solver_time_limit": config.solver_time_limit,
            "candidate_tray_limit": config.candidate_tray_limit,
            "order_weights": config.order_weights,
            "demand_perturbation_pct": demand_pct,
            "volume_perturbation_pct": volume_pct,
            "inbound_perturbation_pct": inbound_pct,
            "include_mixed_scenario": include_mixed,
            "random_seed": random_seed,
        },
        "metrics": {
            "heuristic_success_rate": round(len(heuristic_successes) / len(scenario_results), 4),
            "mip_success_rate": round(len(mip_successes) / len(scenario_results), 4),
            "heuristic_after_range": _value_range(heuristic_after_values),
            "mip_after_range": _value_range(mip_after_values),
            "shared_feasible_average_gap": round(mean(gap_values), 4) if gap_values else None,
            "shared_feasible_max_abs_gap": round(max(abs(gap) for gap in gap_values), 4) if gap_values else None,
            "heuristic_average_runtime": round(
                mean(item["heuristic"]["summary"]["runtime_seconds"] for item in heuristic_successes),
                4,
            )
            if heuristic_successes
            else None,
            "mip_average_runtime": round(
                mean(item["mip"]["summary"]["runtime_seconds"] for item in mip_successes),
                4,
            )
            if mip_successes
            else None,
        },
        "risk_flags": risk_flags,
        "diagnosis": diagnosis,
        "scenarios": scenario_results,
    }


def _value_range(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "range": round(max(values) - min(values), 4),
    }


def _build_diagnosis(
    scenario_count: int,
    heuristic_success_count: int,
    mip_success_count: int,
    heuristic_range: dict[str, float] | None,
    mip_range: dict[str, float] | None,
    shared_feasible_max_abs_gap: float | None,
    risk_flags: list[str],
) -> dict[str, Any]:
    severity_score = 0
    evidence: list[str] = []

    mip_success_rate = mip_success_count / scenario_count if scenario_count else 0.0
    heuristic_success_rate = heuristic_success_count / scenario_count if scenario_count else 0.0

    if mip_success_rate < 1.0:
        severity_score += 2
        evidence.append("小扰动下 MIP 不是每次都能成功求解，说明数据存在可行性脆弱点。")
    if heuristic_success_rate < 1.0:
        severity_score += 1
        evidence.append("小扰动下启发式也会失败，说明数据本身或规则存在明显脆弱性。")
    if shared_feasible_max_abs_gap is not None and shared_feasible_max_abs_gap >= 2:
        severity_score += 1
        evidence.append("启发式与 MIP 在部分场景下托盘数差距较大，模拟数据可能放大了策略差异。")
    if heuristic_range and heuristic_range["range"] >= 3:
        severity_score += 1
        evidence.append("启发式结果对微小输入变化较敏感，数据稳定性一般。")
    if mip_range and mip_range["range"] >= 3:
        severity_score += 1
        evidence.append("MIP 结果对微小输入变化较敏感，说明数据分布可能偏极端或接近约束边界。")

    if severity_score >= 4:
        level = "高风险"
        conclusion = "当前 Excel 模拟数据较可能存在失真或过于脆弱，不建议直接用于结论性对比。"
    elif severity_score >= 2:
        level = "中风险"
        conclusion = "当前 Excel 模拟数据基本可用，但存在明显敏感点，建议结合变量导出继续核查。"
    else:
        level = "低风险"
        conclusion = "当前 Excel 模拟数据整体较稳定，可作为启发式与 MIP 对比的基础数据。"

    recommendations = [
        "优先检查 `trans.csv` 是否出现过多搬运任务，防止数据过于理想化。",
        "检查 `x.csv` 和 `y.csv`，确认订单是否出现过度碎片化拣选。",
        "若 MIP 经常失败，优先核查需求是否逼近总供给上限，以及 `unit_volume` 是否过于保守。",
    ]
    if level != "低风险":
        recommendations.extend(
            [
                "对需求量、到货量和体积参数分别做人工抽样复核，确认是否贴近真实仓库数据分布。",
                "将 `candidate_tray_limit` 调大再重复实验，排除候选托盘筛选过紧导致的假性脆弱。",
            ]
        )

    return {
        "level": level,
        "conclusion": conclusion,
        "evidence": evidence,
        "recommendations": recommendations,
        "triggered_risk_flags": risk_flags,
    }


def _render_diagnosis_markdown(summary: dict[str, Any]) -> str:
    diagnosis = summary["diagnosis"]
    metrics = summary["metrics"]
    lines = [
        "# Excel 模拟数据稳定性诊断报告",
        "",
        f"## 结论",
        f"- 风险等级: **{diagnosis['level']}**",
        f"- 结论: {diagnosis['conclusion']}",
        "",
        "## 关键指标",
        f"- 启发式成功率: {metrics['heuristic_success_rate']}",
        f"- MIP 成功率: {metrics['mip_success_rate']}",
        f"- 启发式托盘结果波动范围: {metrics['heuristic_after_range']}",
        f"- MIP 托盘结果波动范围: {metrics['mip_after_range']}",
        f"- 启发式与 MIP 最大托盘差距: {metrics['shared_feasible_max_abs_gap']}",
        f"- 启发式平均运行时间: {metrics['heuristic_average_runtime']}",
        f"- MIP 平均运行时间: {metrics['mip_average_runtime']}",
        "",
        "## 风险依据",
    ]
    if diagnosis["evidence"]:
        lines.extend([f"- {item}" for item in diagnosis["evidence"]])
    else:
        lines.append("- 当前扰动实验未触发明显风险信号。")
    lines.extend(["", "## 建议动作"])
    lines.extend([f"- {item}" for item in diagnosis["recommendations"]])
    lines.extend(["", "## 原始风险标记"])
    if diagnosis["triggered_risk_flags"]:
        lines.extend([f"- {item}" for item in diagnosis["triggered_risk_flags"]])
    else:
        lines.append("- 无")
    return "\n".join(lines) + "\n"


def _clone_dataset(
    materials: list[Material],
    trays: list[Tray],
    orders: list[Order],
    inbounds: list[Inbound],
) -> tuple[dict[str, Any], list[Any], list[Any], list[Any]]:
    material_map = {
        material.material_code: SimpleNamespace(
            material_code=material.material_code,
            name=material.name,
            unit_volume=float(material.unit_volume),
            is_key=bool(material.is_key),
        )
        for material in materials
    }

    tray_clones = []
    for tray in trays:
        tray_clone = SimpleNamespace(
            tray_code=tray.tray_code,
            location_status=tray.location_status,
            biz_status=tray.biz_status,
            manual_locked=tray.manual_locked,
            inventories=[],
        )
        for inventory in tray.inventories:
            tray_clone.inventories.append(
                SimpleNamespace(
                    qty=float(inventory.qty),
                    material=material_map[inventory.material.material_code],
                )
            )
        tray_clones.append(tray_clone)

    order_clones = []
    for order in orders:
        order_clone = SimpleNamespace(order_code=order.order_code, lines=[])
        for line in order.lines:
            order_clone.lines.append(
                SimpleNamespace(
                    qty=float(line.qty),
                    material=material_map[line.material.material_code],
                )
            )
        order_clones.append(order_clone)

    inbound_clones = []
    for inbound in inbounds:
        inbound_clones.append(
            SimpleNamespace(
                inbound_code=inbound.inbound_code,
                qty=float(inbound.qty),
                arrival_batch=inbound.arrival_batch,
                material=material_map[inbound.material.material_code],
            )
        )
    return material_map, tray_clones, order_clones, inbound_clones


def _apply_scenario(
    scenario: dict[str, Any],
    material_map: dict[str, Any],
    trays: list[Any],
    orders: list[Any],
    inbounds: list[Any],
) -> None:
    kind = scenario["kind"]
    if kind == "baseline":
        return
    if kind == "demand":
        factor = scenario["factor"]
        for order in orders:
            for line in order.lines:
                line.qty = round(max(0.01, line.qty * factor), 6)
        return
    if kind == "volume":
        factor = scenario["factor"]
        for material in material_map.values():
            material.unit_volume = round(max(0.000001, material.unit_volume * factor), 6)
        return
    if kind == "inbound":
        factor = scenario["factor"]
        for inbound in inbounds:
            inbound.qty = round(max(0.0, inbound.qty * factor), 6)
        return
    if kind == "mixed":
        rng = random.Random(scenario["random_seed"])
        for order in orders:
            for line in order.lines:
                factor = 1 + rng.uniform(-scenario["demand_pct"], scenario["demand_pct"])
                line.qty = round(max(0.01, line.qty * factor), 6)
        for material in material_map.values():
            factor = 1 + rng.uniform(-scenario["volume_pct"], scenario["volume_pct"])
            material.unit_volume = round(max(0.000001, material.unit_volume * factor), 6)
        for inbound in inbounds:
            factor = 1 + rng.uniform(-scenario["inbound_pct"], scenario["inbound_pct"])
            inbound.qty = round(max(0.0, inbound.qty * factor), 6)



def _tray_stub(tray: Tray):
    from app.services.heuristic_optimizer import TraySnapshot

    return TraySnapshot(
        tray_code=tray.tray_code,
        location_status=tray.location_status,
        biz_status=tray.biz_status,
        manual_locked=tray.manual_locked,
        inventories={},
    )
