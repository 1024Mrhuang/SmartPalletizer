from __future__ import annotations

import json
from io import BytesIO

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.tasks import task_registry
from app.models.entities import (
    CalibrationLog,
    ExceptionLog,
    Inbound,
    Material,
    OfflineOptimizationRun,
    Order,
    Task,
    Tray,
    TrayInventory,
)
from app.schemas.common import (
    CalibrationCreate,
    MergeExecutionRequest,
    MessageResponse,
    OfflineOptimizationRequest,
    StabilityAnalysisRequest,
)
from app.services.benchmark import generate_solver_benchmark, generate_stability_analysis
from app.services.calibration import apply_manual_calibration
from app.services.importer import generate_template_bytes, import_workbook, validate_workbook
from app.services.offline_optimizer import (
    SAFE_CAPACITY,
    create_run_record,
    run_offline_optimization,
)
from app.services.online_merge import execute_merge_suggestions, get_merge_suggestions

router = APIRouter(prefix="/api")


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/import/template")
def download_template() -> StreamingResponse:
    content = generate_template_bytes()
    headers = {"Content-Disposition": 'attachment; filename="smartpalletizer-template.xlsx"'}
    return StreamingResponse(
        BytesIO(content),
        headers=headers,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/import/excel")
async def import_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    content = await file.read()
    errors, _parsed = validate_workbook(content)
    if errors:
        return {"success": False, "errors": errors}
    summary = import_workbook(db, content)
    return {"success": True, "summary": summary}


@router.get("/overview")
def get_overview(db: Session = Depends(get_db)) -> dict[str, object]:
    material_count = db.query(func.count(Material.id)).scalar() or 0
    key_material_count = db.query(func.count(Material.id)).filter(Material.is_key == True).scalar() or 0
    general_material_count = db.query(func.count(Material.id)).filter(Material.is_key == False).scalar() or 0
    order_count = db.query(func.count(Order.id)).scalar() or 0
    tray_count = db.query(func.count(Tray.id)).scalar() or 0
    empty_count = db.query(func.count(Tray.id)).filter(
        ~Tray.inventories.any(TrayInventory.qty > 0)
    ).scalar() or 0
    locked_count = db.query(func.count(Tray.id)).filter(
        (Tray.biz_status == "LOCKED") | (Tray.manual_locked == True)
    ).scalar() or 0

    return {
        "summary": {
            "materials": material_count,
            "key_materials": key_material_count,
            "general_materials": general_material_count,
            "orders": order_count,
            "trays": tray_count,
            "empty_trays": empty_count,
            "locked_trays": locked_count,
        },
    }


@router.get("/trays")
def get_trays(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    trays = (
        db.query(Tray)
        .options(joinedload(Tray.inventories).joinedload(TrayInventory.material))
        .order_by(Tray.tray_code.asc())
        .all()
    )
    result = []
    for tray in trays:
        used_volume = sum(inventory.qty * inventory.material.unit_volume for inventory in tray.inventories)
        result.append(
            {
                "id": tray.id,
                "tray_code": tray.tray_code,
                "location_status": tray.location_status,
                "biz_status": tray.biz_status,
                "manual_locked": tray.manual_locked,
                "load_percent": round((used_volume / SAFE_CAPACITY) * 100, 2) if used_volume else 0,
                "inventories": [
                    {
                        "material_code": inventory.material.material_code,
                        "material_name": inventory.material.name,
                        "qty": inventory.qty,
                        "is_key": inventory.material.is_key,
                    }
                    for inventory in tray.inventories
                    if inventory.qty > 0
                ],
            }
        )
    return result


@router.post("/trays/{tray_id}/lock", response_model=MessageResponse)
def lock_tray(tray_id: int, db: Session = Depends(get_db)) -> MessageResponse:
    tray = db.query(Tray).filter(Tray.id == tray_id).first()
    if tray is None:
        raise HTTPException(status_code=404, detail="Tray not found.")
    tray.manual_locked = True
    tray.biz_status = "LOCKED"
    db.commit()
    return MessageResponse(message=f"Tray {tray.tray_code} locked.")


@router.post("/trays/{tray_id}/unlock", response_model=MessageResponse)
def unlock_tray(tray_id: int, db: Session = Depends(get_db)) -> MessageResponse:
    tray = db.query(Tray).filter(Tray.id == tray_id).first()
    if tray is None:
        raise HTTPException(status_code=404, detail="Tray not found.")
    tray.manual_locked = False
    tray.biz_status = "AVAL"
    db.commit()
    return MessageResponse(message=f"Tray {tray.tray_code} unlocked.")


@router.post("/offline-optimizations/run")
def start_offline_optimization(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    solver: str | None = Query(default=None),
    payload: OfflineOptimizationRequest | None = None,
) -> dict[str, str]:
    resolved_solver = payload.solver if payload and payload.solver else solver or "mip"
    if resolved_solver not in {"mip", "heuristic"}:
        raise HTTPException(status_code=400, detail="solver must be one of: mip, heuristic")

    pending_count = db.query(Inbound).filter(Inbound.status == "PENDING").count()
    if pending_count == 0:
        total = db.query(Inbound).count()
        if total == 0:
            raise HTTPException(status_code=400, detail="暂无入库物料，请先导入数据。")
        raise HTTPException(status_code=400, detail="所有入库物料已完成组盘，请先重新导入数据后再启动优化。")

    task = task_registry.create(kind="offline_optimization")
    create_run_record(db, task.task_id)
    config_data = payload.model_dump(exclude_none=True) if payload else {}
    config_data.pop("solver", None)
    background_tasks.add_task(run_offline_optimization, task.task_id, resolved_solver, config_data)
    return {"task_id": task.task_id, "status": task.status}


@router.get("/offline-optimizations/latest")
def get_latest_optimization(db: Session = Depends(get_db)) -> dict[str, object]:
    run = db.query(OfflineOptimizationRun).order_by(OfflineOptimizationRun.created_at.desc()).first()
    if run is None:
        return {"task_id": None, "status": "EMPTY", "result": None}
    return {
        "task_id": run.task_id,
        "status": run.status,
        "result": json.loads(run.summary_json) if run.summary_json else None,
    }


@router.get("/offline-optimizations/{task_id}")
def get_offline_optimization(task_id: str, db: Session = Depends(get_db)) -> dict[str, object]:
    task = task_registry.get(task_id)
    if task is not None:
        return {
            "task_id": task.task_id,
            "status": task.status,
            "progress": task.progress,
            "message": task.message,
            "result": task.result,
            "error": task.error,
        }

    run = db.query(OfflineOptimizationRun).filter(OfflineOptimizationRun.task_id == task_id).first()
    if run is None:
        raise HTTPException(status_code=404, detail="Offline optimization task not found.")
    return {
        "task_id": run.task_id,
        "status": run.status,
        "progress": 100 if run.status == "SUCCEEDED" else 0,
        "message": run.status,
        "result": json.loads(run.summary_json) if run.summary_json else None,
        "error": None,
    }


@router.post("/offline-optimizations/benchmark")
def benchmark_optimizers(
    payload: OfflineOptimizationRequest | None = None,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    config_data = payload.model_dump(exclude_none=True) if payload else {}
    config_data.pop("solver", None)
    return generate_solver_benchmark(db, config_data)


@router.post("/offline-optimizations/stability-analysis")
def stability_analysis(
    payload: StabilityAnalysisRequest | None = None,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    config_data = payload.model_dump(exclude_none=True) if payload else {}
    return generate_stability_analysis(db, config_data)


@router.get("/online-merges/suggestions")
def online_merge_suggestions(
    db: Session = Depends(get_db),
    mode: str = Query(default="kit"),
    limit: int = Query(default=5, ge=1, le=50),
) -> list[dict[str, object]]:
    if mode not in {"kit", "general"}:
        raise HTTPException(status_code=400, detail="mode must be 'kit' or 'general'")
    return get_merge_suggestions(db, mode=mode, limit=limit)


@router.post("/online-merges/execute")
def execute_online_merge(
    payload: MergeExecutionRequest,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    result = execute_merge_suggestions(
        db,
        [{"source_tray_code": item.source_tray_code, "target_tray_code": item.target_tray_code} for item in payload.suggestions],
    )
    return {"success": True, **result}


@router.get("/materials")
def get_materials(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    materials = db.query(Material).order_by(Material.material_code.asc()).all()
    result = []
    for material in materials:
        latest_log = (
            db.query(CalibrationLog)
            .filter(CalibrationLog.material_id == material.id)
            .order_by(CalibrationLog.created_at.desc())
            .first()
        )
        result.append(
            {
                "material_code": material.material_code,
                "name": material.name,
                "unit_volume": material.unit_volume,
                "is_key": material.is_key,
                "learning_count": material.learning_count,
                "latest_calibration_at": latest_log.created_at if latest_log else None,
            }
        )
    return result


@router.get("/materials/{material_code}/history")
def get_material_history(material_code: str, db: Session = Depends(get_db)) -> dict[str, object]:
    material = db.query(Material).filter(Material.material_code == material_code).first()
    if material is None:
        raise HTTPException(status_code=404, detail="Material not found.")

    calibrations = (
        db.query(CalibrationLog)
        .filter(CalibrationLog.material_id == material.id)
        .order_by(CalibrationLog.created_at.desc())
        .all()
    )
    exceptions = (
        db.query(ExceptionLog)
        .filter(ExceptionLog.material_id == material.id)
        .order_by(ExceptionLog.created_at.desc())
        .all()
    )
    return {
        "material_code": material.material_code,
        "unit_volume": material.unit_volume,
        "calibrations": [
            {
                "source": log.source,
                "qty": log.qty,
                "load_percent": log.load_percent,
                "old_unit_volume": log.old_unit_volume,
                "new_unit_volume": log.new_unit_volume,
                "created_at": log.created_at,
            }
            for log in calibrations
        ],
        "exceptions": [
            {
                "exception_type": log.exception_type,
                "message": log.message,
                "adjustment_applied": log.adjustment_applied,
                "created_at": log.created_at,
            }
            for log in exceptions
        ],
    }


@router.post("/calibrations")
def create_calibration(
    payload: CalibrationCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    try:
        log = apply_manual_calibration(db, payload.material_code, payload.qty, payload.load_percent)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "success": True,
        "material_code": payload.material_code,
        "old_unit_volume": log.old_unit_volume,
        "new_unit_volume": log.new_unit_volume,
        "created_at": log.created_at,
    }


@router.get("/tasks")
def get_generated_tasks(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    tasks = db.query(Task).order_by(Task.created_at.desc()).limit(100).all()
    return [
        {
            "task_group_id": task.task_group_id,
            "task_type": task.task_type,
            "source_tray_code": task.source_tray_code,
            "target_tray_code": task.target_tray_code,
            "material_code": task.material_code,
            "qty": task.qty,
            "status": task.status,
            "detail": json.loads(task.detail_json) if task.detail_json else None,
        }
        for task in tasks
    ]
