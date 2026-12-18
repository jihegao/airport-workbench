"""Structural edits shared by workflow drafts and the model development assistant."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from app.model import StrictModel
from app.simulation.management import RoleText
from app.simulation.workflow import AirportWorkflow, WorkflowEdge, WorkflowNode, WorkflowOperation, WorkflowSection

Position = Annotated[int, Field(ge=1, strict=True)]


class AddPhase(StrictModel):
    action: Literal["add_phase"]
    id: RoleText
    name: RoleText
    position: Position | None = None


class AddStep(StrictModel):
    action: Literal["add_step"]
    id: RoleText
    name: RoleText
    phase: RoleText
    edge_id: RoleText
    position: Position | None = None
    minutes: float = Field(default=0, ge=0, strict=True)


class RestoreStep(StrictModel):
    action: Literal["restore_step"]
    id: RoleText
    phase: RoleText
    position: Position | None = None


class Rename(StrictModel):
    action: Literal["rename_phase", "rename_step"]
    id: RoleText
    name: RoleText


class MovePhase(StrictModel):
    action: Literal["move_phase"]
    id: RoleText
    position: Position


class MoveStep(StrictModel):
    action: Literal["move_step"]
    id: RoleText
    phase: RoleText
    position: Position


class Delete(StrictModel):
    action: Literal["delete_phase", "delete_step"]
    id: RoleText
    move_to: RoleText | None = None


StageEdit = Annotated[
    AddPhase | AddStep | RestoreStep | Rename | MovePhase | MoveStep | Delete,
    Field(discriminator="action"),
]


class StageEditError(ValueError):
    """A requested edit does not apply to the current structure."""


def _find(items, key, label):
    for item in items:
        if item.id == key:
            return item
    raise StageEditError(f"{label} {key} 不存在。")


def _insert(items, item, position):
    if position is None:
        items.append(item)
    elif position > len(items) + 1:
        raise StageEditError(f"位置 {position} 超出范围，请选择第 1 至 {len(items) + 1} 位。")
    else:
        items.insert(position - 1, item)


def _steps(flow, phase):
    return sorted((node for node in flow.nodes if node.phase == phase), key=lambda n: n.row)


def _renumber(steps):
    for index, node in enumerate(steps, 1):
        node.row = index


def _place_step(flow, node, phase, position):
    _find(flow.phases, phase, "目标阶段")
    steps = _steps(flow, phase)
    _insert(steps, node, position)
    node.phase = phase
    _renumber(steps)
    flow.nodes.append(node)


def _delete_phase(flow, edit):
    phase = _find(flow.phases, edit.id, "阶段")
    steps = _steps(flow, phase.id)
    notes = [role for role in flow.roles if phase.id in role.activities]
    if len(flow.phases) == 1:
        raise StageEditError("需保留一个阶段来放置小阶段。")
    if steps or notes:
        if not edit.move_to or edit.move_to == phase.id:
            raise StageEditError("请指定其他阶段 move_to，承接该阶段的小阶段和岗位事项。")
        dest = _find(flow.phases, edit.move_to, "承接阶段")
        combined = _steps(flow, dest.id) + steps
        for node in steps:
            node.phase = dest.id
        _renumber(combined)
        for role in notes:
            role.activities.setdefault(dest.id, []).extend(role.activities.pop(phase.id))
    elif edit.move_to:
        raise StageEditError("空阶段无需指定承接阶段。")
    flow.phases.remove(phase)


def _delete_step(flow, edit):
    node = _find(flow.nodes, edit.id, "小阶段")
    outgoing = [edge for edge in flow.edges if edge.source == node.id]
    if len(flow.nodes) == 1:
        raise StageEditError("需保留一个小阶段来承接仿真动作。")
    if node.op == "step" and not node.operations and len(outgoing) == 1:
        if edit.move_to:
            raise StageEditError("普通步骤删除后自动接续，无需指定承接小阶段。")
        # A valid step with just one outgoing edge always has a single default next.
        link = outgoing[0]
        for edge in flow.edges:
            if edge.target == node.id:
                edge.target = link.target
        flow.edges.remove(link)
    else:
        if not edit.move_to or edit.move_to == node.id:
            raise StageEditError("请指定其他小阶段 move_to，承接内置动作或分支及其交接。")
        dest = _find(flow.nodes, edit.move_to, "承接小阶段")
        operation = WorkflowOperation.model_validate(node.model_dump(include=set(WorkflowOperation.model_fields)))
        dest.operations.extend([operation, *node.operations])
    flow.nodes.remove(node)
    _renumber(_steps(flow, node.phase))


def _add_step(flow, edit):
    if any(op.id == edit.id for node in flow.nodes for op in (node, *node.operations)):
        raise StageEditError(f"小阶段或动作编号 {edit.id} 已存在。")
    link = _find(flow.edges, edit.edge_id, "连线")
    if link.port == "info":
        raise StageEditError("信息汇总线不能插入执行步骤，请选择执行交接。")
    source = _find((op for n in flow.nodes for op in (n, *n.operations)), link.source, "来源动作")
    node = WorkflowNode(id=edit.id, name=edit.name, op="step", phase=edit.phase, lane=source.lane, minutes=edit.minutes)
    _place_step(flow, node, edit.phase, edit.position)
    # Preserve the original exit port, condition and priority. Only the new step
    # has a new unconditional exit.
    edge_id = f"after-{edit.id}"
    used = {edge.id for edge in flow.edges}
    index = 2
    while edge_id in used:
        edge_id = f"after-{edit.id}-{index}"
        index += 1
    flow.edges.append(WorkflowEdge(id=edge_id, source=node.id, target=link.target))
    link.target = node.id


def edit_stages(workflow: AirportWorkflow, edits: list[StageEdit]) -> AirportWorkflow:
    flow = workflow.model_copy(deep=True)
    for edit in edits:
        if isinstance(edit, AddPhase):
            if any(phase.id == edit.id for phase in flow.phases):
                raise StageEditError(f"阶段编号 {edit.id} 已存在。")
            _insert(flow.phases, WorkflowSection(id=edit.id, name=edit.name), edit.position)
        elif isinstance(edit, AddStep):
            _add_step(flow, edit)
        elif isinstance(edit, RestoreStep):
            owner = next((n for n in flow.nodes if any(op.id == edit.id for op in n.operations)), None)
            if not owner:
                raise StageEditError(f"找不到被承接的动作 {edit.id}。")
            op = _find(owner.operations, edit.id, "执行动作")
            owner.operations.remove(op)
            node = WorkflowNode(**op.model_dump(), phase=edit.phase)
            _place_step(flow, node, edit.phase, edit.position)
        elif isinstance(edit, Rename):
            if edit.action == "rename_phase":
                _find(flow.phases, edit.id, "阶段").name = edit.name
            else:
                _find(flow.nodes, edit.id, "小阶段").name = edit.name
        elif isinstance(edit, MovePhase):
            phase = _find(flow.phases, edit.id, "阶段")
            flow.phases.remove(phase)
            _insert(flow.phases, phase, edit.position)
        elif isinstance(edit, MoveStep):
            node = _find(flow.nodes, edit.id, "小阶段")
            flow.nodes.remove(node)
            _renumber(_steps(flow, node.phase))
            _place_step(flow, node, edit.phase, edit.position)
        elif edit.action == "delete_phase":
            _delete_phase(flow, edit)
        else:
            _delete_step(flow, edit)
    return AirportWorkflow.model_validate(flow.model_dump())
