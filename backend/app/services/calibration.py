from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.entities import CalibrationLog, ExceptionLog, Material


def apply_manual_calibration(db: Session, material_code: str, qty: float, load_percent: float) -> CalibrationLog:
    material = db.query(Material).filter(Material.material_code == material_code).first()
    if material is None:
        raise ValueError(f"Material {material_code} does not exist.")

    estimated_unit_volume = round((load_percent / 100.0) / qty, 6)
    old_value = material.unit_volume
    new_value = round((old_value * 0.7) + (estimated_unit_volume * 0.3), 6)
    material.unit_volume = max(new_value, 0.000001)
    material.learning_count += 1

    log = CalibrationLog(
        material=material,
        qty=qty,
        load_percent=load_percent,
        old_unit_volume=old_value,
        new_unit_volume=material.unit_volume,
        source="MANUAL",
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


def apply_exception_adjustment(
    db: Session,
    material: Material | None,
    message: str,
    exception_type: str = "CAPACITY_OVERFLOW",
) -> ExceptionLog:
    adjustment_applied = False
    if material is not None:
        old_value = material.unit_volume
        material.unit_volume = round(old_value * 1.05, 6)
        material.learning_count += 1
        log = CalibrationLog(
            material=material,
            qty=1,
            load_percent=min(material.unit_volume * 100, 100),
            old_unit_volume=old_value,
            new_unit_volume=material.unit_volume,
            source="EXCEPTION",
        )
        db.add(log)
        adjustment_applied = True

    exception = ExceptionLog(
        material=material,
        exception_type=exception_type,
        message=message,
        adjustment_applied=adjustment_applied,
    )
    db.add(exception)
    db.commit()
    db.refresh(exception)
    return exception
