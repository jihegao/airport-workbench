"""Pi's airport tools. Each operation runs in the session's own workspace."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.airport.service import AirportWorkspace
from app.airport.store import AirportBatchRecord, AirportRole, AirportRun, ModelConflict, model_revision
from app.model import StrictModel
from app.simulation.airport import AirportModel, AirportResult
from app.simulation.management import AirportManagementRole
from app.simulation.workflow import INSTANT, PORTS, PREFLIGHT, AirportWorkflow
from app.simulation.workflow_edit import StageEdit, StageEditError, edit_stages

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
    workflow_changes: dict[
        Literal["nodes", "edges", "roles", "lanes", "phases"], dict[str, dict[str, Any] | None]
    ] = Field(default_factory=dict)
    duty_changes: dict[str, dict[str, str | None]] = Field(default_factory=dict)
    stage_edits: list[StageEdit] = Field(default_factory=list)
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


def _edit_workflow(data: dict, request: EditModel) -> None:
    if not (request.workflow_changes or request.duty_changes or request.stage_edits):
        return
    if "workflow" in request.changes or not data["workflow"]:
        raise HTTPException(status_code=422, detail="局部编辑需要现有流程，且不能同时整组替换 workflow。")
    if request.stage_edits:
        try:
            data["workflow"] = edit_stages(AirportWorkflow.model_validate(data["workflow"]), request.stage_edits).model_dump()
        except StageEditError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    removed = {key for key, patch in request.workflow_changes.get("roles", {}).items() if patch is None}
    for node in data["workflow"]["nodes"]:
        if node["block_role"] in removed:
            node["block_role"] = None
    for group, changes in request.workflow_changes.items():
        items = {item["id"]: item for item in data["workflow"][group]}
        for key, patch in changes.items():
            if patch is None:
                if key not in items:
                    raise HTTPException(status_code=422, detail=f"无法删除不存在的 {group}/{key}")
                del items[key]
            else:
                if "id" in patch:
                    raise HTTPException(status_code=422, detail="流程编号由修改键指定，不可在字段中重写。")
                items.setdefault(key, {"id": key}).update(patch)
        data["workflow"][group] = list(items.values())
    nodes = {node["id"]: node for node in data["workflow"]["nodes"]}
    roles = {role["id"] for role in data["workflow"]["roles"]}
    for node_id, changes in request.duty_changes.items():
        if node_id not in nodes or not changes:
            raise HTTPException(status_code=422, detail=f"小阶段 {node_id} 不存在或未指定岗位。")
        if "participants" in (request.workflow_changes.get("nodes", {}).get(node_id) or {}):
            raise HTTPException(status_code=422, detail=f"小阶段 {node_id} 不能同时整组替换分工和按岗位修改职责。")
        participants = nodes[node_id].setdefault("participants", {})
        for role_id, action in changes.items():
            if action is None:
                if role_id not in participants:
                    raise HTTPException(status_code=422, detail=f"小阶段 {node_id} 没有岗位 {role_id} 的职责。")
                del participants[role_id]
            elif role_id not in roles:
                raise HTTPException(status_code=422, detail=f"小阶段 {node_id} 引用了不存在的岗位 {role_id}。")
            else:
                participants[role_id] = action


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
        return {
            "model": model, "revision": model_revision(model), "schema": AirportModel.model_json_schema(),
            "workflow_contract": {
                "stages": (
                    "顶层 stage_edits 按数组顺序执行，之后执行 workflow_changes 和 duty_changes。"
                    "用 action、id 描述一次修改。add_phase/rename_phase/rename_step 传 name。"
                    "add_step 传 name、phase、edge_id，选择执行交接线，原条件保留，minutes 默认 0。"
                    "新增的 position 可省略，默认末尾。move_phase 传 position，move_step 传 phase、position。"
                    "position 是移动完成后从 1 开始的显示位置，移动不改变执行顺序，执行以 edges 为准。"
                    "delete_phase 有小阶段或岗位事项时须指定 move_to 承接阶段。delete_step 删除该小阶段的分工，"
                    "单出口且未承接其他动作的 step 自动接续，其他小阶段须指定 move_to 承接目标。"
                    "被承接的动作在 operations 内继续执行且原连线保留，restore_step 传该动作 id、phase 可重新拆出。"
                ),
                "duties": (
                    "岗位按 roles 排列，阶段按 phases 排列。每个 node 是一个小阶段，同阶段按 row 升序，同序按数组顺序。"
                    "行列可对调，按当前画布方向理解位置，引用岗位和小阶段时使用编号。"
                    "每个小阶段只有一个流程块。workflow_changes.nodes 下的 block_role 指定流程块所在的岗位格，连线跟随。"
                    "null 按 roles 顺序自动选第一个有职责的岗位，无分工时放在未定位区。删除所在岗位后恢复自动定位。"
                    "workflow_changes.roles 修改岗位 name 和 responsibility。仅修改交叉格时用顶层 duty_changes，"
                    "按小阶段编号、岗位编号指定职责文字，null 清空单格。删除岗位时须同时清空它的全部分工。"
                ),
                "ports": PORTS,
                "instant": sorted(INSTANT),
                "can_hold": sorted(PREFLIGHT),
                "rules": (
                    "ports 按 op 给出各出口必须抵达的操作，每种内置操作各一个。途中可插入多个 step，"
                    "step 从 next 继续，禁止步骤环路。instant 不可延时，can_hold 可改到 hold 等待超期。"
                    "边按数组顺序首个满足全部 when 的条件分流，必须保留一个无条件出口。info 只汇总到 review。"
                    "support 到 join 途中可用有条件边返回 support 返工，support_round 是该机该次绑定已完成的保障次数。"
                    "select_by 仅用于 assign，allow_deferral 仅用于 check，service_mode 仅用于 service。"
                ),
            },
        }

    async def update_model(self, request: EditModel) -> dict[str, Any]:
        if not (request.changes or request.workflow_changes or request.stage_edits or request.duty_changes
                or request.task_changes or request.aircraft_changes
                or request.add_management_roles or request.management_role_changes):
            raise HTTPException(status_code=422, detail="请提供需要修改的模型参数。")
        model, _, _ = await run_in_threadpool(self.workspace.store.settings, self.workspace.id)
        # Resolve structural IDs against the version the assistant read. The
        # store still checks for concurrent writes in its commit transaction.
        if model_revision(model) != request.revision:
            raise ModelConflict("模型已更新，请重新读取后再应用修改。")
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
        _edit_workflow(data, request)
        updated = AirportModel.model_validate(data)
        if model.workflow and model.workflow.nodes and not (updated.workflow and updated.workflow.nodes):
            raise HTTPException(status_code=422, detail="不能用纯文字流程覆盖已应用的执行图，请保留泳道、节点和连线。")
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
