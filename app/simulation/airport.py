"""Airport operations scenario using the shared discrete-event runtime."""

from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from math import isfinite
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from pydantic import Field, NonNegativeFloat, NonNegativeInt, PositiveFloat, PositiveInt, model_validator

from app.model import StrictModel
from app.simulation.errors import SimulationRuntimeError
from app.simulation.event_queue import EventQueue
from app.simulation.management import AirportManagementRole, Decision, JobKind, ManagementRule, PostflightJob
from app.simulation.models import SimulationEvent

MAX_EVENTS = 1_000_000

Identifier = Annotated[str, Field(min_length=1)]
AircraftState = Literal[
    "available", "reserved", "flying", "maintenance_pending", "repairing", "inspecting",
    "postflight_check", "ground_support",
]
TaskState = Literal[
    "not_arrived", "waiting_aircraft", "assigned", "flying", "completed", "expired", "interrupted"
]
Candidate = TypeVar("Candidate")


class AirportReliability(StrictModel):
    mtbf_minutes: PositiveFloat
    mttr_minutes: PositiveFloat
    spare_hit_rate: float = Field(default=1, ge=0, le=1)
    spare_delay_minutes: NonNegativeFloat = 0
    test_minutes: NonNegativeFloat = 0
    test_pass_rate: float = Field(default=1, gt=0, le=1)
    fault_detection: Literal["in_flight", "postflight"] = "in_flight"
    allow_deferred_flight: bool = False

    @model_validator(mode="after")
    def valid_deferral(self) -> AirportReliability:
        if self.allow_deferred_flight and self.fault_detection != "postflight":
            raise ValueError("只有飞行后检查发现的故障可配置带故飞行")
        return self


class AirportPostflight(StrictModel):
    inspection_minutes: NonNegativeFloat = 0
    preventive_interval_minutes: PositiveFloat | None = None
    preventive_minutes: NonNegativeFloat = 0
    turnaround_minutes: NonNegativeFloat = 0
    servicing_minutes: NonNegativeFloat = 0


class AirportAircraft(StrictModel):
    id: Identifier
    preparation_minutes: dict[Identifier, NonNegativeInt] = Field(min_length=1)
    reliability: AirportReliability | None = None
    components: dict[Identifier, AirportReliability] = Field(default_factory=dict)
    postflight: AirportPostflight = Field(default_factory=AirportPostflight)

    @model_validator(mode="after")
    def one_failure_basis(self) -> AirportAircraft:
        if self.reliability is not None and self.components:
            raise ValueError("同一架飞机只能选择整机或组件故障模型")
        return self


class AirportTask(StrictModel):
    id: Identifier
    arrival: NonNegativeInt
    dispatch_window_end: PositiveInt
    priority: int
    capability: Identifier
    support_requirement: Identifier
    flight_minutes: PositiveInt
    aircraft_count: PositiveInt = 1


class AirportSupportStep(StrictModel):
    name: Identifier
    minutes: PositiveInt
    personnel: NonNegativeInt = 1
    resources: dict[Identifier, PositiveInt] = Field(default_factory=dict)


SupportSteps = Annotated[list[AirportSupportStep], Field(min_length=1)]


class InjectedFault(StrictModel):
    time: NonNegativeInt
    aircraft_id: Identifier
    repair_minutes: PositiveInt
    inspection_minutes: PositiveInt


class AirportModel(StrictModel):
    crew_id: Identifier
    aircraft: list[AirportAircraft] = Field(min_length=1)
    tasks: list[AirportTask] = Field(min_length=1)
    support_minutes: dict[Identifier, PositiveInt] = Field(min_length=1)
    support_steps: dict[Identifier, SupportSteps] = Field(default_factory=dict)
    postflight_jobs: dict[PostflightJob, SupportSteps] = Field(default_factory=dict)
    personnel_capacity: PositiveInt = 1
    resource_capacity: dict[Identifier, NonNegativeInt] = Field(default_factory=dict)
    repair_personnel: NonNegativeInt = 1
    repair_resources: dict[Identifier, PositiveInt] = Field(default_factory=dict)
    management_roles: list[AirportManagementRole] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_model_references(self) -> AirportModel:
        aircraft_ids = {item.id for item in self.aircraft}
        if len(aircraft_ids) != len(self.aircraft):
            raise ValueError("飞机编号重复")
        if len({item.id for item in self.tasks}) != len(self.tasks):
            raise ValueError("任务编号重复")
        if len({role.id for role in self.management_roles}) != len(self.management_roles):
            raise ValueError("管理岗位编号重复")
        for task in self.tasks:
            if task.arrival >= task.dispatch_window_end:
                raise ValueError(f"任务 {task.id} 的到达时间或派飞窗口无效")
            if task.support_requirement not in self.support_minutes:
                raise ValueError(f"任务 {task.id} 引用了未配置的保障要求")
        for job_id, steps in self.support_steps.items():
            if sum(step.minutes for step in steps) != self.support_minutes.get(job_id):
                raise ValueError(f"保障作业 {job_id} 的步骤用时之和须等于标准用时")
        referenced = set(self.repair_resources)
        for jobs in (self.support_steps, self.postflight_jobs):
            for steps in jobs.values():
                for step in steps:
                    referenced.update(step.resources)
        missing = referenced - self.resource_capacity.keys()
        if missing:
            raise ValueError(f"未定义的保障资源：{', '.join(sorted(missing))}")
        return self


class AirportExperiment(StrictModel):
    end: PositiveInt
    fault: InjectedFault


class AirportCompiledScenario(AirportModel):
    end: PositiveInt


class AirportScenario(AirportCompiledScenario, AirportExperiment):
    @model_validator(mode="after")
    def validate_experiment_references(self) -> AirportScenario:
        if self.fault.aircraft_id not in {item.id for item in self.aircraft} or self.fault.time > self.end:
            raise ValueError("故障注入必须指向机群中的飞机并处于仿真时段内")
        for task in self.tasks:
            if task.arrival > self.end:
                raise ValueError(f"任务 {task.id} 的到达时间超过仿真结束时间")
        return self


class AirportResult(StrictModel):
    time_unit: Literal["minute"] = "minute"
    end: int
    tasks: dict[str, TaskState]
    aircraft: dict[str, AircraftState]
    active_crew_job: str | None
    events: list[SimulationEvent]


@dataclass
class _Aircraft:
    spec: AirportAircraft
    state: AircraftState = "available"
    healthy: bool = True
    task: _Task | None = None
    sorties: int = 0


@dataclass(eq=False)
class _Allocation:
    aircraft: _Aircraft
    plan: _CrewJob | None = None
    ready: bool = False
    deferred_job: _CrewJob | None = None


@dataclass
class _Task:
    spec: AirportTask
    state: TaskState = "not_arrived"
    allocations: dict[str, _Allocation] = field(default_factory=dict)
    aircraft_wait_since: float | None = None
    assignments: int = 0


@dataclass(eq=False)
class _CrewJob:
    id: str
    aircraft: _Aircraft
    task: _Task | None
    requested: float
    starts: float
    duration: float
    repair_minutes: float | None = None
    postflight_kind: PostflightJob | None = None
    postflight_steps: list[AirportSupportStep] = field(default_factory=list)
    complete_postflight: Callable[[], None] | None = None

    @property
    def ends(self) -> float:
        return self.starts + self.duration

    @property
    def kind(self) -> JobKind:
        return self.postflight_kind or ("support" if self.task is not None else "maintenance")


class _TaskController:
    def eligible_aircraft(self, task: _Task, fleet: list[_Aircraft]) -> list[_Aircraft]:
        return [
            aircraft for aircraft in fleet
            if aircraft.healthy and aircraft.state == "available"
            and task.spec.capability in aircraft.spec.preparation_minutes
        ]

    def can_dispatch(self, task: _Task, now: float) -> bool:
        return (
            task.state == "assigned"
            and len(task.allocations) == task.spec.aircraft_count
            and now < task.spec.dispatch_window_end
            and all(
                allocation.ready and allocation.aircraft.healthy
                and allocation.aircraft.state == "reserved"
                for allocation in task.allocations.values()
            )
        )


class _SupportController:
    def __init__(self, managed: bool) -> None:
        self.managed = managed
        self.active: _CrewJob | None = None
        self.pending: list[_CrewJob] = []
        self.sequence = 0

    def next_free(self, now: float) -> float:
        last = self.pending[-1] if self.pending else self.active
        return last.ends if last is not None else now

    def reserve(
        self, now: float, aircraft: _Aircraft, task: _Task | None, duration: float
    ) -> _CrewJob:
        self.sequence += 1
        job = _CrewJob(f"job-{self.sequence}", aircraft, task, now, self.next_free(now), duration)
        self.pending.append(job)
        return job

    def plan_support(
        self, now: float, task: _Task, allocation: _Allocation, base_minutes: int
    ) -> _CrewJob | None:
        aircraft = allocation.aircraft
        duration = base_minutes + aircraft.spec.preparation_minutes[task.spec.capability]
        # A managed request may move ahead of pending work. Only active work is fixed.
        earliest = self.active.ends if self.active is not None else now
        start = earliest if self.managed else self.next_free(now)
        if start + duration >= task.spec.dispatch_window_end:
            return None
        if allocation.deferred_job is not None:
            self.pending.append(allocation.deferred_job)
            return allocation.deferred_job
        return self.reserve(now, aircraft, task, duration)

    def cancel(self, job: _CrewJob, now: float) -> list[tuple[_CrewJob, float]]:
        self.pending.remove(job)
        if self.managed:
            return []  # Recompute once, together with new requests at this time.
        starts = self.active.ends if self.active is not None else now
        changes = []
        for pending in self.pending:
            previous = pending.starts
            pending.starts = starts
            starts = pending.ends
            if previous != pending.starts:
                changes.append((pending, previous))
        return changes

    def start_next(self) -> _CrewJob | None:
        if self.active is None and self.pending:
            self.active = self.pending.pop(0)
            return self.active
        return None


class _AirportRuntime:
    def __init__(self, scenario: AirportCompiledScenario) -> None:
        self.scenario = scenario
        self.fleet = [_Aircraft(item) for item in sorted(scenario.aircraft, key=lambda item: item.id)]
        self.tasks = [
            _Task(item)
            for item in sorted(scenario.tasks, key=lambda item: (-item.priority, item.arrival, item.id))
        ]
        self.rules: dict[Decision, list[tuple[str, ManagementRule]]] = {}
        for role in scenario.management_roles:
            if role.enabled:
                for rule in role.rules:
                    self.rules.setdefault(rule.output, []).append((role.id, rule))
        self.task_controller = _TaskController()
        self.support_controller = _SupportController("support_order" in self.rules)
        self.new_plans: dict[_CrewJob, tuple[str, dict[str, Any]]] = {}
        self.pending_removed = False
        self.queue = EventQueue[Callable[[], None]]()
        self.events: list[SimulationEvent] = []
        self.now: float = 0

    def run(self) -> AirportResult:
        self._schedule_initial_faults()
        for task in self.tasks:
            self.queue.push(task.spec.arrival, partial(self._arrive, task))
            self.queue.push(task.spec.dispatch_window_end, partial(self._expire, task))
        for self.now, handle in self.queue.through(self.scenario.end, MAX_EVENTS):
            handle()
            # Rank simultaneous arrivals and releases together. Preserve the original
            # event-by-event process for models without enabled positions.
            if not self.rules or not self.queue.has_event_at(self.now):
                self._settle()
        active = self.support_controller.active
        return AirportResult(
            end=self.scenario.end,
            tasks={task.spec.id: task.state for task in self.tasks},
            aircraft={aircraft.spec.id: aircraft.state for aircraft in self.fleet},
            active_crew_job=active.id if active is not None else None,
            events=self.events,
        )

    def _schedule_initial_faults(self) -> None:
        if isinstance(self.scenario, AirportScenario):
            self.queue.push(self.scenario.fault.time, self._fault)

    def _emit(self, event_type: str, actor: str, entity_id: str, **data: Any) -> None:
        self.events.append(
            SimulationEvent(
                seq=len(self.events), time=self.now, event_type=event_type,
                entity_id=entity_id, data={"actor": actor, **data},
            )
        )

    def _job_event(self, event_type: str, actor: str, job: _CrewJob, **data: Any) -> None:
        self._emit(
            event_type, actor, job.aircraft.spec.id,
            job_id=job.id, job_kind=job.kind, crew_id=self.scenario.crew_id,
            task_id=job.task.spec.id if job.task is not None else None,
            planned_start=job.starts, planned_end=job.ends, **data,
        )

    def _arrive(self, task: _Task) -> None:
        task.state = "waiting_aircraft"
        self._emit("task_arrived", "task_table", task.spec.id, capability=task.spec.capability)

    def _rank(
        self, output: Decision, candidates: list[Candidate], inputs: Callable[[Candidate], dict[str, Any]],
        *, task_id: str | None = None,
    ) -> list[Candidate]:
        rules = self.rules.get(output)
        if not rules or not candidates:
            return candidates
        ranked = []
        for item in candidates:
            values = inputs(item)
            try:
                score = sum(rule.score(values) for _, rule in rules)
                if not isfinite(score):
                    raise OverflowError
            except OverflowError as exc:
                raise SimulationRuntimeError(
                    "management_score_overflow", f"管理岗位 {output} 的得分超出数值范围，请减小权重或输入值",
                ) from exc
            ranked.append((item, {**values, "score": score}))
        # Stable ties retain normal task priority, fleet ID or queue order.
        ranked.sort(key=lambda pair: pair[1]["score"], reverse=True)
        self._emit(
            "management_decision", "management", task_id or output, output=output,
            role_ids=list(dict.fromkeys(role_id for role_id, _ in rules)),
            ranking=[values for _, values in ranked],
        )
        return [item for item, _ in ranked]

    def _settle(self) -> None:
        tasks = self.tasks
        if "task_order" in self.rules:
            waiting = []
            for task in tasks:
                if task.state != "waiting_aircraft" or self.now >= task.spec.dispatch_window_end:
                    continue
                eligible = self.task_controller.eligible_aircraft(task, self.fleet)
                if len(eligible) + len(task.allocations) < task.spec.aircraft_count:
                    self._wait_for_aircraft(task)
                else:
                    waiting.append(task)
            ordered = self._rank("task_order", waiting, lambda task: {
                "id": task.spec.id, "task_priority": task.spec.priority,
                "window_remaining": task.spec.dispatch_window_end - self.now,
                "waiting_minutes": self.now - task.spec.arrival,
            })
            tasks = [task for task in tasks if task.state == "assigned"] + ordered
        deferred = []
        for task in tasks:
            if task.state == "waiting_aircraft" and self.now < task.spec.dispatch_window_end:
                self._assign(task)
            if task.state == "assigned":
                for allocation in task.allocations.values():
                    if not allocation.ready and allocation.plan is None:
                        if allocation.deferred_job is None:
                            self._plan_support(task, allocation)
                        else:
                            deferred.append((task, allocation))

        if self.support_controller.managed:
            # Only a change to queue membership can free an earlier slot.
            if self.new_plans or self.pending_removed:
                for task, allocation in deferred:
                    self._plan_support(task, allocation)
            self.pending_removed = False
            self._schedule_pending()
        job = self.support_controller.start_next()
        if job is None:
            return
        self._job_event("crew_started", "support_system", job, waited=self.now - job.requested)
        if job.kind == "maintenance":
            assert job.repair_minutes is not None
            job.aircraft.state = "repairing"
            self._job_event("repair_started", "support_system", job)
            self.queue.push(
                self.now + job.repair_minutes, partial(self._finish_repair, job)
            )
        elif job.postflight_steps:
            self._schedule_support_steps(job, job.postflight_steps)
        elif job.task is not None:
            self._schedule_support_steps(job, self.scenario.support_steps.get(job.task.spec.support_requirement, []))
        self.queue.push(job.ends, partial(self._finish_job, job))

    def _schedule_support_steps(self, job: _CrewJob, steps: list[AirportSupportStep]) -> None:
        elapsed = 0
        for number, step in enumerate(steps, start=1):
            start = partial(self._support_step_event, job, "support_step_started", number, step)
            complete = partial(self._support_step_event, job, "support_step_completed", number, step)
            if not elapsed:
                start()
            else:
                self.queue.push(self.now + elapsed, start)
            elapsed += step.minutes
            self.queue.push(self.now + elapsed, complete)

    def _support_step_event(
        self, job: _CrewJob, event_type: str, number: int, step: AirportSupportStep
    ) -> None:
        if job.postflight_kind is not None:
            self._job_event(
                event_type, "support_system", job, step_number=number, step_name=step.name,
                step_minutes=step.minutes, personnel=step.personnel, resources=step.resources,
            )
            return
        assert job.task is not None
        allocation = job.task.allocations.get(job.aircraft.spec.id)
        if allocation is not None and allocation.plan is job:
            self._job_event(event_type, "support_system", job, step_number=number, step_name=step.name)

    def _wait_for_aircraft(self, task: _Task) -> None:
        if task.aircraft_wait_since is None:
            task.aircraft_wait_since = self.now
            self._emit(
                "waiting_for_aircraft", "task_controller", task.spec.id,
                fleet={
                    item.spec.id: {"healthy": item.healthy, "state": item.state}
                    for item in self.fleet
                },
            )

    def _assign(self, task: _Task) -> None:
        needed = task.spec.aircraft_count - len(task.allocations)
        candidates = self.task_controller.eligible_aircraft(task, self.fleet)
        if len(candidates) < needed:
            self._wait_for_aircraft(task)
            return

        selected = self._rank("aircraft_selection", candidates, lambda aircraft: {
            "id": aircraft.spec.id, "preparation_minutes": aircraft.spec.preparation_minutes[task.spec.capability],
            "sorties": aircraft.sorties,
        }, task_id=task.spec.id)[:needed]
        task.state = "assigned"
        task.assignments += 1
        wait = 0 if task.aircraft_wait_since is None else self.now - task.aircraft_wait_since
        task.aircraft_wait_since = None
        for aircraft in selected:
            aircraft.task = task
            aircraft.state = "reserved"
            task.allocations[aircraft.spec.id] = _Allocation(aircraft)
            self._emit(
                "aircraft_assigned", "task_controller", task.spec.id,
                aircraft_id=aircraft.spec.id, attempt=task.assignments, waited=wait,
                healthy=aircraft.healthy, capability=task.spec.capability,
            )

    def _plan_support(self, task: _Task, allocation: _Allocation) -> _CrewJob | None:
        aircraft = allocation.aircraft
        base = self.scenario.support_minutes[task.spec.support_requirement]
        active = self.support_controller.active
        job = self.support_controller.plan_support(self.now, task, allocation, base)
        if job is None:
            return None
        allocation.plan = job
        self._queue_plan(
            "support_plan_created", job,
            support_requirement=task.spec.support_requirement, base_minutes=base,
            aircraft_preparation_minutes=aircraft.spec.preparation_minutes[task.spec.capability],
            active_job_id=active.id if active is not None else None,
        )
        return job

    def _queue_plan(self, event_type: str, job: _CrewJob, **data: Any) -> None:
        if self.support_controller.managed:
            self.new_plans[job] = (event_type, data)
        else:
            self._publish_plan(event_type, job, data)

    def _publish_plan(self, event_type: str, job: _CrewJob, data: dict[str, Any]) -> None:
        self._job_event(event_type, "support_controller", job, **data)
        if job.task is not None and job.starts > self.now:
            self._job_event("waiting_for_crew", "support_controller", job)

    def _schedule_pending(self) -> None:
        crew = self.support_controller
        pending = crew.pending
        if self.new_plans:
            pending = self._rank("support_order", pending, lambda job: {
                "id": job.id, "aircraft_id": job.aircraft.spec.id,
                "job_kind": job.kind, "job_minutes": job.duration, "waiting_minutes": self.now - job.requested,
                "task_id": job.task.spec.id if job.task else None,
                "task_priority": job.task.spec.priority if job.task else 0,
            })
        start = crew.active.ends if crew.active is not None else self.now
        crew.pending = []
        for job in pending:
            plan = self.new_plans.get(job)
            if job.task is not None and start + job.duration >= job.task.spec.dispatch_window_end:
                allocation = job.task.allocations[job.aircraft.spec.id]
                allocation.plan = None
                if plan is None:
                    self._job_event("support_plan_cancelled", "support_controller", job, reason="window_after_reorder")
                elif allocation.deferred_job is None:
                    job.starts = start
                    self._job_event("support_plan_rejected", "support_controller", job,
                                    reason="window_after_reorder", deadline=job.task.spec.dispatch_window_end)
                allocation.deferred_job = job
                continue
            previous = job.starts
            job.starts = start
            crew.pending.append(job)
            start = job.ends
            if plan is not None:
                if job.task is not None:
                    job.task.allocations[job.aircraft.spec.id].deferred_job = None
                self._publish_plan(plan[0], job, plan[1])
            elif previous != job.starts:
                self._job_event("crew_plan_adjusted", "support_controller", job, previous_start=previous)
        self.new_plans.clear()

    def _unbind(self, task: _Task, aircraft: _Aircraft, reason: str) -> None:
        allocation = task.allocations.pop(aircraft.spec.id)
        if allocation.plan is not None:
            job = allocation.plan
            if self.support_controller.active is job:
                self._job_event("support_plan_invalidated", "support_controller", job, reason=reason)
            else:
                changes = self.support_controller.cancel(job, self.now)
                self.pending_removed = self.support_controller.managed
                self._job_event("support_plan_cancelled", "support_controller", job, reason=reason)
                for updated, previous in changes:
                    self._job_event(
                        "crew_plan_adjusted", "support_controller", updated, previous_start=previous
                    )
        self._emit(
            "aircraft_unbound", "task_controller", task.spec.id,
            aircraft_id=aircraft.spec.id, reason=reason,
        )
        aircraft.task = None
        if aircraft.healthy:
            aircraft.state = "available"

    def _fault(self) -> None:
        assert isinstance(self.scenario, AirportScenario)
        fault = self.scenario.fault
        aircraft = next(item for item in self.fleet if item.spec.id == fault.aircraft_id)
        if aircraft.state == "flying":
            raise SimulationRuntimeError("fault_after_dispatch", "本场景的故障须在派飞前注入")
        aircraft.healthy = False
        aircraft.state = "maintenance_pending"
        task = aircraft.task
        self._emit(
            "fault_detected", "aircraft_fleet", aircraft.spec.id,
            task_id=task.spec.id if task is not None else None,
        )
        if task is not None:
            self._unbind(task, aircraft, "preflight_fault")
            task.state = "waiting_aircraft"
        job = self.support_controller.reserve(
            self.now, aircraft, None, fault.repair_minutes + fault.inspection_minutes
        )
        job.repair_minutes = fault.repair_minutes
        self._queue_plan("maintenance_planned", job)

    def _finish_repair(self, job: _CrewJob) -> None:
        job.aircraft.state = "inspecting"
        self._job_event("repair_completed", "support_system", job)
        self._job_event("inspection_started", "support_system", job)

    def _finish_job(self, job: _CrewJob) -> None:
        assert self.support_controller.active is job
        aircraft = job.aircraft
        task = job.task
        if job.complete_postflight is not None:
            self.support_controller.active = None
            self._job_event("crew_released", "support_system", job)
            job.complete_postflight()
            return
        if task is None:
            assert aircraft.state == "inspecting"
            self._job_event("inspection_passed", "support_system", job)
            self._restore_after_repair(aircraft)
        else:
            allocation = task.allocations.get(aircraft.spec.id)
            if allocation is not None and allocation.plan is job:
                allocation.plan = None
                allocation.ready = True
                self._job_event("support_completed", "support_system", job)
        self.support_controller.active = None
        self._job_event("crew_released", "support_system", job)
        if task is not None and self.task_controller.can_dispatch(task, self.now):
            self._dispatch(task)

    def _restore_after_repair(self, aircraft: _Aircraft) -> None:
        aircraft.healthy = True
        aircraft.state = "available"
        self._emit("aircraft_available", "aircraft_fleet", aircraft.spec.id, reason="inspection_passed")

    def _mission_aircraft(self, task: _Task) -> dict[str, Any]:
        aircraft_ids = list(task.allocations)
        if len(aircraft_ids) == 1:
            return {"aircraft_id": aircraft_ids[0]}
        return {"aircraft_ids": aircraft_ids}

    def _dispatch(self, task: _Task) -> None:
        task.state = "flying"
        for allocation in task.allocations.values():
            allocation.aircraft.state = "flying"
            allocation.aircraft.sorties += 1
        self._emit("task_dispatched", "task_controller", task.spec.id, **self._mission_aircraft(task))
        self.queue.push(self.now + task.spec.flight_minutes, partial(self._finish_task, task))

    def _finish_task(self, task: _Task) -> None:
        task.state = "completed"
        self._emit("task_completed", "task_table", task.spec.id, **self._mission_aircraft(task))
        for allocation in list(task.allocations.values()):
            self._release_after_flight(task, allocation.aircraft)

    def _release_after_flight(self, task: _Task, aircraft: _Aircraft) -> None:
        self._unbind(task, aircraft, "task_completed")
        self._emit("aircraft_available", "aircraft_fleet", aircraft.spec.id, reason="task_completed")

    def _expire(self, task: _Task) -> None:
        if task.state in ("waiting_aircraft", "assigned"):
            for allocation in list(task.allocations.values()):
                self._unbind(task, allocation.aircraft, "dispatch_window_closed")
            task.state = "expired"
            self._emit("task_expired", "task_table", task.spec.id)


def run_airport(scenario: AirportScenario) -> AirportResult:
    return _AirportRuntime(scenario).run()


def main() -> None:
    parser = ArgumentParser(description="运行机场运营离散事件仿真并输出 JSON 事件轨迹")
    parser.add_argument("scenario", type=Path)
    args = parser.parse_args()
    scenario = AirportScenario.model_validate_json(args.scenario.read_bytes())
    print(run_airport(scenario).model_dump_json(indent=2))


if __name__ == "__main__":
    main()
