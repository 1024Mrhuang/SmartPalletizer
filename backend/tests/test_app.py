from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy.orm import joinedload

from app.main import app
from app.core.database import Base, SessionLocal, engine
from app.models.entities import Inbound, Material, Order, OrderLine, Tray, TrayInventory
from app.services.importer import SHEET_HEADERS, import_workbook, validate_workbook
from app.services.offline_optimizer import solve_mip_optimization
from app.services.online_merge import get_merge_suggestions


client = TestClient(app)


def reset_db() -> None:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def build_workbook_bytes() -> bytes:
    workbook = Workbook()
    default_sheet = workbook.active
    workbook.remove(default_sheet)

    data = {
        "Materials": [
            SHEET_HEADERS["Materials"],
            ["MAT-001", "Widget A", 0.02, 1],
            ["MAT-002", "Widget B", 0.03, 0],
        ],
        "Orders": [
            SHEET_HEADERS["Orders"],
            ["ORD-001", 1, "MAT-001", 10],
            ["ORD-001", 2, "MAT-002", 5],
        ],
        "CurrentInventory": [
            SHEET_HEADERS["CurrentInventory"],
            ["TRAY-001", "MAT-001", 10, "ASRS", "AVAL", 0],
            ["TRAY-002", "MAT-001", 5, "ASRS", "AVAL", 0],
            ["TRAY-001", "MAT-002", 2, "ASRS", "AVAL", 0],
            ["TRAY-003", "MAT-001", 4, "ASRS", "LOCKED", 1],
        ],
        "Inbounds": [
            SHEET_HEADERS["Inbounds"],
            ["INB-001", "MAT-001", 6, "BATCH-A"],
            ["INB-002", "MAT-002", 4, "BATCH-B"],
        ],
    }

    for name, rows in data.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)

    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def test_health_endpoint() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_import_validation_and_overview() -> None:
    reset_db()
    workbook_bytes = build_workbook_bytes()
    errors, _ = validate_workbook(workbook_bytes)
    assert errors == []

    db = SessionLocal()
    try:
        summary = import_workbook(db, workbook_bytes)
    finally:
        db.close()

    assert summary["materials"] == 2
    assert summary["trays"] == 3

    response = client.get("/api/overview")
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["materials"] == 2
    assert payload["summary"]["orders"] == 1
    assert payload["summary"]["trays"] == 3


def test_online_merge_suggestions_only_for_available_identical_trays() -> None:
    reset_db()
    workbook_bytes = build_workbook_bytes()

    db = SessionLocal()
    try:
        import_workbook(db, workbook_bytes)
        suggestions = get_merge_suggestions(db)
        material_codes = {item["material_code"] for item in suggestions[0]["materials"]} if suggestions else set()
        tray_codes = {tray.tray_code for tray in db.query(Tray).all()}
        assert "TRAY-003" in tray_codes
        assert all(item["source_tray_code"] != "TRAY-003" for item in suggestions)
        assert material_codes == {"MAT-001"} if suggestions else True
    finally:
        db.close()


def test_calibration_endpoint_updates_material_volume() -> None:
    reset_db()
    db = SessionLocal()
    try:
        workbook_bytes = build_workbook_bytes()
        import_workbook(db, workbook_bytes)
    finally:
        db.close()

    before_db = SessionLocal()
    try:
        before_value = before_db.query(Material).filter(Material.material_code == "MAT-001").first().unit_volume
    finally:
        before_db.close()

    response = client.post(
        "/api/calibrations",
        json={"material_code": "MAT-001", "qty": 10, "load_percent": 80},
    )
    assert response.status_code == 200

    after_db = SessionLocal()
    try:
        after_value = after_db.query(Material).filter(Material.material_code == "MAT-001").first().unit_volume
    finally:
        after_db.close()

    assert after_value != before_value


def test_mip_solver_generates_order_comparison_and_tasks() -> None:
    reset_db()
    db = SessionLocal()
    try:
        workbook_bytes = build_workbook_bytes()
        import_workbook(db, workbook_bytes)
        materials = {item.material_code: item for item in db.query(Material).all()}
        trays = (
            db.query(Tray)
            .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
            .order_by(Tray.tray_code.asc())
            .all()
        )
        orders = db.query(Order).options(joinedload(Order.lines).joinedload(OrderLine.material)).all()
        inbounds = db.query(Inbound).options(joinedload(Inbound.material)).all()
        active_trays = [tray for tray in trays if tray.location_status == "ASRS" and tray.biz_status == "AVAL" and not tray.manual_locked]
        result = solve_mip_optimization(active_trays, orders, inbounds, materials)
    finally:
        db.close()

    assert result["solver"] == "mip"
    assert result["order_comparisons"]
    assert all(item["after_fulfilled"] for item in result["order_comparisons"])
    assert result["summary"]["after_total_pallets"] > 0
    assert any(task["task_type"] in {"PUTAWAY", "TRANSFER", "ISOLATE_NO_DEMAND"} for task in result["tasks"])


def test_benchmark_endpoint_generates_comparison_artifacts() -> None:
    reset_db()
    workbook_bytes = build_workbook_bytes()
    db = SessionLocal()
    try:
        import_workbook(db, workbook_bytes)
    finally:
        db.close()

    response = client.post("/api/offline-optimizations/benchmark")
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["heuristic"]["before_total_pallets"] >= payload["summary"]["heuristic"]["after_total_pallets"]
    assert payload["summary"]["mip"]["after_total_pallets"] > 0
    assert Path(payload["chart_path"]).exists()
    assert Path(payload["summary_path"]).exists()


def test_stability_analysis_endpoint_generates_report() -> None:
    reset_db()
    workbook_bytes = build_workbook_bytes()
    db = SessionLocal()
    try:
        import_workbook(db, workbook_bytes)
    finally:
        db.close()

    response = client.post(
        "/api/offline-optimizations/stability-analysis",
        json={
            "candidate_tray_limit": 2,
            "solver_time_limit": 30,
            "demand_perturbation_pct": 0.05,
            "volume_perturbation_pct": 0.05,
            "inbound_perturbation_pct": 0.1,
            "include_mixed_scenario": True,
            "random_seed": 7,
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["metrics"]["heuristic_success_rate"] is not None
    assert payload["summary"]["metrics"]["mip_success_rate"] is not None
    assert payload["summary"]["scenarios"]
    assert payload["summary"]["diagnosis"]["level"] in {"低风险", "中风险", "高风险"}
    assert Path(payload["chart_path"]).exists()
    assert Path(payload["summary_path"]).exists()
    assert Path(payload["diagnosis_path"]).exists()
