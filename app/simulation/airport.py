"""Airport operations scenario using the shared discrete-event runtime."""

from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, NonNegativeInt, PositiveInt, model_validator

from app.domain.process_ir import StrictModel
from app.simulation.config import DEFAULT_LIMITS
from app.simulation.errors import SimulationRuntimeError
from app.simulation.event_queue import EventQueue
from app.simulation.models import SimulationEvent

Identifier = Annotated[str, Field(min_length=1)]
AircraftState = Literal[
    "available", "reserved", "flying", "maintenance_pending", "repairing", "inspecting"
]
TaskState = Literal[
    "not_arrived", "waiting_aircraft", "assigned", "flying", "completed", "expired"
]


class AirportAircraft(StrictModel):
    id: Identifier
    preparation_minutes: dict[Identifier, NonNegativeInt] = Field(min_length=1)


class AirportTask(StrictModel):
    id: Identifier
    arrival: NonNegativeInt
    dispatch_window_end: PositiveInt
    priority: int
    capability: Identifier
    support_requirement: Identifier
    flight_minutes: PositiveInt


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

    @model_validator(mode="after")
    def validate_model_references(self) -> AirportModel:
        aircraft_ids = {item.id for item in self.aircraft}
        if len(aircraft_ids) != len(self.aircraft):
            raise ValueError("飞机编号重复")
        if len({item.id for item in self.tasks}) != len(self.tasks):
            raise ValueError("任务编号重复")
        for task in self.tasks:
            if task.arrival >= task.dispatch_window_end:
                raise ValueError(f"任务 {task.id} 的到达时间或派飞窗口无效")
            if task.support_requirement not in self.support_minutes:
                raise ValueError(f"任务 {task.id} 引用了未配置的保障要求")
        return self


class AirportExperiment(StrictModel):
    end: PositiveInt
    fault: InjectedFault


class AirportScenario(AirportModel, AirportExperiment):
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


@dataclass
class _Task:
    spec: AirportTask
    state: TaskState = "not_arrived"
    aircraft: _Aircraft | None = None
    plan: _CrewJob | None = None
    aircraft_wait_since: float | None = None
    assignments: int = 0


@dataclass(eq=False)
class _CrewJob:
    id: str
    aircraft: _Aircraft
    task: _Task | None
    requested: float
    starts: float
    duration: int

    @property
    def ends(self) -> float:
        return self.starts + self.duration

    @property
    def kind(self) -> str:
        return "support" if self.task is not None else "maintenance"


class _TaskController:
    def select_aircraft(self, task: _Task, fleet: list[_Aircraft]) -> _Aircraft | None:
        return next(
            (
                aircraft
                for aircraft in fleet
                if aircraft.healthy
                and aircraft.state == "available"
                and task.spec.capability in aircraft.spec.preparation_minutes
            ),
            None,
        )

    def can_dispatch(self, task: _Task, aircraft: _Aircraft, now: float) -> bool:
        return (
            task.state == "assigned"
            and task.aircraft is aircraft
            and aircraft.healthy
            and aircraft.state == "reserved"
            and now < task.spec.dispatch_window_end
        )


class _SupportController:
    def __init__(self) -> None:
        self.active: _CrewJob | None = None
        self.pending: list[_CrewJob] = []
        self.sequence = 0

    def next_free(self, now: float) -> float:
        last = self.pending[-1] if self.pending else self.active
        return last.ends if last is not None else now

    def reserve(
        self, now: float, aircraft: _Aircraft, task: _Task | None, duration: int
    ) -> _CrewJob:
        self.sequence += 1
        job = _CrewJob(f"job-{self.sequence}", aircraft, task, now, self.next_free(now), duration)
        self.pending.append(job)
        return job

    def plan_support(
        self, now: float, task: _Task, aircraft: _Aircraft, base_minutes: int
    ) -> _CrewJob | None:
        duration = base_minutes + aircraft.spec.preparation_minutes[task.spec.capability]
        if self.next_free(now) + duration >= task.spec.dispatch_window_end:
            return None
        return self.reserve(now, aircraft, task, duration)

    def cancel(self, job: _CrewJob, now: float) -> list[tuple[_CrewJob, float]]:
        self.pending.remove(job)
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
    def __init__(self, scenario: AirportScenario) -> None:
        self.scenario = scenario
        self.fleet = [_Aircraft(item) for item in sorted(scenario.aircraft, key=lambda item: item.id)]
        self.tasks = [
            _Task(item)
            for item in sorted(scenario.tasks, key=lambda item: (-item.priority, item.arrival, item.id))
        ]
        self.task_controller = _TaskController()
        self.support_controller = _SupportController()
        self.queue = EventQueue[Callable[[], None]]()
        self.events: list[SimulationEvent] = []
        self.now: float = 0

    def run(self) -> AirportResult:
        self.queue.push(self.scenario.fault.time, self._fault)
        for task in self.tasks:
            self.queue.push(task.spec.arrival, partial(self._arrive, task))
            self.queue.push(task.spec.dispatch_window_end, partial(self._expire, task))
        for self.now, handle in self.queue.through(self.scenario.end, DEFAULT_LIMITS.max_events):
            handle()
            self._settle()
        active = self.support_controller.active
        return AirportResult(
            end=self.scenario.end,
            tasks={task.spec.id: task.state for task in self.tasks},
            aircraft={aircraft.spec.id: aircraft.state for aircraft in self.fleet},
            active_crew_job=active.id if active is not None else None,
            events=self.events,
        )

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

    def _settle(self) -> None:
        for task in self.tasks:
            if task.state == "waiting_aircraft" and self.now < task.spec.dispatch_window_end:
                self._assign(task)
            if task.state == "assigned" and task.plan is None:
                self._plan_support(task)

        job = self.support_controller.start_next()
        if job is None:
            return
        self._job_event("crew_started", "support_system", job, waited=self.now - job.requested)
        if job.task is None:
            job.aircraft.state = "repairing"
            self._job_event("repair_started", "support_system", job)
            self.queue.push(
                self.now + self.scenario.fault.repair_minutes, partial(self._finish_repair, job)
            )
        self.queue.push(job.ends, partial(self._finish_job, job))

    def _assign(self, task: _Task) -> None:
        aircraft = self.task_controller.select_aircraft(task, self.fleet)
        if aircraft is None:
            if task.aircraft_wait_since is None:
                task.aircraft_wait_since = self.now
                self._emit(
                    "waiting_for_aircraft", "task_controller", task.spec.id,
                    fleet={
                        item.spec.id: {"healthy": item.healthy, "state": item.state}
                        for item in self.fleet
                    },
                )
            return

        aircraft.task = task
        aircraft.state = "reserved"
        task.aircraft = aircraft
        task.state = "assigned"
        task.assignments += 1
        wait = 0 if task.aircraft_wait_since is None else self.now - task.aircraft_wait_since
        task.aircraft_wait_since = None
        self._emit(
            "aircraft_assigned", "task_controller", task.spec.id,
            aircraft_id=aircraft.spec.id, attempt=task.assignments, waited=wait,
            healthy=aircraft.healthy, capability=task.spec.capability,
        )

    def _plan_support(self, task: _Task) -> None:
        aircraft = task.aircraft
        assert aircraft is not None
        base = self.scenario.support_minutes[task.spec.support_requirement]
        active = self.support_controller.active
        job = self.support_controller.plan_support(self.now, task, aircraft, base)
        if job is None:
            return
        task.plan = job
        self._job_event(
            "support_plan_created", "support_controller", job,
            support_requirement=task.spec.support_requirement, base_minutes=base,
            aircraft_preparation_minutes=aircraft.spec.preparation_minutes[task.spec.capability],
            active_job_id=active.id if active is not None else None,
        )
        if job.starts > self.now:
            self._job_event("waiting_for_crew", "support_controller", job)

    def _unbind(self, task: _Task, reason: str) -> None:
        aircraft = task.aircraft
        assert aircraft is not None
        if task.plan is not None:
            job = task.plan
            if self.support_controller.active is job:
                self._job_event("support_plan_invalidated", "support_controller", job, reason=reason)
            else:
                changes = self.support_controller.cancel(job, self.now)
                self._job_event("support_plan_cancelled", "support_controller", job, reason=reason)
                for updated, previous in changes:
                    self._job_event(
                        "crew_plan_adjusted", "support_controller", updated, previous_start=previous
                    )
            task.plan = None
        self._emit(
            "aircraft_unbound", "task_controller", task.spec.id,
            aircraft_id=aircraft.spec.id, reason=reason,
        )
        task.aircraft = None
        aircraft.task = None
        if aircraft.healthy:
            aircraft.state = "available"

    def _fault(self) -> None:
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
            self._unbind(task, "preflight_fault")
            task.state = "waiting_aircraft"
        job = self.support_controller.reserve(
            self.now, aircraft, None, fault.repair_minutes + fault.inspection_minutes
        )
        self._job_event("maintenance_planned", "support_controller", job)

    def _finish_repair(self, job: _CrewJob) -> None:
        job.aircraft.state = "inspecting"
        self._job_event("repair_completed", "support_system", job)
        self._job_event("inspection_started", "support_system", job)

    def _finish_job(self, job: _CrewJob) -> None:
        assert self.support_controller.active is job
        aircraft = job.aircraft
        task = job.task
        if task is None:
            assert aircraft.state == "inspecting"
            self._job_event("inspection_passed", "support_system", job)
            aircraft.healthy = True
            aircraft.state = "available"
            self._emit("aircraft_available", "aircraft_fleet", aircraft.spec.id, reason="inspection_passed")
        elif task.plan is job:
            self._job_event("support_completed", "support_system", job)
        self.support_controller.active = None
        self._job_event("crew_released", "support_system", job)
        if task is not None and task.plan is job:
            task.plan = None
            self._dispatch(task, aircraft)

    def _dispatch(self, task: _Task, aircraft: _Aircraft) -> None:
        if not self.task_controller.can_dispatch(task, aircraft, self.now):
            raise SimulationRuntimeError("dispatch_blocked", f"任务 {task.spec.id} 未通过派飞复核")
        task.state = "flying"
        aircraft.state = "flying"
        self._emit("task_dispatched", "task_controller", task.spec.id, aircraft_id=aircraft.spec.id)
        self.queue.push(self.now + task.spec.flight_minutes, partial(self._finish_task, task, aircraft))

    def _finish_task(self, task: _Task, aircraft: _Aircraft) -> None:
        task.state = "completed"
        self._emit("task_completed", "task_table", task.spec.id, aircraft_id=aircraft.spec.id)
        self._unbind(task, "task_completed")
        self._emit("aircraft_available", "aircraft_fleet", aircraft.spec.id, reason="task_completed")

    def _expire(self, task: _Task) -> None:
        if task.state in ("waiting_aircraft", "assigned"):
            if task.aircraft is not None:
                self._unbind(task, "dispatch_window_closed")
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
