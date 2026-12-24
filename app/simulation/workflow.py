"""Editable airport process graph. Domain operations own physical state transitions."""

from __future__ import annotations

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import Field, StrictFloat, model_validator

from app.model import StrictModel
from app.simulation.management import RoleText


class WorkflowSection(StrictModel):
    id: RoleText
    name: RoleText


class WorkflowRole(StrictModel):
    id: RoleText
    name: RoleText
    responsibility: str = ""
    activities: dict[RoleText, list[RoleText]] = Field(
        default_factory=dict, description="阶段编号对应的有序工作事项，未分配的阶段可省略"
    )


# A flight and a crew reservation are asynchronous operations. These are their
# typed handoffs, not node IDs. Intermediate activities and routing live in the model.
PORTS = {
    "receive": {"next": "assign"},
    "assign": {"next": "support"},
    "support": {"next": "join"},
    "join": {"next": "fly", "expired": "outcome"},
    "fly": {"next": "monitor", "result": "outcome"},
    "monitor": {"fault": "repair", "landed": "check"},
    "repair": {"next": "assign"},
    "check": {"next": "service"},
    "service": {"next": "release"},
    "release": {"next": "assign"},
    "outcome": {"next": "review"},
    "review": {},
}
PREFLIGHT = {("receive", "next"), ("assign", "next"), ("support", "next"), ("join", "next")}
INSTANT = {("fly", "next"), ("fly", "result"), ("join", "expired"), ("outcome", "next")}


class WorkflowOperation(StrictModel):
    id: RoleText
    name: RoleText
    lane: RoleText
    op: Literal[
        "receive", "assign", "support", "join", "fly", "monitor", "repair",
        "check", "service", "release", "outcome", "review", "step", "hold",
    ]
    detail: str = ""
    minutes: float = Field(default=0, ge=0, strict=True, description="step 等待分钟，support 和 repair 追加班组占用分钟")
    select_by: Literal["id", "least_sorties", "shortest_preparation"] | None = None
    allow_deferral: bool | None = Field(default=None, strict=True)
    service_mode: Literal["same_day", "turnaround", "servicing"] | None = None

    @model_validator(mode="after")
    def check_options(self) -> WorkflowOperation:
        if self.minutes and self.op not in {"step", "support", "repair"}:
            raise ValueError(f"节点 {self.id} 不支持耗时，请插入 step")
        for option, operation in (("select_by", "assign"), ("allow_deferral", "check"), ("service_mode", "service")):
            if getattr(self, option) is not None and self.op != operation:
                raise ValueError(f"{option} 仅适用于 {operation}")
        return self


class WorkflowNode(WorkflowOperation):
    phase: RoleText
    row: int = Field(default=1, ge=1, strict=True, description="同阶段内的显示顺序，按升序排列")
    block_role: RoleText | None = Field(
        default=None, description="流程块所在交叉格的岗位编号。null 按岗位列表顺序自动定位到首个有职责的岗位"
    )
    participants: dict[RoleText, RoleText] = Field(default_factory=dict, description="岗位 id 到本节点具体动作")
    operations: list[WorkflowOperation] = Field(
        default_factory=list, description="本小阶段承接的其他执行动作，原交接线继续引用动作编号"
    )


class WorkflowCondition(StrictModel):
    field: Literal["time", "priority", "window_remaining", "aircraft_count", "sorties", "support_round",
                   "task_id", "aircraft_id", "capability", "support_requirement", "status"]
    op: Literal["eq", "ne", "gt", "ge", "lt", "le"]
    value: StrictFloat | RoleText

    @model_validator(mode="after")
    def valid_comparison(self) -> WorkflowCondition:
        numeric = self.field in {"time", "priority", "window_remaining", "aircraft_count", "sorties", "support_round"}
        if numeric != isinstance(self.value, float) or not numeric and self.op not in {"eq", "ne"}:
            raise ValueError(f"条件 {self.field} 比较类型错误，文本只支持 eq/ne，数值请用数字")
        return self

    def matches(self, values: dict) -> bool:
        if self.field not in values:
            return False
        a, b = values[self.field], self.value
        return {"eq": a == b, "ne": a != b, "gt": a > b, "ge": a >= b, "lt": a < b, "le": a <= b}[self.op]


class WorkflowEdge(StrictModel):
    id: RoleText
    source: RoleText
    target: RoleText
    port: Literal["next", "expired", "result", "fault", "landed", "info"] = "next"
    label: str = ""
    when: list[WorkflowCondition] = Field(default_factory=list, description="条件全部满足才通过，按数组先后匹配，最后使用无条件出口")


class AirportWorkflow(StrictModel):
    name: RoleText
    phases: list[WorkflowSection]
    roles: list[WorkflowRole]
    lanes: list[WorkflowSection] = Field(default_factory=list)
    nodes: list[WorkflowNode] = Field(default_factory=list)
    edges: list[WorkflowEdge] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_workflow(self) -> AirportWorkflow:
        def ids(items, label):
            keys = {item.id for item in items}
            if len(keys) != len(items):
                raise ValueError(f"流程{label}编号重复")
            return keys

        phases = ids(self.phases, "阶段")
        roles = ids(self.roles, "岗位")
        lanes = ids(self.lanes, "泳道")
        ids([op for node in self.nodes for op in (node, *node.operations)], "节点或动作")
        ids(self.edges, "连线")
        for role in self.roles:
            unknown = role.activities.keys() - phases
            if unknown:
                raise ValueError(f"{role.name} 引用了不存在的阶段 {sorted(unknown)}")
        for node in self.nodes:
            if node.phase not in phases or any(op.lane not in lanes for op in (node, *node.operations)):
                raise ValueError(f"节点 {node.id} 引用了不存在的阶段或泳道")
            if unknown := node.participants.keys() - roles:
                raise ValueError(f"节点 {node.id} 引用了不存在的岗位 {sorted(unknown)}")
            if node.block_role is not None and node.block_role not in roles:
                raise ValueError(f"流程块 {node.id} 的显示岗位 {node.block_role} 不存在")
        if self.nodes or self.edges or self.lanes:
            WorkflowGraph(self).validate()
        return self


class WorkflowGraph:
    def __init__(self, flow: AirportWorkflow):
        self.nodes = {op.id: op for node in flow.nodes for op in (node, *node.operations)}
        self.owners = {op.id: node for node in flow.nodes for op in (node, *node.operations)}
        self.actions = {n.op: n for n in self.nodes.values() if n.op in PORTS}
        self.routes: dict[tuple[str, str], list[WorkflowEdge]] = defaultdict(list)
        for edge in flow.edges:
            self.routes[edge.source, edge.port].append(edge)

    def validate(self) -> None:
        if missing := PORTS.keys() - self.actions.keys():
            raise ValueError(f"缺少执行节点 {sorted(missing)}")
        if sum(n.op in PORTS for n in self.nodes.values()) != len(PORTS):
            raise ValueError("内置执行节点不能重复，新增活动请使用 step 或 hold")
        for (source, port), edges in self.routes.items():
            if source not in self.nodes or any(e.target not in self.nodes for e in edges):
                raise ValueError(f"连线 {source}/{port} 引用了不存在的节点")
            op = self.nodes[source].op
            if port == "info":
                if op == "review" or any(e.when or self.nodes[e.target].op != "review" for e in edges):
                    raise ValueError("信息连线只能无条件汇入讲评")
                continue
            if port not in PORTS.get(op, {"next"} if op == "step" else {}):
                raise ValueError(f"节点 {source} 不支持出口 {port}")
            if sum(not e.when for e in edges) != 1:
                raise ValueError(f"节点 {source} 的 {port} 须有一条无条件出口")
        steps = {n.id for n in self.nodes.values() if n.op == "step"}
        try:
            TopologicalSorter({key: [e.target for e in self.routes[key, "next"] if e.target in steps]
                               for key in steps}).prepare()
        except CycleError as error:
            raise ValueError(f"自定义步骤存在无限环路 {error.args[1]}") from error
        visited = set()
        for op, ports in PORTS.items():
            for port, expected in ports.items():
                origin = self.actions[op].id
                pending = [(origin, port)]
                seen = set()
                while pending:
                    key = pending.pop()
                    if key in seen:
                        continue
                    seen.add(key)
                    if not self.routes[key]:
                        raise ValueError(f"节点 {key[0]} 缺少 {key[1]} 出口")
                    for edge in self.routes[key]:
                        target = self.nodes[edge.target]
                        visited.add(target.id)
                        if op == "support" and target.op == "support" and edge.when:
                            # Rework re-enters a real, strictly positive-duration crew job.
                            continue
                        if target.op == "step":
                            if (op, port) in INSTANT and target.minutes:
                                raise ValueError(f"同步事件 {origin}/{port} 不能插入耗时步骤")
                            pending.append((target.id, "next"))
                        elif target.op == "hold" and (op, port) in PREFLIGHT:
                            continue
                        elif target.op != expected:
                            raise ValueError(f"连线 {edge.id} 不能绕过 {expected}，请连接对应节点或插入 step")
        if orphan := self.nodes.keys() - visited - {self.actions["receive"].id}:
            raise ValueError(f"存在孤立节点 {sorted(orphan)}")

    def choose(self, source: str, port: str, values: dict) -> WorkflowEdge:
        for edge in self.routes[source, port]:
            if not edge.when:
                default = edge
            elif all(test.matches(values) for test in edge.when):
                return edge
        return default


# Physical events point back to the operation which produced them. The actual
# order, conditions and path through intermediate nodes are recorded separately.
EVENT_ACTIONS = {
    "support_window_missed": "support", "task_arrived": "receive", "waiting_for_aircraft": "assign", "aircraft_assigned": "assign",
    "task_dispatched": "fly", "task_expired": "outcome", "task_completed": "outcome",
    "task_interrupted": "outcome", "fault_detected": "monitor", "aircraft_unbound": "monitor",
    "deferred_flight_started": "monitor", "postflight_check_requested": "check",
    "postflight_check_started": "check", "postflight_check_completed": "check",
    "postflight_fault_decision": "check", "postflight_fault_deferred": "check",
    "postflight_deferral_expired": "repair", "postflight_preventive_decision": "service",
    "postflight_service_decision": "service", "aircraft_available": "release",
    "spare_wait": "repair", "spares_available": "repair", "repair_resources_unavailable": "repair",
}


def event_action(event: str, data: dict) -> str:
    if event == "management_decision":
        return "support" if data["output"] == "support_order" else "assign"
    if data.get("postflight"):
        return "service"
    if event == "aircraft_unbound" and data["reason"] == "dispatch_window_closed":
        return "outcome"
    if event == "aircraft_available" and data["reason"] == "inspection_passed":
        return "repair"
    if event in EVENT_ACTIONS:
        return EVENT_ACTIONS[event]
    return {"maintenance": "repair", "check": "check", "support": "support"}.get(
        data.get("job_kind", "support"), "service"
    )
