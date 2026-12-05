"""Workbench entry point for the built-in airport scenario."""

from pathlib import Path

from fastapi import APIRouter, HTTPException

from app.simulation.airport import AirportResult, AirportScenario, run_airport
from app.simulation.errors import SimulationRuntimeError

router = APIRouter(prefix="/api/airport", tags=["airport"])
SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "airport_operations.json"


@router.get("/scenario", response_model=AirportScenario)
def get_airport_scenario() -> AirportScenario:
    return AirportScenario.model_validate_json(SAMPLE_PATH.read_bytes())


@router.post("/simulate", response_model=AirportResult)
def simulate_airport(scenario: AirportScenario | None = None) -> AirportResult:
    try:
        return run_airport(scenario if scenario is not None else get_airport_scenario())
    except SimulationRuntimeError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from exc
