"""Serializable events used by airport runs and their saved traces."""

from typing import Any

from pydantic import Field

from app.model import StrictModel


class SimulationEvent(StrictModel):
    seq: int = Field(ge=0)
    time: float
    event_type: str
    entity_id: str | None = None
    node_id: str | None = None
    scope: list[str] = Field(default_factory=list)
    depth: int = Field(default=0, ge=0)
    data: dict[str, Any] = Field(default_factory=dict)
