from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Material(Base):
    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    material_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    unit_volume: Mapped[float] = mapped_column(Float, nullable=False)
    is_key: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    learning_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

    inventories: Mapped[list["TrayInventory"]] = relationship(back_populates="material")
    order_lines: Mapped[list["OrderLine"]] = relationship(back_populates="material")
    inbounds: Mapped[list["Inbound"]] = relationship(back_populates="material")
    calibrations: Mapped[list["CalibrationLog"]] = relationship(back_populates="material")
    exceptions: Mapped[list["ExceptionLog"]] = relationship(back_populates="material")


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    start_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    lines: Mapped[list["OrderLine"]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderLine(Base):
    __tablename__ = "order_lines"
    __table_args__ = (UniqueConstraint("order_id", "line_no", name="uq_order_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False)
    line_no: Mapped[int] = mapped_column(Integer, nullable=False)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), nullable=False)
    qty: Mapped[float] = mapped_column(Float, nullable=False)

    order: Mapped["Order"] = relationship(back_populates="lines")
    material: Mapped["Material"] = relationship(back_populates="order_lines")


class Tray(Base):
    __tablename__ = "trays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tray_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    location_status: Mapped[str] = mapped_column(String(32), nullable=False, default="ASRS")
    biz_status: Mapped[str] = mapped_column(String(32), nullable=False, default="AVAL")
    manual_locked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )

    inventories: Mapped[list["TrayInventory"]] = relationship(back_populates="tray", cascade="all, delete-orphan")


class TrayInventory(Base):
    __tablename__ = "tray_inventories"
    __table_args__ = (UniqueConstraint("tray_id", "material_id", name="uq_tray_material"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tray_id: Mapped[int] = mapped_column(ForeignKey("trays.id"), nullable=False)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), nullable=False)
    qty: Mapped[float] = mapped_column(Float, nullable=False)

    tray: Mapped["Tray"] = relationship(back_populates="inventories")
    material: Mapped["Material"] = relationship(back_populates="inventories")


class Inbound(Base):
    __tablename__ = "inbounds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    inbound_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), nullable=False)
    qty: Mapped[float] = mapped_column(Float, nullable=False)
    arrival_batch: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    material: Mapped["Material"] = relationship(back_populates="inbounds")


class OfflineOptimizationRun(Base):
    __tablename__ = "offline_optimization_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    summary_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_group_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_tray_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_tray_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    material_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class CalibrationLog(Base):
    __tablename__ = "calibration_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), nullable=False)
    qty: Mapped[float] = mapped_column(Float, nullable=False)
    load_percent: Mapped[float] = mapped_column(Float, nullable=False)
    old_unit_volume: Mapped[float] = mapped_column(Float, nullable=False)
    new_unit_volume: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="MANUAL")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    material: Mapped["Material"] = relationship(back_populates="calibrations")


class ExceptionLog(Base):
    __tablename__ = "exceptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"), nullable=True)
    exception_type: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    adjustment_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    material: Mapped["Material"] = relationship(back_populates="exceptions")
