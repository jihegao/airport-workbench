"""Management positions can rank eligible candidates at three airport decisions."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.model import StrictModel

PostflightJob = Literal["check", "preventive", "turnaround", "servicing"]
JobKind = Literal["support", "maintenance", PostflightJob]
Decision = Literal["task_order", "aircraft_selection", "support_order"]
RoleText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ManagementRule(StrictModel):
    output: Decision = Field(description="任务控制员的任务排序、合格飞机选择，或保障控制员的未开工作业排序")
    input: Literal[
        "task_priority", "window_remaining", "waiting_minutes", "preparation_minutes",
        "sorties", "job_minutes", "job_kind",
    ] = Field(description=(
        "task_order 可用 task_priority、window_remaining、waiting_minutes。"
        "aircraft_selection 可用 preparation_minutes、sorties。"
        "support_order 可用 job_kind、job_minutes、waiting_minutes、task_priority（仅派飞保障有任务优先级）。"
    ))
    weight: float = Field(default=1, strict=True, gt=0, description=(
        "各岗位加权求和，高分优先。剩余窗口、准备时间、累计架次、作业用时取负值，"
        "优先级和等待时间取正值，匹配作业类别加一次权重。"
    ))
    job_kind: JobKind | None = Field(default=None, description="仅输入为 job_kind 时必填，指定优先的作业类别")

    @model_validator(mode="after")
    def validate_connection(self) -> ManagementRule:
        allowed = {
            "task_order": {"task_priority", "window_remaining", "waiting_minutes"},
            "aircraft_selection": {"preparation_minutes", "sorties"},
            "support_order": {"job_kind", "job_minutes", "waiting_minutes", "task_priority"},
        }
        if self.input not in allowed[self.output]:
            raise ValueError(f"输入 {self.input} 不能用于 {self.output}")
        if (self.input == "job_kind") != (self.job_kind is not None):
            raise ValueError("仅按作业类别排序时须指定 job_kind")
        return self

    def score(self, values: dict) -> float:
        value = values[self.input]
        if self.input == "job_kind":
            return self.weight if self.job_kind == value else 0
        if self.input in {"window_remaining", "preparation_minutes", "sorties", "job_minutes"}:
            value = -value
        return self.weight * value


class AirportManagementRole(StrictModel):
    id: RoleText
    name: RoleText
    responsibility: RoleText
    enabled: bool = Field(default=True, strict=True)
    rules: list[ManagementRule] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_rules(self) -> AirportManagementRole:
        if len({(rule.output, rule.input, rule.job_kind) for rule in self.rules}) != len(self.rules):
            raise ValueError(f"管理岗位 {self.name} 的输入输出关系重复，请合并权重")
        return self
