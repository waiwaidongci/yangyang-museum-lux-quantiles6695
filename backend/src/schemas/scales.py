from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.transfer import MAX_ROUTES


NAME_PATTERN = r"^[A-Za-z0-9._-]+$"


class Pairing(BaseModel):
    """One point-for-point paired reading between a borrowed meter and an anchor."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    meter_lux: float = Field(ge=0, le=1500)
    anchor_lux: float = Field(ge=0, le=1500)


class ScaleInput(BaseModel):
    """One borrowed scale fitted from a paired sweep, proposed for onboarding."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    name: str = Field(min_length=1, max_length=48, pattern=NAME_PATTERN)
    meter: str = Field(min_length=1, max_length=32, pattern=NAME_PATTERN)
    anchor: str = Field(min_length=1, max_length=32, pattern=NAME_PATTERN)
    points: list[Pairing] = Field(min_length=8, max_length=2000)


class TransferInput(BaseModel):
    """A batch of scales submitted for onboarding against the approved graph."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    warning_lux: float = Field(ge=0, le=1500)
    tail_floor: float = Field(0.005, ge=0.001, le=0.1)
    supersede: bool = False
    scales: list[ScaleInput] = Field(min_length=1, max_length=MAX_ROUTES)

    def pairs_are_distinct(self) -> bool:
        seen = set()
        names = set()
        for scale in self.scales:
            if scale.meter == scale.anchor:
                return False
            if scale.name in names:
                return False
            names.add(scale.name)
            key = frozenset((scale.meter, scale.anchor))
            if key in seen:
                return False
            seen.add(key)
        return True


class RouteView(BaseModel):
    meters: list[str]
    scales: list[str]
    interval: list[float]
    venue_lux: list[float]


class BlockingView(BaseModel):
    routes: list[RouteView]


class DecisionItem(BaseModel):
    name: str
    meter: str
    anchor: str
    status: str
    accepted: bool
    usable_intervals: list[list[float]]
    blocking: BlockingView | None = None
    routes: list[RouteView]
    scale: dict[str, Any]


class TransferItem(BaseModel):
    id: UUID
    status: str
    warning_lux: float
    request_key: str | None
    created_at: datetime


class TransferDetail(TransferItem):
    decisions: list[DecisionItem]
