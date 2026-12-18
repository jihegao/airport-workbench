"""Airport workspace API, with separate model and experiment capabilities."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi import Path as ApiPath
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.airport.service import AirportWorkspace
from app.airport.store import AirportBatchRecord, AirportRole, AirportRun, AirportStore, ModelConflict, model_revision
from app.model import StrictModel
from app.simulation.airport import AirportExperiment, AirportModel, AirportResult, AirportScenario, run_airport
from app.simulation.airport_batch import AirportBatchSettings, compile_airport
from app.simulation.errors import SimulationRuntimeError
from app.simulation.workflow import AirportWorkflow
from app.simulation.workflow_edit import StageEdit, StageEditError, edit_stages

router = APIRouter(prefix="/api/airport", tags=["airport"])
SAMPLE_PATH = Path(__file__).resolve().parents[2] / "examples" / "airport_operations.json"
bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AirportAccess:
    token: str
    role: AirportRole
    workspace_id: str
    store: AirportStore

    @property
    def lock(self) -> asyncio.Lock:
        return self.store.workspace_lock(self.workspace_id)

    @property
    def workspace(self) -> AirportWorkspace:
        return AirportWorkspace(self.store, self.workspace_id)

    @property
    def assistant_lock(self) -> asyncio.Lock:
        return self.store.assistant_lock(self.workspace_id, self.role)


def airport_access(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> AirportAccess:
    if credentials is None:
        raise HTTPException(status_code=401, detail="需要有效的机场助手凭据。")
    store: AirportStore = request.app.state.airport_store
    identity = store.lookup(credentials.credentials)
    if identity is None:
        raise HTTPException(status_code=401, detail="机场助手凭据无效或工作区已失效。")
    workspace_id, role = identity
    return AirportAccess(credentials.credentials, role, workspace_id, store)


AuthorizedAirport = Annotated[AirportAccess, Depends(airport_access)]


def require_airport_role(access: AirportAccess, role: AirportRole) -> AirportAccess:
    if access.role != role:
        raise HTTPException(status_code=403, detail="当前助手无权执行此操作。")
    return access


def _request_validation_error(error: ValidationError) -> RequestValidationError:
    return RequestValidationError([
        {**issue, "loc": ("body", *issue["loc"])} for issue in error.errors()
    ])


def _simulation_error(error: SimulationRuntimeError) -> HTTPException:
    return HTTPException(status_code=422, detail={"code": error.code, "message": error.message})


def _validate_model_compiles(model: AirportModel) -> None:
    try:
        compile_airport(model)
    except ValidationError as exc:
        raise _request_validation_error(exc) from exc
    except SimulationRuntimeError as exc:
        raise _simulation_error(exc) from exc


@router.get("/scenario", response_model=AirportScenario)
def get_airport_scenario() -> AirportScenario:
    return AirportScenario.model_validate_json(SAMPLE_PATH.read_bytes())


@router.post("/workspaces", status_code=201)
def create_airport_workspace(request: Request, template: Literal["training", "basic"] = "training"):
    scenario = get_airport_scenario()
    if template == "basic":
        scenario.workflow = AirportWorkflow.model_validate_json(
            SAMPLE_PATH.with_name("airport_basic_workflow.json").read_bytes()
        )
    model = AirportModel.model_validate(scenario.model_dump(exclude={"end", "fault"}))
    experiment = AirportExperiment(end=scenario.end, fault=scenario.fault)
    tokens = request.app.state.airport_store.create(model, experiment)
    return {"scenario": scenario, "tokens": tokens, "model_revision": model_revision(model),
            "experiment_settings": AirportBatchSettings()}


@router.post("/workspaces/copy", status_code=201)
def copy_airport_workspace(access: AuthorizedAirport):
    verified = require_airport_role(access, "model_development")
    model, experiment, _ = verified.store.settings(verified.workspace_id)
    return {"tokens": verified.store.create(model, experiment)}


@router.get("/workspaces/current")
def restore_airport_workspace(access: AuthorizedAirport):
    model, experiment, _ = access.store.settings(access.workspace_id)
    return {
        "scenario": {**model.model_dump(mode="json"), **experiment.model_dump(mode="json")},
        "model_revision": model_revision(model),
        "experiment_settings": access.store.experiment_settings(access.workspace_id),
    }


@router.get("/runs", response_model=list[AirportRun])
def list_airport_runs(access: AuthorizedAirport) -> list[AirportRun]:
    verified = require_airport_role(access, "experiment_analysis")
    return verified.store.runs(verified.workspace_id)


@router.get("/runs/{run_id}", response_model=AirportRun)
def get_airport_run(run_id: str, access: AuthorizedAirport) -> AirportRun:
    verified = require_airport_role(access, "experiment_analysis")
    run = verified.store.run(verified.workspace_id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="当前工作区没有这条推演记录。")
    return run


@router.delete("/history/{run_id}", status_code=204)
async def delete_airport_history(run_id: str, access: AuthorizedAirport) -> Response:
    verified = require_airport_role(access, "experiment_analysis")
    if not await verified.workspace.delete_history(run_id):
        raise HTTPException(status_code=404, detail="当前工作区没有这条推演记录。")
    return Response(status_code=204)


@router.put("/model", response_model=AirportModel)
async def update_airport_model(
    model: AirportModel, access: AuthorizedAirport, response: Response,
    if_match: Annotated[str | None, Header()] = None,
) -> AirportModel:
    verified = require_airport_role(access, "model_development")
    revision = if_match.strip('"') if if_match is not None else None
    try:
        await verified.workspace.apply_model(model, revision)
    except ModelConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        raise _request_validation_error(exc) from exc
    except SimulationRuntimeError as exc:
        raise _simulation_error(exc) from exc
    response.headers["ETag"] = f'"{model_revision(model)}"'
    return model

@router.post("/model/validate", response_model=AirportModel)
def validate_airport_model(model: AirportModel, access: AuthorizedAirport) -> AirportModel:
    require_airport_role(access, "model_development")
    _validate_model_compiles(model)
    return model


class StageDraft(StrictModel):
    workflow: AirportWorkflow
    stage_edits: list[StageEdit] = Field(min_length=1)


@router.post("/model/stages/preview", response_model=AirportWorkflow)
def preview_stages(draft: StageDraft, access: AuthorizedAirport) -> AirportWorkflow:
    require_airport_role(access, "model_development")
    try:
        return edit_stages(draft.workflow, draft.stage_edits)
    except StageEditError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValidationError as exc:
        raise _request_validation_error(exc) from exc


@router.get("/batches", response_model=list[AirportBatchRecord])
def list_airport_batches(access: AuthorizedAirport) -> list[AirportBatchRecord]:
    verified = require_airport_role(access, "experiment_analysis")
    return verified.store.batches(verified.workspace_id)


@router.get("/batches/{batch_id}", response_model=AirportBatchRecord)
def get_airport_batch(batch_id: str, access: AuthorizedAirport) -> AirportBatchRecord:
    verified = require_airport_role(access, "experiment_analysis")
    batch = verified.store.batch(verified.workspace_id, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="当前工作区没有这条推演记录。")
    return batch


@router.get("/batches/{batch_id}/samples/{sample_index}", response_model=AirportResult)
def get_airport_batch_sample(
    batch_id: str, sample_index: Annotated[int, ApiPath(ge=1, le=1000)], access: AuthorizedAirport,
) -> AirportResult:
    verified = require_airport_role(access, "experiment_analysis")
    sample = verified.store.batch_sample(verified.workspace_id, batch_id, sample_index)
    if sample is None:
        raise HTTPException(status_code=404, detail="当前工作区没有这条样本回放记录。")
    return sample


@router.post("/batches", response_model=AirportBatchRecord, status_code=201)
async def simulate_airport_batch(settings: AirportBatchSettings, access: AuthorizedAirport) -> AirportBatchRecord:
    verified = require_airport_role(access, "experiment_analysis")
    try:
        return await verified.workspace.run_batch(settings)
    except ValidationError as exc:
        raise _request_validation_error(exc) from exc
    except SimulationRuntimeError as exc:
        raise _simulation_error(exc) from exc

@router.post("/simulate", response_model=AirportResult)
async def simulate_airport(
    experiment: AirportExperiment, response: Response, access: AuthorizedAirport,
) -> AirportResult:
    verified = require_airport_role(access, "experiment_analysis")
    async with verified.lock:
        model, _, _ = await run_in_threadpool(verified.store.settings, verified.workspace_id)
        try:
            scenario = AirportScenario.model_validate({**model.model_dump(), **experiment.model_dump()})
            result = await run_in_threadpool(run_airport, scenario)
        except ValidationError as exc:
            raise _request_validation_error(exc) from exc
        except SimulationRuntimeError as exc:
            raise _simulation_error(exc) from exc
        run = await run_in_threadpool(
            verified.store.record_run, verified.workspace_id, model, experiment, scenario, result,
        )
    response.headers["X-Airport-Run-Id"] = run.id
    return result
