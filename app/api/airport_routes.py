"""Airport workspace, with separate capabilities for model and experiment changes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.simulation.airport import (
    AirportExperiment,
    AirportModel,
    AirportResult,
    AirportScenario,
    run_airport,
)
from app.simulation.errors import SimulationRuntimeError

router = APIRouter(prefix="/api/airport", tags=["airport"])
SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "airport_operations.json"
AirportRole = Literal["model_development", "experiment_analysis"]
bearer = HTTPBearer(auto_error=False)


@dataclass
class AirportWorkspace:
    model: AirportModel
    experiment: AirportExperiment
    result: AirportResult | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True)
class AirportAccess:
    token: str
    role: AirportRole
    workspace: AirportWorkspace


def airport_access(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AirportAccess | None:
    if credentials is None:
        if "authorization" in request.headers:
            raise HTTPException(status_code=401, detail="需要有效的机场助手凭据。")
        return None
    access = request.app.state.airport_access.get(credentials.credentials)
    if access is None:
        raise HTTPException(status_code=401, detail="机场助手凭据无效或工作区已失效。")
    return access


def require_airport_role(access: AirportAccess | None, role: AirportRole) -> AirportWorkspace:
    if access is None:
        raise HTTPException(status_code=401, detail="需要机场助手凭据。")
    if access.role != role:
        raise HTTPException(status_code=403, detail="当前助手无权执行此操作。")
    return access.workspace


@router.get("/scenario", response_model=AirportScenario)
def get_airport_scenario() -> AirportScenario:
    return AirportScenario.model_validate_json(SAMPLE_PATH.read_bytes())


@router.post("/workspaces", status_code=201)
async def create_airport_workspace(request: Request):
    scenario = get_airport_scenario()
    workspace = AirportWorkspace(
        model=AirportModel.model_validate(scenario.model_dump(exclude={"end", "fault"})),
        experiment=AirportExperiment(end=scenario.end, fault=scenario.fault),
    )
    roles: tuple[AirportRole, ...] = ("model_development", "experiment_analysis")
    tokens = {}
    for role in roles:
        token = token_urlsafe(32)
        request.app.state.airport_access[token] = AirportAccess(token, role, workspace)
        tokens[role] = token
    return {"scenario": scenario, "tokens": tokens}


@router.put("/model", response_model=AirportModel)
async def update_airport_model(
    model: AirportModel,
    access: Annotated[AirportAccess | None, Depends(airport_access)],
) -> AirportModel:
    workspace = require_airport_role(access, "model_development")
    async with workspace.lock:
        workspace.model = model
        workspace.result = None
        return workspace.model


@router.post("/simulate", response_model=AirportResult)
async def simulate_airport(
    experiment: AirportExperiment,
    access: Annotated[AirportAccess | None, Depends(airport_access)],
) -> AirportResult:
    workspace = require_airport_role(access, "experiment_analysis")
    async with workspace.lock:
        try:
            scenario = AirportScenario.model_validate({
                **workspace.model.model_dump(), **experiment.model_dump(),
            })
            result = await run_in_threadpool(run_airport, scenario)
        except ValidationError as exc:
            raise RequestValidationError([
                {**error, "loc": ("body", *error["loc"])} for error in exc.errors()
            ]) from exc
        except SimulationRuntimeError as exc:
            raise HTTPException(
                status_code=422, detail={"code": exc.code, "message": exc.message},
            ) from exc
        workspace.experiment = experiment
        workspace.result = result
        return result
