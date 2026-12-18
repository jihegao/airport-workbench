"""Pi's airport tools. Each operation runs in the session's own workspace."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.airport.service import AirportWorkspace
from app.airport.store import AirportBatchRecord, AirportRole, AirportRun, model_revision
from app.model import StrictModel
from app.simulation.airport import AirportModel, AirportResult
from app.simulation.management import AirportManagementRole

TOOLS_BY_ROLE: dict[AirportRole, tuple[str, ...]] = {
    "model_development": ("get_airport_model", "update_airport_model"),
    "experiment_analysis": (
        "get_airport_model", "get_airport_experiment", "configure_airport_experiment",
        "run_airport_simulation", "list_airport_runs", "get_airport_results", "delete_airport_run",
    ),
}


class EditModel(StrictModel):
    tool: Literal["update_airport_model"]
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    changes: dict[str, Any] = Field(default_factory=dict)
    task_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    aircraft_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    add_management_roles: list[AirportManagementRole] = Field(default_factory=list)
    management_role_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ConfigureExperiment(StrictModel):
    tool: Literal["configure_airport_experiment"]
    changes: dict[str, Any] = Field(min_length=1)


class ReadModel(StrictModel):
    tool: Literal["get_airport_model"]


class ReadExperiment(StrictModel):
    tool: Literal["get_airport_experiment"]


class RunSimulation(StrictModel):
    tool: Literal["run_airport_simulation"]


class ListRuns(StrictModel):
    tool: Literal["list_airport_runs"]


class DeleteRun(StrictModel):
    tool: Literal["delete_airport_run"]
    run_id: str = Field(min_length=1, max_length=64)


class ReadResults(StrictModel):
    tool: Literal["get_airport_results"]
    run_id: str | None = Field(default=None, min_length=1, max_length=64)
    sample_index: int | None = Field(default=None, strict=True, ge=1, le=1000)
    event_offset: int = Field(default=0, strict=True, ge=0)
    event_limit: int = Field(default=50, strict=True, ge=1, le=100)


ToolRequest = Annotated[
    EditModel | ConfigureExperiment | ReadModel | ReadExperiment | RunSimulation | ListRuns | ReadResults | DeleteRun,
    Field(discriminator="tool"),
]


def _patch_entities(entities: list[dict], changes: dict[str, dict[str, Any]], label: str) -> None:
    by_id = {entity["id"]: entity for entity in entities}
    for entity_id, fields in changes.items():
        if entity_id not in by_id or "id" in fields:
            raise HTTPException(status_code=422, detail=f"{label} {entity_id} 不存在，或尝试通过对象字段修改编号。")
        by_id[entity_id].update(fields)


def _run_summary(run: AirportBatchRecord | AirportRun) -> dict[str, Any]:
    summary = {"id": run.id, "created_at": run.created_at, "end": run.scenario.end}
    if isinstance(run, AirportBatchRecord):
        return {**summary, "settings": run.settings, "metrics": run.metrics}
    return {**summary, "legacy": True, "tasks": run.result.tasks, "aircraft": run.result.aircraft}


def _event_page(result: AirportResult, request: ReadResults) -> dict[str, Any]:
    events = result.events[request.event_offset:request.event_offset + request.event_limit]
    next_offset = request.event_offset + len(events)
    return {
        "tasks": result.tasks, "aircraft": result.aircraft,
        "total_events": len(result.events), "events": events,
        "next_offset": next_offset if next_offset < len(result.events) else None,
    }


@dataclass(frozen=True)
class AirportTools:
    workspace: AirportWorkspace
    role: AirportRole

    def model(self) -> dict[str, Any]:
        model, _, _ = self.workspace.store.settings(self.workspace.id)
        return {"model": model, "revision": model_revision(model), "schema": AirportModel.model_json_schema()}

    async def update_model(self, request: EditModel) -> dict[str, Any]:
        if not (request.changes or request.task_changes or request.aircraft_changes
                or request.add_management_roles or request.management_role_changes):
            raise HTTPException(status_code=422, detail="请提供需要修改的模型参数。")
        model, _, _ = await run_in_threadpool(self.workspace.store.settings, self.workspace.id)
        data = {**model.model_dump(), **request.changes}
        for key, changes, label in (
            ("tasks", request.task_changes, "任务"), ("aircraft", request.aircraft_changes, "飞机"),
            ("management_roles", request.management_role_changes, "管理岗位"),
        ):
            if not changes:
                continue
            if key in request.changes:
                raise HTTPException(status_code=422, detail=f"同一次修改中，{label}只能整组替换或按编号修改。")
            _patch_entities(data[key], changes, label)
        if request.add_management_roles:
            if "management_roles" in request.changes:
                raise HTTPException(status_code=422, detail="同一次修改中，管理岗位只能整组替换或追加。")
            data["management_roles"].extend(role.model_dump() for role in request.add_management_roles)
        updated = AirportModel.model_validate(data)
        await self.workspace.apply_model(updated, request.revision)
        return {"model": updated, "revision": model_revision(updated)}

    def list_runs(self) -> list[dict[str, Any]]:
        store, workspace_id = self.workspace.store, self.workspace.id
        runs = [*store.runs(workspace_id), *store.batches(workspace_id)]
        # Match the browser's millisecond timestamp and ID ordering for numbered history labels.
        runs.sort(key=lambda run: (
            run.created_at.replace(microsecond=run.created_at.microsecond // 1000 * 1000), run.id,
        ))
        return [
            {**_run_summary(run), "label": f"实验 {index}"}
            for index, run in reversed(list(enumerate(runs, start=1)))
        ]

    def results(self, request: ReadResults, selected_run: str | None, selected_sample: int | None) -> dict[str, Any]:
        store, workspace_id = self.workspace.store, self.workspace.id
        _, _, current_run = store.settings(workspace_id)
        run_id = request.run_id or selected_run or current_run
        sample_index = request.sample_index
        if request.run_id is None and sample_index is None:
            sample_index = selected_sample
        if run_id is None:
            raise HTTPException(status_code=404, detail="未选中推演记录。可列出历史或先运行仿真。")
        batch = store.batch(workspace_id, run_id)
        if batch is not None:
            summary = {**_run_summary(batch), "model": batch.scenario}
            if sample_index is not None:
                result = store.batch_sample(workspace_id, run_id, sample_index)
                if result is None:
                    raise HTTPException(status_code=404, detail="该样本没有已保存的回放。")
                summary["sample"] = batch.samples[sample_index - 1]
                summary["replay"] = _event_page(result, request)
            return summary
        run = store.run(workspace_id, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="当前工作区没有这条推演记录。")
        if sample_index is not None:
            raise HTTPException(status_code=422, detail="旧版推演没有样本序号。")
        return {**_run_summary(run), "model": run.scenario, "replay": _event_page(run.result, request)}

    async def invoke(
        self, request: ToolRequest, *, draft_only: bool,
        selected_run: str | None, selected_sample: int | None,
    ) -> Any:
        if request.tool not in TOOLS_BY_ROLE[self.role]:
            raise HTTPException(status_code=403, detail="当前助手无权调用此机场工具。")
        match request:
            case ReadModel():
                return await run_in_threadpool(self.model)
            case EditModel() if draft_only:
                raise HTTPException(status_code=403, detail="填参草稿请求不能直接修改已应用的模型。")
            case EditModel():
                return await self.update_model(request)
            case ReadExperiment():
                return await run_in_threadpool(self.workspace.store.experiment_settings, self.workspace.id)
            case ConfigureExperiment():
                return await self.workspace.configure(request.changes)
            case RunSimulation():
                return _run_summary(await self.workspace.run_batch())
            case ListRuns():
                return await run_in_threadpool(self.list_runs)
            case ReadResults():
                return await run_in_threadpool(self.results, request, selected_run, selected_sample)
            case DeleteRun():
                if not await self.workspace.delete_history(request.run_id):
                    raise HTTPException(status_code=404, detail="当前工作区没有这条实验记录。")
                return {"id": request.run_id, "deleted": True}
