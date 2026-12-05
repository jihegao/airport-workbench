from pathlib import Path

import pytest
from pydantic import ValidationError

from app.simulation.airport import AirportScenario, run_airport

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "airport_operations.json"


@pytest.fixture
def scenario():
    return AirportScenario.model_validate_json(EXAMPLE.read_bytes())


@pytest.fixture
def result(scenario):
    return run_airport(scenario)


def _events(result, event_type, entity_id):
    return [
        event for event in result.events
        if event.event_type == event_type and event.entity_id == entity_id
    ]


def test_tasks_arrive_together_and_contend_for_one_crew(scenario, result):
    assert result == run_airport(scenario)
    assert [(e.entity_id, e.time) for e in result.events if e.event_type == "task_arrived"] == [
        ("PATROL", 0), ("TRANSPORT", 0),
    ]
    patrol, = _events(result, "aircraft_assigned", "PATROL")
    transport, _ = _events(result, "aircraft_assigned", "TRANSPORT")
    assert (patrol.data["aircraft_id"], patrol.data["capability"]) == ("AC-02", "patrol")
    assert (transport.data["aircraft_id"], transport.data["capability"]) == ("AC-01", "transport")
    assert patrol.data["healthy"] and transport.data["healthy"]

    patrol_plan, = [
        event for event in _events(result, "support_plan_created", "AC-02")
        if event.data["task_id"] == "PATROL"
    ]
    waiting, = _events(result, "waiting_for_crew", "AC-01")
    assert waiting.time == 0 < waiting.data["planned_start"] == 2
    old_plan, = _events(result, "support_plan_created", "AC-01")
    assert old_plan.data["active_job_id"] == patrol_plan.data["job_id"]
    assert old_plan.data["support_requirement"] == "transport_preflight"

    active = None
    intervals = []
    for event in result.events:
        if event.event_type == "crew_started":
            assert active is None
            assert event.data["crew_id"] == "GROUND-1"
            assert event.data["planned_start"] == event.time
            active = event
        elif event.event_type == "crew_released":
            assert active is not None
            assert event.data["job_id"] == active.data["job_id"]
            assert event.time == active.data["planned_end"]
            intervals.append((active.time, event.time, active.data["job_id"]))
            active = None
    assert active is None
    assert intervals == [(0, 2, "job-1"), (2, 7, "job-3"), (7, 10, "job-4")]


def test_fault_cancels_unstarted_plan_and_reassigns_after_release(result):
    fault, = _events(result, "fault_detected", "AC-01")
    cancelled, = _events(result, "support_plan_cancelled", "AC-01")
    old_binding, new_binding = _events(result, "aircraft_assigned", "TRANSPORT")
    old_unbind, _ = _events(result, "aircraft_unbound", "TRANSPORT")
    waiting, = _events(result, "waiting_for_aircraft", "TRANSPORT")
    assert (fault.time, old_unbind.time, cancelled.time, waiting.time) == (1, 1, 1, 1)
    assert fault.seq < cancelled.seq < old_unbind.seq < waiting.seq
    assert old_unbind.data["aircraft_id"] == old_binding.data["aircraft_id"] == "AC-01"
    assert waiting.data["fleet"] == {
        "AC-01": {"healthy": False, "state": "maintenance_pending"},
        "AC-02": {"healthy": True, "state": "reserved"},
    }
    assert all(
        event.data["job_id"] != cancelled.data["job_id"]
        for event in result.events if event.event_type == "crew_started"
    )

    released, = _events(result, "aircraft_unbound", "PATROL")
    assert released.time == new_binding.time == 5
    assert released.seq < new_binding.seq
    assert (new_binding.data["aircraft_id"], new_binding.data["attempt"], new_binding.data["waited"]) == (
        "AC-02", 2, 4,
    )
    replacement, = [
        event for event in _events(result, "support_plan_created", "AC-02")
        if event.data["task_id"] == "TRANSPORT"
    ]
    assert (replacement.time, replacement.data["planned_start"], replacement.data["planned_end"]) == (5, 7, 10)
    assert replacement.data["aircraft_preparation_minutes"] == 1
    assert replacement.data["job_id"] != cancelled.data["job_id"]
    dispatch, = _events(result, "task_dispatched", "TRANSPORT")
    assert (dispatch.time, dispatch.data["aircraft_id"]) == (10, "AC-02")
    assert result.tasks == {"PATROL": "completed", "TRANSPORT": "completed"}


def test_repair_and_inspection_precede_recovery(result):
    expected = [
        ("fault_detected", 1), ("repair_started", 2), ("repair_completed", 6),
        ("inspection_started", 6), ("inspection_passed", 7), ("aircraft_available", 7),
    ]
    actual = [
        (event.event_type, event.time) for event in result.events
        if event.entity_id == "AC-01" and event.event_type in {kind for kind, _ in expected}
    ]
    assert actual == expected
    assert result.aircraft == {"AC-01": "available", "AC-02": "available"}
    assert result.active_crew_job is None


def test_unknown_support_requirement_is_rejected(scenario):
    data = scenario.model_dump()
    data["tasks"][0]["support_requirement"] = "unknown"
    with pytest.raises(ValidationError, match="未配置的保障要求"):
        AirportScenario.model_validate(data)


def test_group_sortie_waits_for_both_aircraft_and_runs_support_steps_in_order(scenario):
    data = scenario.model_dump()
    transport = next(task for task in data["tasks"] if task["id"] == "TRANSPORT")
    transport["aircraft_count"] = 2
    data["tasks"] = [transport]
    data["fault"].update(time=0, repair_minutes=1, inspection_minutes=1)
    data["support_steps"] = {
        "transport_preflight": [{"name": "检查", "minutes": 1}, {"name": "确认", "minutes": 1}],
    }
    result = run_airport(AirportScenario.model_validate(data))
    dispatch, = _events(result, "task_dispatched", "TRANSPORT")
    assert dispatch.data["aircraft_ids"] == ["AC-01", "AC-02"]
    assert dispatch.time == 7
    assert result.tasks["TRANSPORT"] == "completed"
    assert result.aircraft == {"AC-01": "available", "AC-02": "available"}
    steps = [event for event in result.events if event.event_type.startswith("support_step_")]
    assert [(event.entity_id, event.data["step_number"], event.time) for event in steps] == [
        ("AC-01", 1, 2), ("AC-01", 1, 3),
        ("AC-01", 2, 3), ("AC-01", 2, 4),
        ("AC-02", 1, 4), ("AC-02", 1, 5),
        ("AC-02", 2, 5), ("AC-02", 2, 6),
    ]
