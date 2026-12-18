"""Compile the airport model and run independent stochastic samples."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from pydantic import Field

from app.model import StrictModel
from app.simulation.airport import (
    AirportCompiledScenario,
    AirportModel,
    AirportReliability,
    AirportResult,
    AirportSupportStep,
    PostflightJob,
    _Aircraft,
    _AirportRuntime,
    _Allocation,
    _CrewJob,
    _Task,
)
from app.simulation.errors import SimulationRuntimeError


class AirportBatchSettings(StrictModel):
    random_seed: int = Field(default=2026, ge=0, le=2**32 - 1, strict=True)
    sample_count: int = Field(default=1, ge=1, le=1000, strict=True)
    record_replay: bool = Field(default=False, strict=True)


class AirportSample(StrictModel):
    index: int
    seed: int
    metrics: dict[str, float | None]


class AirportBatchResult(StrictModel):
    scenario: AirportCompiledScenario
    settings: AirportBatchSettings
    metrics: dict[str, float | None]
    samples: list[AirportSample]


def compile_airport(model: AirportModel) -> AirportCompiledScenario:
    """Derive the horizon and validate the model, including management decisions."""
    end = max(task.dispatch_window_end + task.flight_minutes for task in model.tasks)
    return AirportCompiledScenario.model_validate({**model.model_dump(), "end": end})


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


@dataclass
class _Demand:
    personnel: int
    resources: dict[str, int]
    requested_at: float
    allocated: bool = False
    personnel_minutes: float = 0
    resource_minutes: float = 0

    def allocate(self, minutes: float, steps: list[AirportSupportStep]) -> None:
        self.allocated = True
        if not steps:
            self.personnel_minutes = self.personnel * minutes
            self.resource_minutes = sum(self.resources.values()) * minutes
            return
        for step in steps:
            occupied = min(step.minutes, minutes)
            self.personnel_minutes += step.personnel * occupied
            self.resource_minutes += sum(step.resources.values()) * occupied
            minutes -= occupied

_Fault = tuple[str, AirportReliability]
_MINUTES_PER_DAY = 1440


@dataclass
class _Postflight:
    flight_minutes: float = 0
    takeoff_at: float = 0
    landed_task: str | None = None
    latent_faults: list[_Fault] = field(default_factory=list)
    deferred_fault: _Fault | None = None
    deferral_deadline: float | None = None
    flew_with_deferral: bool = False
    corrective_postflight: bool = False


# These are observation points for the base diagram. Decisions and messages
# complete in one event; waits and execution have separate boundaries.
_INSTANT_BLOCKS = {
    "task_arrived": ("arrival", "requirements"),
    "waiting_for_aircraft": ("assign", "fleet"),
    "aircraft_assigned": ("assign", "fleet", "lock", "aircraft-requirements"),
    "support_plan_created": ("plan", "crew-state"),
    "support_plan_rejected": ("plan", "crew-state"),
    "support_completed": ("feedback",),
    "task_dispatched": ("ready", "dispatch"),
    "task_completed": ("outcome",),
    "task_interrupted": ("outcome",),
    "task_expired": ("outcome", "status"),
    "fault_detected": ("fault", "unavailable", "status"),
    "maintenance_planned": ("repair-plan",),
    "postflight_fault_decision": ("postflight-fault",),
    "postflight_fault_deferred": ("defer-fault",),
    "postflight_preventive_decision": ("preventive-decision",),
    "postflight_service_decision": ("postflight-plan",),
}


class _BatchRuntime(_AirportRuntime):
    def __init__(self, scenario: AirportCompiledScenario, seed: int) -> None:
        super().__init__(scenario)
        self.random = random.Random(seed)
        self.task_by_id = {task.spec.id: task for task in self.tasks}
        self.demands: list[_Demand] = []
        self.allocation_demand: dict[_Allocation, _Demand] = {}
        self.job_demand: dict[_CrewJob, _Demand] = {}
        self.aircraft_waiting_tasks: set[str] = set()
        self.crew_waiting_jobs: set[str] = set()
        self.used_aircraft: set[str] = set()
        self.re_sortie_preparation: list[float] = []
        self.failed_flights: dict[str, list[str]] = {}
        self.postflight = {aircraft.spec.id: _Postflight() for aircraft in self.fleet}

    def _emit(self, event_type: str, actor: str, entity_id: str, **data: Any) -> None:
        if self.graph and actor in {"support_system", "support_controller"} and entity_id in self.repair_tasks:
            data.setdefault("flight_task_id", self.repair_tasks[entity_id].spec.id)
        checks = list(_INSTANT_BLOCKS.get(event_type, ()))
        if event_type == "management_decision":
            checks.extend(f"management:{role_id}" for role_id in data["role_ids"])
        if self.support_controller.managed and (
            event_type == "crew_plan_adjusted"
            or (event_type == "support_plan_cancelled" and data["reason"] == "window_after_reorder")
        ):
            checks.append("plan")
        if event_type == "aircraft_unbound" and data["reason"] in {"in_flight_fault", "preflight_fault"}:
            checks.append("reassign")
        if event_type == "aircraft_available":
            if data["reason"] == "postflight_complete":
                checks.append("postflight-ready")
            checks.append("wake")
            if data["reason"] == "inspection_passed":
                checks.append("restore")
        entries, exits = list(checks), list(checks)
        if event_type == "postflight_job_instant":
            entries.append(data["job_kind"])
            exits.append(data["job_kind"])
        if event_type == "postflight_check_started":
            entries.append("postflight-check")
        if event_type == "postflight_check_completed":
            exits.append("postflight-check")
        if event_type in {"crew_started", "crew_released"} and data["job_kind"] in {
            "preventive", "turnaround", "servicing",
        }:
            (entries if event_type == "crew_started" else exits).append(data["job_kind"])
        if event_type == "waiting_for_aircraft":
            self.aircraft_waiting_tasks.add(entity_id)
            entries.append("wait-aircraft")
        if event_type in {"aircraft_assigned", "task_expired"} and entity_id in self.aircraft_waiting_tasks:
            exits.append("wait-aircraft")
            self.aircraft_waiting_tasks.remove(entity_id)
        if event_type == "waiting_for_crew":
            self.crew_waiting_jobs.add(data["job_id"])
            entries.append("wait-crew")
        if event_type in {"crew_started", "support_plan_cancelled"} and data["job_id"] in self.crew_waiting_jobs:
            exits.append("wait-crew")
            self.crew_waiting_jobs.remove(data["job_id"])
        if event_type == "crew_started" and data["job_kind"] == "support":
            entries.append("work")
        if event_type == "crew_released" and data["job_kind"] == "support":
            exits.append("work")
        if event_type == "task_dispatched":
            entries.append("flight")
        if event_type in {"task_completed", "task_interrupted"}:
            exits.append("flight")
        if event_type in {"repair_started", "inspection_passed"}:
            block = "postflight-repair" if data.get("postflight") else "repair"
            (entries if event_type == "repair_started" else exits).append(block)
        data.update(block_entries=entries, block_exits=exits)
        super()._emit(event_type, actor, entity_id, **data)

    def _fits(self, demand: _Demand) -> bool:
        return (demand.personnel <= self.scenario.personnel_capacity
                and all(n <= self.scenario.resource_capacity[key] for key, n in demand.resources.items()))

    def _support_demand(self, steps: list[AirportSupportStep]) -> _Demand:
        resources: dict[str, int] = {}
        for step in steps:
            for key, quantity in step.resources.items():
                resources[key] = max(resources.get(key, 0), quantity)
        return _Demand(max((step.personnel for step in steps), default=1), resources, self.now)

    def _plan_support(self, task: _Task, allocation: _Allocation) -> _CrewJob | None:
        demand = self.allocation_demand.get(allocation)
        if demand is None:
            steps = self.scenario.support_steps.get(task.spec.support_requirement, [])
            demand = self._support_demand(steps)
            self.demands.append(demand)
            self.allocation_demand[allocation] = demand
            if not self._fits(demand):
                self._emit(
                    "support_resources_unavailable", "support_controller", allocation.aircraft.spec.id,
                    task_id=task.spec.id, personnel=demand.personnel, resources=demand.resources,
                )
        if not self._fits(demand):
            return None
        return super()._plan_support(task, allocation)

    def _job_event(self, event_type: str, actor: str, job: _CrewJob, **data: Any) -> None:
        ground = self.postflight[job.aircraft.spec.id]
        if job.kind != "support":
            if ground.landed_task is not None:
                data["flight_task_id"] = ground.landed_task
            if job.kind == "maintenance" and ground.corrective_postflight:
                data["postflight"] = True
        demand = self.job_demand.get(job)
        if event_type == "support_plan_created" and job.task is not None:
            demand = self.allocation_demand[job.task.allocations[job.aircraft.spec.id]]
            self.job_demand[job] = demand
        if demand is not None:
            data.setdefault("personnel", demand.personnel)
            data.setdefault("resources", demand.resources)
            if event_type == "crew_started":
                occupied = max(0, min(job.ends, self.scenario.end) - self.now)
                demand.allocate(occupied, job.postflight_steps)
        if demand is not None and event_type == "support_completed":
            self.allocation_demand.pop(job.task.allocations[job.aircraft.spec.id])
            if job.aircraft.spec.id in self.used_aircraft:
                self.re_sortie_preparation.append(self.now - demand.requested_at)
        super()._job_event(event_type, actor, job, **data)
        if event_type == "crew_started" and job.postflight_kind == "check":
            self._emit("postflight_check_started", "support_system", job.aircraft.spec.id,
                       task_id=ground.landed_task, job_id=job.id)

    def _dispatch(self, task: _Task) -> None:
        # Exponential flight exposure is memoryless, so a new sortie can
        # draw from the same profile as a continuation of the prior flight.
        super()._dispatch(task)
        for allocation in task.allocations.values():
            aircraft = allocation.aircraft
            self.used_aircraft.add(aircraft.spec.id)
            ground = self.postflight[aircraft.spec.id]
            ground.takeoff_at = self.now
            if ground.deferred_fault is not None:
                ground.flew_with_deferral = True
                self._emit("deferred_flight_started", "aircraft_fleet", aircraft.spec.id,
                           task_id=task.spec.id, component=ground.deferred_fault[0])
            profiles = aircraft.spec.components
            if aircraft.spec.reliability is not None:
                profiles = {"airframe": aircraft.spec.reliability}
            failures = [
                (self.random.expovariate(1.0) * profile.mtbf_minutes, component, profile)
                for component, profile in sorted(profiles.items())
                if ground.deferred_fault is None or component != ground.deferred_fault[0]
            ]
            immediate = min(
                (failure for failure in failures
                 if failure[2].fault_detection == "in_flight" and failure[0] < task.spec.flight_minutes),
                key=lambda failure: failure[0], default=None,
            )
            exposure = immediate[0] if immediate is not None else task.spec.flight_minutes
            ground.latent_faults = [
                (component, profile) for delay, component, profile in failures
                if profile.fault_detection == "postflight" and delay < exposure
            ]
            if immediate is not None:
                delay, component, profile = immediate
                self.queue.push(self.now + delay, partial(self._fail_aircraft, task, aircraft, component, profile))

    def _fail_aircraft(
        self, task: _Task, aircraft: _Aircraft, component: str, profile: AirportReliability,
    ) -> None:
        aircraft.healthy = False
        aircraft.state = "maintenance_pending"
        self.failed_flights.setdefault(task.spec.id, []).append(aircraft.spec.id)
        self.repair_tasks[aircraft.spec.id] = task
        self._emit("fault_detected", "aircraft_fleet", aircraft.spec.id,
                   task_id=task.spec.id, component=component)
        self._unbind(task, aircraft, "in_flight_fault")
        ground = self.postflight[aircraft.spec.id]
        ground.flight_minutes += self.now - ground.takeoff_at
        faults = [(component, profile), *ground.latent_faults]
        ground.latent_faults.clear()
        if ground.deferred_fault is not None:
            faults.append(ground.deferred_fault)
        self._route("monitor", partial(self._start_corrective_repair, aircraft, faults),
                    port="fault", task=task, aircraft=aircraft)

    def _start_corrective_repair(self, aircraft: _Aircraft, faults: list[_Fault], *, postflight: bool = False) -> None:
        ground = self.postflight[aircraft.spec.id]
        ground.deferred_fault = None
        ground.deferral_deadline = None
        ground.flew_with_deferral = False
        ground.corrective_postflight = postflight
        aircraft.healthy = False
        aircraft.state = "maintenance_pending"
        demand = _Demand(self.scenario.repair_personnel, self.scenario.repair_resources, self.now)
        self.demands.append(demand)
        if not self._fits(demand):
            self._emit(
                "repair_resources_unavailable", "support_controller", aircraft.spec.id,
                personnel=demand.personnel, resources=demand.resources, postflight=postflight,
            )
            return
        delay = max(
            0 if self.random.random() < profile.spare_hit_rate else profile.spare_delay_minutes
            for _, profile in faults
        )
        if delay:
            self._emit("spare_wait", "support_system", aircraft.spec.id, delay=delay, component=faults[0][0],
                       postflight=postflight)
            self.queue.push(self.now + delay, partial(self._plan_repair, aircraft, faults, demand))
        else:
            self._plan_repair(aircraft, faults, demand)

    def _plan_repair(self, aircraft: _Aircraft, faults: list[_Fault], demand: _Demand) -> None:
        self._emit("spares_available", "support_system", aircraft.spec.id,
                   postflight=self.postflight[aircraft.spec.id].corrective_postflight)
        repair, test_duration, tests = 0.0, 0.0, 0
        for _, profile in faults:
            repair += self.random.expovariate(1.0) * profile.mttr_minutes
            attempts = 1
            if profile.test_minutes and profile.test_pass_rate < 1:
                repeat_draw = math.log1p(-self.random.random()) / math.log1p(-profile.test_pass_rate)
                if not math.isfinite(repeat_draw):
                    raise SimulationRuntimeError("test_duration_overflow", "验收通过率过小，无法计算验收用时")
                attempts += int(repeat_draw)
            tests += attempts
            test_duration += profile.test_minutes * attempts
        if self.graph and not self.postflight[aircraft.spec.id].corrective_postflight:
            repair += self.graph.actions["repair"].minutes
        duration = repair + test_duration
        if not math.isfinite(duration):
            raise SimulationRuntimeError("maintenance_duration_overflow", "维修或验收用时超出仿真范围")
        job = self.support_controller.reserve(self.now, aircraft, None, duration)
        job.repair_minutes = repair
        self.job_demand[job] = demand
        self._queue_plan("maintenance_planned", job, test_attempts=tests)

    def _finish_task(self, task: _Task) -> None:
        failed = self.failed_flights.get(task.spec.id)
        if not failed:
            super()._finish_task(task)
            return
        task.state = "interrupted"
        self._outcome(task, "task_interrupted", failed_aircraft_ids=failed)
        for allocation in list(task.allocations.values()):
            self._release_after_flight(task, allocation.aircraft)

    def _release_after_flight(self, task: _Task, aircraft: _Aircraft) -> None:
        self._unbind(task, aircraft, "task_completed")
        ground = self.postflight[aircraft.spec.id]
        ground.landed_task = task.spec.id
        ground.flight_minutes += self.now - ground.takeoff_at
        aircraft.state = "postflight_check"
        self._route("monitor", partial(self._start_check, task, aircraft),
                    port="landed", task=task, aircraft=aircraft)

    def _start_check(self, task: _Task, aircraft: _Aircraft) -> None:
        if "check" in self.scenario.postflight_jobs:
            self._emit("postflight_check_requested", "aircraft_fleet", aircraft.spec.id, task_id=task.spec.id)
            self._plan_ground_job(aircraft, "check", 0, partial(self._finish_postflight_check, aircraft))
            return
        self._emit("postflight_check_started", "aircraft_fleet", aircraft.spec.id, task_id=task.spec.id)
        duration = aircraft.spec.postflight.inspection_minutes
        if duration:
            self.queue.push(self.now + duration, partial(self._finish_postflight_check, aircraft))
        else:
            self._finish_postflight_check(aircraft)

    def _end_of_day(self) -> float:
        return (self.now // _MINUTES_PER_DAY + 1) * _MINUTES_PER_DAY

    def _same_day_tasks(self, aircraft: _Aircraft) -> list[_Task]:
        end_of_day = self._end_of_day()
        return [
            task for task in self.tasks if task.spec.capability in aircraft.spec.preparation_minutes
            and self.now < task.spec.dispatch_window_end and task.spec.arrival < end_of_day
            and task.state in {"not_arrived", "waiting_aircraft"}
        ]

    def _finish_postflight_check(self, aircraft: _Aircraft) -> None:
        ground = self.postflight[aircraft.spec.id]
        faults = list(ground.latent_faults)
        ground.latent_faults.clear()
        if ground.deferred_fault is not None:
            faults.append(ground.deferred_fault)
        components = [name for name, _ in faults]
        self._emit("postflight_check_completed", "aircraft_fleet", aircraft.spec.id,
                   task_id=ground.landed_task, components=components)
        self._route("check", partial(self._serve, aircraft, faults),
                    task=self.task_by_id[ground.landed_task], aircraft=aircraft)

    def _serve(self, aircraft: _Aircraft, faults: list[_Fault]) -> None:
        ground = self.postflight[aircraft.spec.id]
        candidates = self._same_day_tasks(aircraft) if faults else []
        can_defer = (
            bool(candidates) and len(faults) == 1 and faults[0][1].allow_deferred_flight
            and not ground.flew_with_deferral
            and (not self.graph or self.graph.actions["check"].allow_deferral is not False)
        )
        decision = "defer" if can_defer else "repair" if faults else "clear"
        self._emit("postflight_fault_decision", "support_controller", aircraft.spec.id,
                   task_id=ground.landed_task, components=[name for name, _ in faults], decision=decision)
        if decision == "repair":
            self._start_corrective_repair(aircraft, faults, postflight=True)
            return
        if decision == "defer":
            deadline = min(self._end_of_day(), max(task.spec.dispatch_window_end for task in candidates))
            ground.deferred_fault = faults[0]
            ground.deferral_deadline = deadline
            self._emit("postflight_fault_deferred", "support_controller", aircraft.spec.id,
                       task_id=ground.landed_task, component=faults[0][0], deadline=deadline)
            self.queue.push(deadline, partial(self._expire_deferral, aircraft, deadline))
        self._plan_preventive(aircraft)

    def _expire_deferral(self, aircraft: _Aircraft, deadline: float) -> None:
        ground = self.postflight[aircraft.spec.id]
        if ground.deferral_deadline == deadline and aircraft.state in {"available", "reserved"}:
            self._force_deferred_repair(aircraft)

    def _force_deferred_repair(self, aircraft: _Aircraft) -> None:
        ground = self.postflight[aircraft.spec.id]
        assert ground.deferred_fault is not None
        aircraft.healthy = False
        if aircraft.task is not None:
            task = aircraft.task
            self._unbind(task, aircraft, "preflight_fault")
            task.state = "waiting_aircraft"
        self._emit("postflight_deferral_expired", "support_controller", aircraft.spec.id,
                   component=ground.deferred_fault[0])
        self._start_corrective_repair(aircraft, [ground.deferred_fault], postflight=True)

    def _restore_after_repair(self, aircraft: _Aircraft) -> None:
        if self.postflight[aircraft.spec.id].landed_task is None:
            super()._restore_after_repair(aircraft)
            return
        aircraft.healthy = True
        self._plan_preventive(aircraft)

    def _plan_preventive(self, aircraft: _Aircraft) -> None:
        ground = self.postflight[aircraft.spec.id]
        interval = aircraft.spec.postflight.preventive_interval_minutes
        due = interval is not None and ground.flight_minutes >= interval
        self._emit("postflight_preventive_decision", "support_controller", aircraft.spec.id,
                   task_id=ground.landed_task, due=due, flight_minutes=ground.flight_minutes)
        if due:
            self._plan_ground_job(aircraft, "preventive", aircraft.spec.postflight.preventive_minutes,
                                  partial(self._finish_preventive, aircraft))
        else:
            self._plan_postflight_support(aircraft)

    def _finish_preventive(self, aircraft: _Aircraft) -> None:
        self.postflight[aircraft.spec.id].flight_minutes = 0
        self._plan_postflight_support(aircraft)

    def _plan_postflight_support(self, aircraft: _Aircraft) -> None:
        ground = self.postflight[aircraft.spec.id]
        candidates = self._same_day_tasks(aircraft)
        rules = aircraft.spec.postflight
        mode = self.graph.actions["service"].service_mode if self.graph else None
        kind = mode if mode in {"turnaround", "servicing"} else ("turnaround" if candidates else "servicing")
        minutes = rules.turnaround_minutes if candidates else rules.servicing_minutes
        self._emit("postflight_service_decision", "support_controller", aircraft.spec.id,
                   task_id=ground.landed_task, job_kind=kind, next_tasks=[task.spec.id for task in candidates])
        self._plan_ground_job(aircraft, kind, minutes, partial(self._finish_postflight_support, aircraft))

    def _plan_ground_job(
        self, aircraft: _Aircraft, kind: PostflightJob, minutes: float, complete: Callable[[], None],
    ) -> None:
        aircraft.state = "postflight_check" if kind == "check" else "ground_support"
        steps = self.scenario.postflight_jobs.get(kind, [])
        if steps:
            minutes = sum(step.minutes for step in steps)
        if not minutes:
            self._emit("postflight_job_instant", "support_system", aircraft.spec.id,
                       task_id=self.postflight[aircraft.spec.id].landed_task, job_kind=kind)
            complete()
            return
        if steps:
            demand = self._support_demand(steps)
        elif kind == "preventive":
            demand = _Demand(self.scenario.repair_personnel, self.scenario.repair_resources, self.now)
        else:
            demand = _Demand(1, {}, self.now)
        self.demands.append(demand)
        if not self._fits(demand):
            self._emit("postflight_resources_unavailable", "support_controller", aircraft.spec.id,
                       job_kind=kind, task_id=self.postflight[aircraft.spec.id].landed_task,
                       personnel=demand.personnel, resources=demand.resources)
            return
        job = self.support_controller.reserve(self.now, aircraft, None, minutes)
        job.postflight_kind = kind
        job.postflight_steps = steps
        job.complete_postflight = complete
        self.job_demand[job] = demand
        self._queue_plan("postflight_job_planned", job)

    def _finish_postflight_support(self, aircraft: _Aircraft) -> None:
        task = self.task_by_id[self.postflight[aircraft.spec.id].landed_task]
        self._route("service", partial(self._route, "release", partial(self._make_available, aircraft),
                                       task=task, aircraft=aircraft), task=task, aircraft=aircraft)

    def _make_available(self, aircraft: _Aircraft) -> None:
        ground = self.postflight[aircraft.spec.id]
        if ground.deferral_deadline is not None and self.now >= ground.deferral_deadline:
            self._force_deferred_repair(aircraft)
            return
        ground.landed_task = None
        aircraft.state = "available"
        self._emit("aircraft_available", "aircraft_fleet", aircraft.spec.id, reason="postflight_complete",
                   deferred_component=ground.deferred_fault[0] if ground.deferred_fault else None)

    def metric_totals(self, result: AirportResult) -> dict[str, tuple[float, float]]:
        end = self.scenario.end
        aircraft_minutes = len(self.fleet) * end
        unavailable_since: dict[str, float] = {}
        downtime = 0.0
        sorties = 0
        for event in result.events:
            if event.event_type in {
                "fault_detected", "postflight_check_requested", "postflight_check_started", "postflight_deferral_expired",
            }:
                unavailable_since.setdefault(event.entity_id, event.time)
            if event.event_type == "workflow_transition" and event.data["port"] == "landed":
                unavailable_since.setdefault(event.entity_id, event.time)
            if event.event_type == "aircraft_available" and event.entity_id in unavailable_since:
                downtime += event.time - unavailable_since.pop(event.entity_id)
            if event.event_type == "task_dispatched":
                sorties += len(event.data["aircraft_ids"]) if "aircraft_ids" in event.data else 1
        downtime += sum(end - time for time in unavailable_since.values())
        allocated = [demand for demand in self.demands if demand.allocated]
        planned = sum(task.spec.aircraft_count for task in self.tasks)
        return {
            "availability": (aircraft_minutes - downtime, aircraft_minutes),
            "sorties_per_aircraft_day": (sorties * 1440, aircraft_minutes),
            "sortie_fulfillment": (sorties, planned),
            "re_sortie_preparation_minutes": (sum(self.re_sortie_preparation), len(self.re_sortie_preparation)),
            "personnel_satisfaction": (sum(d.personnel for d in allocated), sum(d.personnel for d in self.demands)),
            "personnel_utilization": (sum(d.personnel_minutes for d in allocated), self.scenario.personnel_capacity * end),
            "resource_satisfaction": (sum(sum(d.resources.values()) for d in allocated),
                                      sum(sum(d.resources.values()) for d in self.demands)),
            "resource_utilization": (sum(d.resource_minutes for d in allocated),
                                     sum(self.scenario.resource_capacity.values()) * end),
        }


def run_batch(model: AirportModel, settings: AirportBatchSettings) -> tuple[AirportBatchResult, list[AirportResult]]:
    scenario = compile_airport(model)
    generator = random.Random(settings.random_seed)
    totals: dict[str, tuple[float, float]] = {}
    samples: list[AirportSample] = []
    traces: list[AirportResult] = []
    for index in range(1, settings.sample_count + 1):
        seed = generator.getrandbits(32)
        runtime = _BatchRuntime(scenario, seed)
        result = runtime.run()
        metrics = runtime.metric_totals(result)
        for key, (numerator, denominator) in metrics.items():
            previous_sum, previous_weight = totals.get(key, (0, 0))
            totals[key] = (previous_sum + numerator, previous_weight + denominator)
        if settings.record_replay:
            samples.append(AirportSample(
                index=index, seed=seed, metrics={key: _ratio(*value) for key, value in metrics.items()},
            ))
            traces.append(result)
    return AirportBatchResult(
        scenario=scenario, settings=settings, samples=samples,
        metrics={key: _ratio(*value) for key, value in totals.items()},
    ), traces
