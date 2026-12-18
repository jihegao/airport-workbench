"""Executable swimlanes, including suspension, fan-in and restored aircraft."""

import pytest
from pydantic import ValidationError

from app.api.airport_routes import get_airport_scenario
from app.simulation.airport import AirportModel, AirportScenario, run_airport
from app.simulation.airport_batch import AirportBatchSettings, run_batch


@pytest.fixture
def model():
    scenario = get_airport_scenario()
    return scenario.model_dump(exclude={"end", "fault"})


def trace(model):
    _, (result,) = run_batch(AirportModel.model_validate(model), AirportBatchSettings(record_replay=True))
    return result


def select(result, kind):
    return [e for e in result.events if e.event_type == kind]


def node(model, key):
    return next(n for n in model["workflow"]["nodes"] if n["id"] == key)


def branch(model, op, after, target, minutes, field="task_id", value="PATROL"):
    flow = model["workflow"]
    flow["nodes"].append(dict(id="extra", op=op, name="专项复核", phase="P2", lane="aircraft",
                              participants={"R16": "反馈复核结果"}, minutes=minutes))
    flow["edges"].append(dict(id="conditional", source=after, target="extra",
                              when=[dict(field=field, op="eq", value=value)]))
    if op == "step":
        flow["edges"].append(dict(id="rejoin", source="extra", target=target))


def test_conditional_handoff_does_not_occupy_crew(model):
    branch(model, "step", "05", "06", 3)
    result = trace(model)
    assert [(e.entity_id, e.time) for e in select(result, "task_dispatched")] == [("TRANSPORT", 4), ("PATROL", 5)]
    check, = [e for e in result.events if e.node_id == "extra"]
    assert (check.time, check.data["task_id"], check.data["aircraft_id"], check.data["participants"]) == (
        2, "PATROL", "AC-02", ["R16"],
    )
    assert select(result, "workflow_review")[0].data["inputs"]["e10-13"] == 2


@pytest.mark.parametrize("op,minutes", [("hold", 0), ("step", 4), ("step", 8)])
def test_window_expiry_cancels_pending_dispatch(model, op, minutes):
    branch(model, op, "06", "07", minutes)
    result = trace(model)
    assert result.tasks == {"PATROL": "expired", "TRANSPORT": "completed"}
    assert [e.entity_id for e in select(result, "task_dispatched")] == ["TRANSPORT"]
    assert any(e.data.get("edge_id") == "e06-10" for e in result.events)
    assert not any(e.data.get("edge_id") == "e06-07" and e.entity_id == "PATROL" for e in result.events)


def test_group_waits_for_last_individual_report_and_can_select_by_preparation(model):
    model["tasks"] = [model["tasks"][1]]
    model["tasks"][0]["aircraft_count"] = 2
    node(model, "02").update(select_by="shortest_preparation")
    node(model, "04").update(minutes=1)
    branch(model, "step", "05", "06", 5, "aircraft_id", "AC-01")
    result = trace(model)
    assert [e.data["aircraft_id"] for e in select(result, "aircraft_assigned")] == ["AC-01", "AC-02"]
    assert [e.time for e in select(result, "support_completed")] == [3, 7]
    assert [e.time for e in select(result, "task_dispatched")] == [8]


def test_flow_postflight_and_flight_fault_paths(model):
    node(model, "12").update(service_mode="turnaround")
    branch(model, "step", "12", "14", 1)
    result = trace(model)
    assert {e.data["job_kind"] for e in select(result, "postflight_service_decision")} == {"turnaround"}
    assert any(e.data.get("edge_id") == "rejoin" for e in result.events)
    model["aircraft"][1]["components"]["发动机"]["mtbf_minutes"] = 0.0001
    node(model, "09").update(minutes=1)
    result = trace(model)
    assert result.tasks["PATROL"] == "interrupted"
    assert any(e.data.get("edge_id") == "e08-09" for e in result.events)
    assert not any(e.data.get("edge_id") == "e08-11" and e.entity_id == "AC-02" for e in result.events)
    assert select(result, "task_interrupted")[0].time == 5


def test_assignment_wait_survives_replacement_without_ghost_callback():
    scenario = get_airport_scenario().model_dump()
    scenario["workflow"]["nodes"][2]["minutes"] = 2
    scenario["fault"].update(repair_minutes=1, inspection_minutes=1)
    result = run_airport(AirportScenario.model_validate(scenario))
    assert not any(e.data.get("edge_id") == "e03-04" and e.entity_id == "AC-01" and e.time == 2
                   for e in result.events)


@pytest.mark.parametrize("change", [
    lambda w: w["edges"][0].update(target="unknown"),
    lambda w: w["nodes"][0].update(participants={"missing": "test"}),
    lambda w: w["nodes"][1].update(lane="missing"),
    lambda w: w["edges"][2].update(target="03"),
    lambda w: w["edges"][0].update(target="07"),
    lambda w: w["edges"].append({**w["edges"][0], "id": "second-default"}),
    lambda w: w["edges"].pop(0),
    lambda w: w["edges"][0].update(when=[dict(field="priority", op="gt", value="N/A")]),
    lambda w: w["nodes"][0].update(op="eval"),
    lambda w: w["nodes"][4].update(minutes=-1),
    lambda w: w["nodes"].append(dict(id="alone", phase="P4", lane="task", name="unused", op="step")),
])
def test_invalid_workflow_is_rejected_before_simulation(model, change):
    change(model["workflow"])
    with pytest.raises(ValidationError):
        AirportModel.model_validate(model)


def test_rework_edge_rebooks_crew_and_rechecks_window(model):
    model["workflow"]["edges"].append({
        "id": "repeat", "source": "05", "target": "04", "label": "再保障一次",
        "when": [{"field": "support_round", "op": "lt", "value": 2}],
    })
    result = trace(model)
    assert result.tasks == {"PATROL": "expired", "TRANSPORT": "completed"}
    assert [e.time for e in select(result, "support_completed")] == [2, 4, 6]
    assert [e.entity_id for e in select(result, "support_window_missed")] == ["AC-02"]
    assert [e.data["matched"] for e in result.events if e.data.get("edge_id") == "repeat"] == [
        {"support_round": 1}, {"support_round": 1},
    ]
