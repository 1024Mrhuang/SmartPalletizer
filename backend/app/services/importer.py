from __future__ import annotations

from io import BytesIO
from typing import Any

from openpyxl import Workbook, load_workbook
from sqlalchemy.orm import Session

from app.models.entities import (
    CalibrationLog,
    ExceptionLog,
    Inbound,
    Material,
    OfflineOptimizationRun,
    Order,
    OrderLine,
    Task,
    Tray,
    TrayInventory,
)

MATERIAL_HEADERS = ["material_code", "name", "unit_volume", "is_key"]
ORDER_HEADERS = ["order_code", "line_no", "material_code", "qty", "start_time"]
INVENTORY_HEADERS = [
    "tray_code",
    "material_code",
    "qty",
    "location_status",
    "biz_status",
    "manual_locked",
]
INBOUND_HEADERS = ["inbound_code", "material_code", "qty", "arrival_batch"]

SHEET_HEADERS = {
    "Materials": MATERIAL_HEADERS,
    "Orders": ORDER_HEADERS,
    "CurrentInventory": INVENTORY_HEADERS,
    "Inbounds": INBOUND_HEADERS,
}

ALLOWED_LOCATION_STATUS = {"ASRS", "STAGING", "LINE"}
ALLOWED_BIZ_STATUS = {"AVAL", "LOCKED", "HOLD"}


def generate_template_bytes() -> bytes:
    workbook = Workbook()
    default_sheet = workbook.active
    workbook.remove(default_sheet)

    samples = {
        "Materials": [["MAT-001", "Blue Box", 0.02, 1], ["MAT-002", "No Demand Item", 0.03, 0]],
        "Orders": [["ORD-001", 1, "MAT-001", 20, "2026-05-25"], ["ORD-001", 2, "MAT-002", 5, "2026-05-25"]],
        "CurrentInventory": [
            ["TRAY-001", "MAT-001", 10, "ASRS", "AVAL", 0],
            ["TRAY-002", "MAT-002", 5, "ASRS", "LOCKED", 1],
        ],
        "Inbounds": [["INB-001", "MAT-001", 15, "BATCH-A"], ["INB-002", "MAT-002", 8, "BATCH-B"]],
    }

    for sheet_name, headers in SHEET_HEADERS.items():
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(headers)
        for row in samples[sheet_name]:
            sheet.append(row)

    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _normalize_rows(sheet) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for row in sheet.iter_rows(values_only=True):
        values = list(row)
        if all(value is None for value in values):
            continue
        rows.append(values)
    return rows


def validate_workbook(file_bytes: bytes) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    errors: list[str] = []
    workbook = load_workbook(BytesIO(file_bytes), data_only=True)
    missing = [name for name in SHEET_HEADERS if name not in workbook.sheetnames]
    extra = [name for name in workbook.sheetnames if name not in SHEET_HEADERS]

    if missing:
        errors.append(f"Missing sheets: {', '.join(missing)}")
    if extra:
        errors.append(f"Unexpected sheets: {', '.join(extra)}")
    if errors:
        return errors, {}

    parsed: dict[str, list[dict[str, Any]]] = {}

    for sheet_name, headers in SHEET_HEADERS.items():
        rows = _normalize_rows(workbook[sheet_name])
        if not rows:
            errors.append(f"{sheet_name}: sheet is empty.")
            continue
        actual_headers = [str(item).strip() if item is not None else "" for item in rows[0]]
        if actual_headers != headers:
            errors.append(
                f"{sheet_name}: header mismatch. Expected {headers}, got {actual_headers}."
            )
            continue
        parsed_rows: list[dict[str, Any]] = []
        for index, row in enumerate(rows[1:], start=2):
            row_dict = {headers[i]: row[i] if i < len(row) else None for i in range(len(headers))}
            if all(value is None for value in row_dict.values()):
                continue
            parsed_rows.append({"row_number": index, **row_dict})
        parsed[sheet_name] = parsed_rows

    if errors:
        return errors, {}

    material_codes: set[str] = set()
    order_line_keys: set[tuple[str, int]] = set()
    inventory_keys: set[tuple[str, str]] = set()
    inbound_codes: set[str] = set()
    tray_status_map: dict[str, tuple[str, str, int]] = {}

    for row in parsed["Materials"]:
        prefix = f"Materials row {row['row_number']}"
        code = _stringify(row["material_code"])
        name = _stringify(row["name"])
        unit_volume = row["unit_volume"]
        is_key = row["is_key"]

        if not code:
            errors.append(f"{prefix}: material_code is required.")
        elif code in material_codes:
            errors.append(f"{prefix}: duplicate material_code {code}.")
        else:
            material_codes.add(code)
        if not name:
            errors.append(f"{prefix}: name is required.")
        if not _is_positive_number(unit_volume):
            errors.append(f"{prefix}: unit_volume must be a positive number.")
        if is_key not in (0, 1, True, False):
            errors.append(f"{prefix}: is_key must be 0 or 1.")

    for row in parsed["Orders"]:
        prefix = f"Orders row {row['row_number']}"
        order_code = _stringify(row["order_code"])
        line_no = row["line_no"]
        material_code = _stringify(row["material_code"])
        qty = row["qty"]
        start_time = row.get("start_time")
        if start_time is not None and not isinstance(start_time, (str,)):
            from datetime import datetime as _dt
            if isinstance(start_time, _dt):
                start_time = start_time.strftime("%Y-%m-%d")
            else:
                errors.append(f"{prefix}: start_time must be a valid date (YYYY-MM-DD).")

        if not order_code:
            errors.append(f"{prefix}: order_code is required.")
        if not isinstance(line_no, int) or line_no <= 0:
            errors.append(f"{prefix}: line_no must be a positive integer.")
        if not material_code:
            errors.append(f"{prefix}: material_code is required.")
        elif material_code not in material_codes:
            errors.append(f"{prefix}: material_code {material_code} does not exist in Materials.")
        if not _is_positive_number(qty):
            errors.append(f"{prefix}: qty must be a positive number.")
        key = (order_code, int(line_no)) if isinstance(line_no, int) and order_code else None
        if key:
            if key in order_line_keys:
                errors.append(f"{prefix}: duplicate order line {order_code}-{line_no}.")
            else:
                order_line_keys.add(key)

    for row in parsed["CurrentInventory"]:
        prefix = f"CurrentInventory row {row['row_number']}"
        tray_code = _stringify(row["tray_code"])
        material_code = _stringify(row["material_code"])
        qty = row["qty"]
        location_status = _stringify(row["location_status"])
        biz_status = _stringify(row["biz_status"])
        manual_locked = row["manual_locked"]

        if not tray_code:
            errors.append(f"{prefix}: tray_code is required.")
        if not material_code:
            errors.append(f"{prefix}: material_code is required.")
        elif material_code not in material_codes:
            errors.append(f"{prefix}: material_code {material_code} does not exist in Materials.")
        if not _is_positive_number(qty):
            errors.append(f"{prefix}: qty must be a positive number.")
        if location_status not in ALLOWED_LOCATION_STATUS:
            errors.append(
                f"{prefix}: location_status must be one of {sorted(ALLOWED_LOCATION_STATUS)}."
            )
        if biz_status not in ALLOWED_BIZ_STATUS:
            errors.append(f"{prefix}: biz_status must be one of {sorted(ALLOWED_BIZ_STATUS)}.")
        if manual_locked not in (0, 1, True, False):
            errors.append(f"{prefix}: manual_locked must be 0 or 1.")
        if manual_locked in (1, True) and biz_status != "LOCKED":
            errors.append(f"{prefix}: manual_locked trays must use biz_status=LOCKED.")
        key = (tray_code, material_code)
        if tray_code and material_code:
            if key in inventory_keys:
                errors.append(f"{prefix}: duplicate tray/material row {tray_code}/{material_code}.")
            else:
                inventory_keys.add(key)
        if tray_code:
            current_status = (location_status, biz_status, int(bool(manual_locked)))
            previous_status = tray_status_map.get(tray_code)
            if previous_status and previous_status != current_status:
                errors.append(f"{prefix}: tray {tray_code} has inconsistent status rows.")
            else:
                tray_status_map[tray_code] = current_status

    for row in parsed["Inbounds"]:
        prefix = f"Inbounds row {row['row_number']}"
        inbound_code = _stringify(row["inbound_code"])
        material_code = _stringify(row["material_code"])
        qty = row["qty"]
        arrival_batch = _stringify(row["arrival_batch"])

        if not inbound_code:
            errors.append(f"{prefix}: inbound_code is required.")
        elif inbound_code in inbound_codes:
            errors.append(f"{prefix}: duplicate inbound_code {inbound_code}.")
        else:
            inbound_codes.add(inbound_code)
        if not material_code:
            errors.append(f"{prefix}: material_code is required.")
        elif material_code not in material_codes:
            errors.append(f"{prefix}: material_code {material_code} does not exist in Materials.")
        if not _is_positive_number(qty):
            errors.append(f"{prefix}: qty must be a positive number.")
        if not arrival_batch:
            errors.append(f"{prefix}: arrival_batch is required.")

    return errors, parsed


def import_workbook(db: Session, file_bytes: bytes) -> dict[str, Any]:
    errors, parsed = validate_workbook(file_bytes)
    if errors:
        raise ValueError("\n".join(errors))

    _clear_existing_data(db)

    material_map: dict[str, Material] = {}
    order_map: dict[str, Order] = {}
    tray_map: dict[str, Tray] = {}

    for row in parsed["Materials"]:
        material = Material(
            material_code=_stringify(row["material_code"]),
            name=_stringify(row["name"]),
            unit_volume=float(row["unit_volume"]),
            is_key=bool(row["is_key"]),
        )
        db.add(material)
        material_map[material.material_code] = material

    db.flush()

    for row in parsed["Orders"]:
        order_code = _stringify(row["order_code"])
        order = order_map.get(order_code)
        if order is None:
            start_time = row.get("start_time")
            if start_time and isinstance(start_time, str):
                from datetime import datetime as _dt
                start_time = _dt.strptime(start_time, "%Y-%m-%d")
            else:
                start_time = None
            order = Order(order_code=order_code, start_time=start_time)
            db.add(order)
            db.flush()
            order_map[order_code] = order
        db.add(
            OrderLine(
                order=order,
                line_no=int(row["line_no"]),
                material=material_map[_stringify(row["material_code"])],
                qty=float(row["qty"]),
            )
        )

    for row in parsed["CurrentInventory"]:
        tray_code = _stringify(row["tray_code"])
        tray = tray_map.get(tray_code)
        if tray is None:
            tray = Tray(
                tray_code=tray_code,
                location_status=_stringify(row["location_status"]),
                biz_status=_stringify(row["biz_status"]),
                manual_locked=bool(row["manual_locked"]),
            )
            db.add(tray)
            db.flush()
            tray_map[tray_code] = tray
        db.add(
            TrayInventory(
                tray=tray,
                material=material_map[_stringify(row["material_code"])],
                qty=float(row["qty"]),
            )
        )

    for row in parsed["Inbounds"]:
        db.add(
            Inbound(
                inbound_code=_stringify(row["inbound_code"]),
                material=material_map[_stringify(row["material_code"])],
                qty=float(row["qty"]),
                arrival_batch=_stringify(row["arrival_batch"]),
            )
        )

    db.commit()

    return {
        "materials": len(parsed["Materials"]),
        "orders": len(order_map),
        "order_lines": len(parsed["Orders"]),
        "trays": len(tray_map),
        "tray_inventories": len(parsed["CurrentInventory"]),
        "inbounds": len(parsed["Inbounds"]),
    }


def _clear_existing_data(db: Session) -> None:
    db.query(Task).delete()
    db.query(OfflineOptimizationRun).delete()
    db.query(CalibrationLog).delete()
    db.query(ExceptionLog).delete()
    db.query(Inbound).delete()
    db.query(OrderLine).delete()
    db.query(Order).delete()
    db.query(TrayInventory).delete()
    db.query(Tray).delete()
    db.query(Material).delete()
    db.commit()


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _is_positive_number(value: Any) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False
