from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class MessageResponse(BaseModel):
    message: str


class MaterialHistoryItem(BaseModel):
    source: str
    old_unit_volume: float
    new_unit_volume: float
    qty: float
    load_percent: float
    created_at: datetime


class CalibrationCreate(BaseModel):
    material_code: str
    qty: float = Field(gt=0)
    load_percent: float = Field(gt=0, le=100)


class MergeExecutionItem(BaseModel):
    source_tray_code: str
    target_tray_code: str


class MergeExecutionRequest(BaseModel):
    suggestions: list[MergeExecutionItem]


class OfflineOptimizationRequest(BaseModel):
    solver: str | None = None
    transfer_penalty: float | None = Field(default=None, ge=0)
    solver_time_limit: int | None = Field(default=None, ge=1, le=600)
    candidate_tray_limit: int | None = Field(default=None, ge=1, le=5000)
    order_weights: dict[str, float] | None = None


class StabilityAnalysisRequest(BaseModel):
    transfer_penalty: float | None = Field(default=None, ge=0)
    solver_time_limit: int | None = Field(default=None, ge=1, le=600)
    candidate_tray_limit: int | None = Field(default=None, ge=1, le=5000)
    order_weights: dict[str, float] | None = None
    demand_perturbation_pct: float = Field(default=0.05, ge=0, le=0.5)
    volume_perturbation_pct: float = Field(default=0.05, ge=0, le=0.5)
    inbound_perturbation_pct: float = Field(default=0.1, ge=0, le=0.5)
    include_mixed_scenario: bool = True
    random_seed: int = 42
