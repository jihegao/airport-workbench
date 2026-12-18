from collections import Counter

import pytest
from pydantic import ValidationError

from app.simulation.airport import AirportModel, AirportScenario, run_airport
from app.simulation.airport_batch import AirportBatchSettings, run_batch
from app.simulation.errors import SimulationRuntimeError


def role(*rules, name="运行协调岗", enabled=True):
    return {"id": name, "name": name, "responsibility": "根据窗口协调派飞与保障", "enabled": enabled, "rules": rules}


def rule(output, signal, weight=1, **details):
    return {"output": output, "input": signal, "weight": weight, **details}


def model_data(count):
    return {
        "crew_id": "G",
        "aircraft": [{"id": f"A{i}", "preparation_minutes": {"x": 0}} for i in range(count)],
        "tasks": [
            {"id": f"T{i}", "priority": count - i, "arrival": 0, "dispatch_window_end": 30,
             "capability": "x", "support_requirement": "short", "flight_minutes": 3}
            for i in range(count)
        ],
        "support_minutes": {"short": 1, "long": 6},
    }


def trace(data, *roles):
    model = AirportModel.model_validate({**data, "management_roles": roles})
    _, (result,) = run_batch(model, AirportBatchSettings(record_replay=True))
    return result


def events(result, kind):
    return [event for event in result.events if event.event_type == kind]


@pytest.mark.parametrize("invalid", [
    {"name": "   "}, {"responsibility": ""}, {"rules": []},
    {"rules": [rule("task_order", "preparation_minutes")]},
    {"rules": [rule("support_order", "job_kind")]},
    {"rules": [rule("support_order", "job_kind", job_kind="unknown")]},
    {"rules": [rule("aircraft_selection", "sorties", job_kind="support")]},
    {"rules": [rule("task_order", "window_remaining", 0)]},
    {"rules": [rule("task_order", "window_remaining", float("inf"))]},
    {"rules": [rule("task_order", "window_remaining", True)]},
    {"rules": [rule("task_order", "task_priority"), rule("task_order", "task_priority", 2)]},
])
def test_reject_invalid_management_roles(invalid):
    position = {**role(rule("task_order", "window_remaining")), **invalid}
    with pytest.raises(ValidationError):
        AirportModel.model_validate({**model_data(1), "management_roles": [position]})


def test_invalid_scores_cannot_be_saved_as_null_in_replay():
    with pytest.raises(SimulationRuntimeError, match="得分超出数值范围"):
        trace(model_data(2), role(rule("task_order", "task_priority", 1e308)))


def test_waiting_tasks_compete_again_on_release_without_ranking_a_busy_fleet():
    data = model_data(3)
    data["aircraft"] = data["aircraft"][:1]
    data["tasks"][1].update(arrival=1, priority=1)
    data["tasks"][2].update(arrival=2, priority=5)
    result = trace(data, role(rule("task_order", "waiting_minutes")))
    assert [(e.time, e.entity_id) for e in events(result, "aircraft_assigned")] == [(0, "T0"), (4, "T1"), (8, "T2")]
    assert [e.time for e in events(result, "management_decision")] == [0, 4, 8]


def test_task_order_excludes_unavailable_capabilities_and_incomplete_groups():
    data = model_data(3)
    data["tasks"][1].update(capability="y")
    data["tasks"][2].update(aircraft_count=2)
    data["aircraft"] = data["aircraft"][:1]
    result = trace(data, role(rule("task_order", "waiting_minutes")))
    decision, = events(result, "management_decision")
    assert [item["id"] for item in decision.data["ranking"]] == ["T0"]
    assert [e.entity_id for e in events(result, "waiting_for_aircraft")] == ["T1", "T2"]
    assert result.tasks == {"T0": "completed", "T1": "expired", "T2": "expired"}


def test_simultaneous_tasks_compete_by_weight_then_choose_only_eligible_aircraft():
    data = model_data(2)
    data["tasks"][0].update(priority=10, dispatch_window_end=20)
    data["tasks"][1].update(dispatch_window_end=3)
    data["aircraft"][0]["preparation_minutes"]["x"] = 4
    data["aircraft"].append({"id": "A-unsupported", "preparation_minutes": {"y": 0}})
    deadline = role(rule("task_order", "window_remaining"), rule("aircraft_selection", "preparation_minutes"))
    priority = role(rule("task_order", "task_priority"), name="任务主管")
    baseline = trace(data)
    assert baseline == trace(data, {**deadline, "enabled": False})
    assert baseline.tasks["T1"] == "expired"
    managed = trace(data, deadline, priority)
    assert managed.tasks == {"T0": "completed", "T1": "completed"}
    assignments = events(managed, "aircraft_assigned")
    assert [(e.entity_id, e.data["aircraft_id"]) for e in assignments] == [("T1", "A1"), ("T0", "A0")]
    order, planes, _ = events(managed, "management_decision")
    assert order.data["role_ids"] == ["运行协调岗", "任务主管"]
    assert [(v["id"], v["score"]) for v in order.data["ranking"]] == [("T1", -2), ("T0", -10)]
    assert planes.entity_id == "T1"
    assert [v["id"] for v in planes.data["ranking"]] == ["A1", "A0"]
    assert order.data["block_entries"] == order.data["block_exits"] == ["management:运行协调岗", "management:任务主管"]
    priority["rules"][0]["weight"] = 2
    assert events(trace(data, deadline, priority), "aircraft_assigned")[0].entity_id == "T0"


def test_sortie_balancing_uses_completed_dispatch_count_and_keeps_group_size():
    data = model_data(3)
    data["tasks"] = data["tasks"][:2]
    data["tasks"][1].update(arrival=5, aircraft_count=2)
    managed = trace(data, role(rule("aircraft_selection", "sorties")))
    assert events(managed, "task_dispatched")[1].data["aircraft_ids"] == ["A1", "A2"]
    assert events(managed, "task_dispatched")[1].time == 7


def test_short_job_can_be_admitted_before_a_longer_reservation_and_capacity_still_applies():
    data = model_data(2)
    data["tasks"][0]["support_requirement"] = "long"
    data["tasks"][1]["dispatch_window_end"] = 3
    position = role(rule("support_order", "job_minutes"))
    assert trace(data).tasks["T1"] == "expired"
    result = trace(data, position)
    assert [(e.data["task_id"], e.time) for e in events(result, "crew_started")] == [("T1", 0), ("T0", 1)]
    assert result.tasks["T1"] == "completed"
    data["support_steps"] = {"short": [{"name": "检查", "minutes": 1, "personnel": 2}]}
    blocked = trace(data, position)
    assert blocked.tasks["T1"] == "expired"
    assert [e.entity_id for e in events(blocked, "support_resources_unavailable")] == ["A1"]
    assert [e.data["task_id"] for e in events(blocked, "crew_started")] == ["T0"]


@pytest.mark.parametrize("followup", [False, True])
def test_repair_and_postflight_reorder_only_pending_work(followup):
    data = model_data(4)
    data["aircraft"][0]["reliability"] = {
        "mtbf_minutes": .001, "mttr_minutes": .1, "spare_hit_rate": 0, "spare_delay_minutes": 3,
    }
    data["tasks"][1]["flight_minutes"] = 1
    data["aircraft"][1]["postflight"] = {"preventive_interval_minutes": 1}
    data["tasks"][2]["support_requirement"] = "long"
    if followup:
        data["tasks"].append({**data["tasks"][1], "id": "next", "arrival": 25})
    data["postflight_jobs"] = {
        kind: [{"name": kind, "minutes": 1}] for kind in ("check", "preventive", "turnaround", "servicing")
    }
    position = role(*[
        rule("support_order", "job_kind", weight, job_kind=kind)
        for kind, weight in (("maintenance", 100), ("check", 90), ("preventive", 80),
                             ("servicing", 70), ("turnaround", 70))
    ])
    assert events(trace(data), "crew_started")[3].entity_id == "A3"
    result = trace(data, position)
    assert result == trace(data, position)
    starts = events(result, "crew_started")
    assert [(e.entity_id, e.data["job_kind"]) for e in starts[:7]] == [
        ("A0", "support"), ("A1", "support"), ("A2", "support"), ("A0", "maintenance"),
        ("A1", "check"), ("A1", "preventive"), ("A1", "turnaround" if followup else "servicing"),
    ]
    assert (starts[2].time, starts[2].data["planned_end"], starts[3].time) == (2, 8, 8)
    assert any(e.entity_id == "A3" and e.time > 8 for e in starts)
    assert [(e.entity_id, e.data["previous_start"]) for e in events(result, "crew_plan_adjusted")[:2]] == [
        ("A3", 8), ("A1", 8),
    ]
    for previous, current in zip(starts, starts[1:]):
        assert previous.data["planned_end"] <= current.time == current.data["planned_start"]


def test_rejected_request_is_not_recreated_on_each_support_step():
    data = model_data(3)
    data["tasks"][0]["support_requirement"] = "long"
    data["support_steps"] = {"long": [{"name": "检查", "minutes": 2}, {"name": "准备", "minutes": 4}]}
    data["tasks"][2]["dispatch_window_end"] = 8
    result = trace(data, role(rule("support_order", "task_priority")))
    decision, = events(result, "management_decision")
    rejected, = events(result, "support_plan_rejected")
    assert rejected.data["job_id"] == decision.data["ranking"][-1]["id"]
    assert rejected.data["planned_end"] == rejected.data["deadline"] == 8
    assert not events(result, "support_plan_cancelled")
    assert [e.data["task_id"] for e in events(result, "crew_started")] == ["T0", "T1"]


def test_new_arrival_reconsiders_same_request_without_duplicate_rejection():
    data = model_data(4)
    data["tasks"][0]["support_requirement"] = "long"
    data["tasks"][2]["dispatch_window_end"] = 8
    data["tasks"][3]["arrival"] = 2
    result = trace(data, role(rule("support_order", "task_priority")))
    rejected, = events(result, "support_plan_rejected")
    assert rejected.entity_id == "A2"
    initial, arrival = events(result, "management_decision")
    assert [e.time for e in (initial, arrival)] == [0, 2]
    for decision in (initial, arrival):
        request, = [item for item in decision.data["ranking"] if item["task_id"] == "T2"]
        assert request["id"] == rejected.data["job_id"]


def test_fault_frees_a_slot_for_a_rejected_request_with_its_original_wait():
    data = model_data(3)
    data["tasks"][0]["support_requirement"] = "long"
    data["tasks"][2]["dispatch_window_end"] = 8
    data["management_roles"] = [role(rule("support_order", "waiting_minutes"))]
    data["fault"] = {"time": 2, "aircraft_id": "A1", "repair_minutes": 2, "inspection_minutes": 1}
    result = run_airport(AirportScenario(**data, end=30))
    assert events(result, "support_plan_rejected")[0].entity_id == "A2"
    retry = events(result, "management_decision")[1].data["ranking"][0]
    assert (retry["task_id"], retry["waiting_minutes"]) == ("T2", 2)
    assert events(result, "crew_started")[1].data["waited"] == 6
    assert result.tasks["T2"] == "completed"


def test_late_priority_job_cancels_only_the_plan_that_would_miss_its_window():
    data = model_data(3)
    data["tasks"][0]["support_requirement"] = "long"
    data["tasks"][1]["dispatch_window_end"] = 8
    data["tasks"][2].update(arrival=2, priority=20)
    result = trace(data, role(rule("support_order", "task_priority")))
    assert result.tasks == {"T0": "completed", "T1": "expired", "T2": "completed"}
    cancelled, = events(result, "support_plan_cancelled")
    assert cancelled.entity_id == "A1" and cancelled.time == 2
    assert [(e.data["task_id"], e.time) for e in events(result, "crew_started")] == [("T0", 0), ("T2", 6)]
    entries = Counter(block for event in result.events for block in event.data["block_entries"])
    exits = Counter(block for event in result.events for block in event.data["block_exits"])
    assert entries == exits


def test_injected_maintenance_can_take_the_next_slot_without_interrupting_crew():
    data = model_data(3)
    data["tasks"] = data["tasks"][:2]
    data["tasks"][0]["support_requirement"] = "long"
    data["management_roles"] = [role(rule("support_order", "job_kind", job_kind="maintenance"))]
    data["fault"] = {"time": 2, "aircraft_id": "A2", "repair_minutes": 2, "inspection_minutes": 1}
    result = run_airport(AirportScenario(**data, end=30))
    assert [(e.entity_id, e.time) for e in events(result, "crew_started")] == [("A0", 0), ("A2", 6), ("A1", 9)]
