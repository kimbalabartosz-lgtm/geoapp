from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0.0"
RULESET_VERSION = "qa-rules-1.0.0"

POLISH_CRS_BOUNDS: dict[int, tuple[float, float, float, float]] = {
    # (min_x, max_x, min_y, max_y) w konwencji (X=Northing, Y=Easting) dla układów PUWG
    2180: (120_000.0, 860_000.0, 140_000.0, 920_000.0),
    2176: (5_400_000.0, 6_100_000.0, 5_350_000.0, 5_650_000.0),
    2177: (5_400_000.0, 6_100_000.0, 6_350_000.0, 6_650_000.0),
    2178: (5_400_000.0, 6_100_000.0, 7_350_000.0, 7_650_000.0),
    2179: (5_400_000.0, 6_100_000.0, 8_350_000.0, 8_650_000.0),
}


class Severity(StrEnum):
    ERROR = "ERROR"
    WARN = "WARN"
    INFO = "INFO"


class ProjectMeta(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    project_id: str = Field(default_factory=lambda: str(uuid4()))
    name: str = Field(..., min_length=1)
    crs_epsg: int = Field(default=2180, ge=1024, le=99999)
    depth_unit: Literal["m", "cm"] = "m"
    author: str = "unknown"
    source_file: str = ""
    source_sha256: str = ""
    schema_version: str = SCHEMA_VERSION
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Borehole(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    hole_id: str = Field(..., min_length=1)
    x: float | None = None
    y: float | None = None
    z_collar: float | None = None
    depth_total: float | None = None
    crs_epsg: int | None = Field(default=None, ge=1024, le=99999)
    status: str = "UNKNOWN"
    source_row_ref: str = ""

    @field_validator("x", "y", "z_collar", "depth_total")
    @classmethod
    def _reject_nan(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Wartość współrzędnej lub głębokości musi być skończoną liczbą.")
        return value


class LithologyInterval(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    hole_id: str = Field(..., min_length=1)
    depth_from: float
    depth_to: float
    lith_code: str = ""
    lith_description: str = ""
    moisture_state: str = ""
    consistency: str = ""
    source_row_ref: str = ""

    @model_validator(mode="after")
    def _check_finite_depths(self) -> LithologyInterval:
        for name in ("depth_from", "depth_to"):
            val = getattr(self, name)
            if not math.isfinite(val):
                raise ValueError(f"Pole {name} musi być skończoną liczbą.")
        return self


class SampleRecord(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    hole_id: str = Field(..., min_length=1)
    sample_id: str = Field(..., min_length=1)
    depth_from: float
    depth_to: float
    sample_type: str = ""
    notes: str = ""
    source_row_ref: str = ""

    @model_validator(mode="after")
    def _check_finite_depths(self) -> SampleRecord:
        for name in ("depth_from", "depth_to"):
            val = getattr(self, name)
            if not math.isfinite(val):
                raise ValueError(f"Pole {name} musi być skończoną liczbą.")
        return self


class WaterObservation(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    hole_id: str = Field(..., min_length=1)
    depth_water: float
    observation_type: Literal["STRUCK", "STABILIZED", "OTHER"] = "STABILIZED"
    observed_at: str = ""
    notes: str = ""
    source_row_ref: str = ""

    @field_validator("depth_water")
    @classmethod
    def _check_finite_depth(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Pole depth_water musi być skończoną liczbą.")
        return value


class InSituTest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    hole_id: str = Field(..., min_length=1)
    test_type: Literal["CPT", "SPT", "DPL", "OTHER"] = "OTHER"
    depth_from: float
    depth_to: float
    value_summary: str = ""
    notes: str = ""
    source_row_ref: str = ""

    @model_validator(mode="after")
    def _check_finite_depths(self) -> InSituTest:
        for name in ("depth_from", "depth_to"):
            val = getattr(self, name)
            if not math.isfinite(val):
                raise ValueError(f"Pole {name} musi być skończoną liczbą.")
        return self


class AuditFinding(BaseModel):
    severity: Severity
    code: str = Field(..., min_length=1)
    hole_id: str = ""
    table: Literal[
        "boreholes",
        "lithology_intervals",
        "sample_records",
        "water_observations",
        "insitu_tests",
        "project_meta",
    ]
    row_ref: str = ""
    message: str = Field(..., min_length=1)
    suggested_fix: str = ""
    requires_human_approval: bool = True


class ChangeSet(BaseModel):
    changeset_id: str = Field(default_factory=lambda: str(uuid4()))
    project_id: str
    table: Literal["boreholes", "lithology_intervals", "sample_records"]
    record_key: str
    field_name: str
    old_value: str
    new_value: str
    reason: str
    approved: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    applied_at: datetime | None = None


class AuditLogEntry(BaseModel):
    entry_id: str = Field(default_factory=lambda: str(uuid4()))
    project_id: str
    actor: str
    action: str
    table: str
    record_key: str
    field_name: str = ""
    old_value: str = ""
    new_value: str = ""
    reason: str = ""
    source_sha256: str = ""
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AuditRunMeta(BaseModel):
    run_id: str
    project_id: str
    ruleset_version: str
    schema_version: str
    source_sha256: str
    error_count: int
    warn_count: int
    info_count: int
    passed_gate: bool
    created_at: datetime


class DatasetBundle(BaseModel):
    project: ProjectMeta
    boreholes: list[Borehole] = Field(default_factory=list)
    lithology: list[LithologyInterval] = Field(default_factory=list)
    samples: list[SampleRecord] = Field(default_factory=list)
    water_observations: list[WaterObservation] = Field(default_factory=list)
    insitu_tests: list[InSituTest] = Field(default_factory=list)


class ImportResult(BaseModel):
    bundle: DatasetBundle
    diagnostics: list[AuditFinding] = Field(default_factory=list)
