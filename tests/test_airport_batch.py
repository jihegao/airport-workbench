from collections import Counter
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import get_settings
from app.main import create_app
from app.simulation.airport import AirportModel
from app.simulation.airport_batch import AirportBatchSettings, compile_airport, run_batch


@pytest.fixture
def model_data():
    return {
        "crew_id": "GROUND",
        "aircraft": [{"id": "AC-1", "preparation_minutes": {"transport": 0}}],
        "tasks": [{
            "id": "TASK-1",
            "arrival": 0,
            "dispatch_window_end": 10,
            "priority": 1,
            "capability": "transport",
            "support_requirement": "preflight",
            "flight_minutes": 4,
        }],
        "support_minutes": {"preflight": 2},
        "support_steps": {
            "preflight": [{"name": "准备", "minutes": 2, "personnel": 1, "resources": {"tractor": 1}}],
        },
        "personnel_capacity": 2,
        "resource_capacity": {"tractor": 2},
    }


@pytest.mark.parametrize(("key", "value"), [
    ("sample_count", 0),
    ("sample_count", 1001),
    ("random_seed", -1),
    ("random_seed", 2**32),
])
def test_experiment_validation_rejects_values_outside_contract(key, value):
    settings = {"random_seed": 19, "sample_count": 2, "record_replay": False, key: value}
    with pytest.raises(ValidationError):
        AirportBatchSettings.model_validate(settings)


def test_experiment_validation_accepts_inclusive_upper_bounds():
    settings = AirportBatchSettings(random_seed=2**32 - 1, sample_count=1000, record_replay=True)
    assert settings.sample_count == 1000


def test_compile_derives_horizon_and_rejects_unknown_logic_and_resource_references(model_data):
    model = AirportModel.model_validate(model_data)
    assert compile_airport(model).end == 14

    with pytest.raises(ValidationError, match="Extra inputs"):
        AirportModel.model_validate({**model_data, "topology": {"connections": []}})

    with pytest.raises(ValidationError, match="未定义的保障资源"):
        AirportModel.model_validate({**model_data, "resource_capacity": {}})

    second = {**model_data["tasks"][0], "id": "TASK-2", "arrival": 17, "dispatch_window_end": 20}
    extended = AirportModel.model_validate({**model_data, "tasks": [*model_data["tasks"], second]})
    assert compile_airport(extended).end == 24


def test_failure_inputs_are_exclusive_but_optional(model_data):
    healthy_aircraft = model_data["aircraft"][0]
    assert compile_airport(AirportModel.model_validate(model_data)).aircraft[0].reliability is None

    reliability = {"mtbf_minutes": 1, "mttr_minutes": 1}
    conflicting = {**healthy_aircraft, "reliability": reliability, "components": {"pump": reliability}}
    with pytest.raises(ValidationError, match="只能选择整机或组件"):
        AirportModel.model_validate({**model_data, "aircraft": [conflicting]})

    component_only = {**healthy_aircraft, "components": {"pump": reliability}}
    model = AirportModel.model_validate({**model_data, "aircraft": [component_only]})
    assert compile_airport(model).aircraft[0].components["pump"].mtbf_minutes == 1


def test_recording_does_not_change_simulation_or_metric_values(model_data):
    model = AirportModel.model_validate(model_data)
    recorded = AirportBatchSettings(random_seed=19, sample_count=3, record_replay=True)
    settings = AirportBatchSettings(random_seed=19, sample_count=3, record_replay=False)
    batch, traces = run_batch(model, recorded)
    without_recording, omitted_traces = run_batch(model, settings)

    assert (batch, traces) == run_batch(model, recorded)
    assert without_recording.metrics == batch.metrics
    assert not without_recording.samples
    assert not omitted_traces
    assert [sample.index for sample in batch.samples] == [1, 2, 3]
    assert len({sample.seed for sample in batch.samples}) == 3
    assert len(traces) == 3
    assert all(trace.tasks == {"TASK-1": "completed"} for trace in traces)
    assert all(trace.end == 14 for trace in traces)
    assert batch.metrics["availability"] == pytest.approx(1)
    assert batch.metrics["sortie_fulfillment"] == pytest.approx(1)
    assert batch.metrics["sorties_per_aircraft_day"] == pytest.approx(1440 / 14)
    assert batch.metrics["personnel_satisfaction"] == pytest.approx(1)
    assert batch.metrics["resource_satisfaction"] == pytest.approx(1)
    assert batch.metrics["personnel_utilization"] == pytest.approx(2 / (2 * 14))
    assert batch.metrics["resource_utilization"] == pytest.approx(2 / (2 * 14))
    assert batch.metrics["re_sortie_preparation_minutes"] is None


def test_high_failure_rate_with_spare_delay_has_reproducible_trace(model_data):
    reliability = {
        "mtbf_minutes": 0.001,
        "mttr_minutes": 1,
        "spare_hit_rate": 0,
        "spare_delay_minutes": 2,
        "test_minutes": 0.5,
        "test_pass_rate": 1,
    }
    aircraft = {**model_data["aircraft"][0], "reliability": reliability}
    model = AirportModel.model_validate({**model_data, "aircraft": [aircraft]})
    settings = AirportBatchSettings(random_seed=19, sample_count=3, record_replay=True)

    batch, traces = run_batch(model, settings)
    assert (batch, traces) == run_batch(model, settings)
    assert 0 < batch.metrics["availability"] < 1

    for trace in traces:
        events = {event.event_type: event for event in trace.events}
        assert trace.tasks["TASK-1"] == "interrupted"
        fault = events["fault_detected"]
        repair = events["repair_started"]
        test = events["inspection_started"]
        accepted = events["inspection_passed"]
        assert fault.entity_id == "AC-1"
        assert repair.time >= fault.time + 2
        assert repair.time < test.time
        assert accepted.time - test.time == pytest.approx(0.5)


def test_zero_equipment_capacity_has_explicit_unsatisfied_demand(model_data):
    model = AirportModel.model_validate({**model_data, "resource_capacity": {"tractor": 0}})
    settings = AirportBatchSettings(random_seed=19, sample_count=1, record_replay=True)
    batch, traces = run_batch(model, settings)

    assert traces[0].tasks["TASK-1"] == "expired"
    assert batch.metrics["sortie_fulfillment"] == pytest.approx(0)
    assert batch.metrics["resource_satisfaction"] == pytest.approx(0)
    assert batch.metrics["resource_utilization"] is None
    assert batch.metrics["re_sortie_preparation_minutes"] is None


def test_re_sortie_preparation_excludes_first_dispatch(model_data):
    task = model_data["tasks"][0]
    second = {
        **task,
        "id": "TASK-2",
        "arrival": 10,
        "dispatch_window_end": 16,
        "support_requirement": "second-check",
    }
    model = AirportModel.model_validate({
        **model_data,
        "tasks": [task, second],
        "support_minutes": {"preflight": 5, "second-check": 2},
        "support_steps": {
            "preflight": [{"name": "首次检查", "minutes": 5}],
            "second-check": [{"name": "再次检查", "minutes": 2}],
        },
    })
    settings = AirportBatchSettings(random_seed=19, sample_count=1, record_replay=True)
    batch, traces = run_batch(model, settings)

    assert traces[0].tasks == {"TASK-1": "completed", "TASK-2": "completed"}
    assert batch.metrics["re_sortie_preparation_minutes"] == pytest.approx(2)


def test_completed_mission_replay_blocks_never_exit_before_entry(model_data):
    model = AirportModel.model_validate(model_data)
    _, traces = run_batch(model, AirportBatchSettings(record_replay=True))
    cumulative_entries = Counter()
    cumulative_exits = Counter()
    for event in traces[0].events:
        cumulative_entries.update(event.data.get("block_entries", []))
        cumulative_exits.update(event.data.get("block_exits", []))
        assert not (cumulative_exits - cumulative_entries), event.event_type

    assert cumulative_entries == cumulative_exits
    assert cumulative_entries["flight"] == 1


def test_batch_history_and_replays_restore_with_their_original_model(tmp_path, model_data):
    settings = replace(
        get_settings(), data_dir=tmp_path,
        agent_session_dir=tmp_path / "agent_sessions",
    )
    client = TestClient(create_app(settings=settings))
    workspace_url = "/api/airport/workspaces"
    model_url = "/api/airport/model"
    batches_url = "/api/airport/batches"

    def create_workspace():
        response = client.post(workspace_url)
        assert response.status_code == 201, response.text
        return {
            role: {"Authorization": f"Bearer {token}"}
            for role, token in response.json()["tokens"].items()
        }

    roles = create_workspace()
    developer = roles["model_development"]
    analyst = roles["experiment_analysis"]
    experiment = {"random_seed": 19, "sample_count": 2, "record_replay": True}
    assert client.put(model_url, json=model_data, headers=developer).status_code == 200
    assert client.put(model_url, json=model_data, headers=analyst).status_code == 403
    assert client.post(batches_url, json=experiment).status_code == 401
    assert client.post(batches_url, json=experiment, headers=developer).status_code == 403
    assert client.get(batches_url, headers=developer).status_code == 403
    invalid_experiment = {**experiment, "sample_count": 1001}
    assert client.post(batches_url, json=invalid_experiment, headers=analyst).status_code == 422

    recorded = client.post(batches_url, json=experiment, headers=analyst)
    assert recorded.status_code == 201, recorded.text
    recorded = recorded.json()
    assert recorded["scenario"]["end"] == 14
    assert [sample["index"] for sample in recorded["samples"]] == [1, 2]
    sample_url = f"{batches_url}/{recorded['id']}/samples/2"
    assert client.get(sample_url, headers=developer).status_code == 403
    assert client.get(sample_url, headers=create_workspace()["experiment_analysis"]).status_code == 404
    assert client.get(f"{batches_url}/{recorded['id']}/samples/1001", headers=analyst).status_code == 422
    sample = client.get(sample_url, headers=analyst)
    assert sample.status_code == 200, sample.text
    sample = sample.json()
    assert sample["end"] == 14
    assert sample["tasks"] == {"TASK-1": "completed"}

    unrecorded = client.post(batches_url, json={**experiment, "record_replay": False}, headers=analyst)
    assert unrecorded.status_code == 201, unrecorded.text
    unrecorded = unrecorded.json()
    assert unrecorded["samples"] == []
    assert unrecorded["metrics"] == recorded["metrics"]
    assert client.get(f"{batches_url}/{unrecorded['id']}/samples/1", headers=analyst).status_code == 404

    model_data["tasks"][0]["flight_minutes"] = 6
    assert client.put(model_url, json=model_data, headers=developer).status_code == 200
    reopened = TestClient(create_app(settings=settings))
    current = reopened.get(f"{workspace_url}/current", headers=analyst)
    assert current.status_code == 200, current.text
    assert current.json()["scenario"]["tasks"][0]["flight_minutes"] == 6
    history = reopened.get(batches_url, headers=analyst)
    assert history.status_code == 200, history.text
    assert {batch["id"]: batch for batch in history.json()} == {
        recorded["id"]: recorded, unrecorded["id"]: unrecorded,
    }
    restored = reopened.get(sample_url, headers=analyst)
    assert restored.status_code == 200, restored.text
    assert restored.json() == sample


def _postflight_trace(model_data):
    _, traces = run_batch(
        AirportModel.model_validate(model_data), AirportBatchSettings(random_seed=17, record_replay=True),
    )
    return traces[0].events


def test_postflight_jobs_follow_same_day_schedule_and_preventive_threshold(model_data):
    model_data["aircraft"][0]["postflight"] = {
        "inspection_minutes": 1, "preventive_interval_minutes": 6, "preventive_minutes": 2,
        "turnaround_minutes": 1, "servicing_minutes": 2,
    }
    first = model_data["tasks"][0]
    model_data["tasks"].extend([
        {**first, "id": "TASK-2", "arrival": 12, "dispatch_window_end": 25},
        {**first, "id": "TASK-3", "arrival": 1440, "dispatch_window_end": 1460},
    ])
    events = _postflight_trace(model_data)
    assert [(event.data["task_id"], event.data["job_kind"]) for event in events
            if event.event_type == "postflight_service_decision"] == [
        ("TASK-1", "turnaround"), ("TASK-2", "servicing"), ("TASK-3", "servicing"),
    ]
    assert [(event.data["flight_minutes"], event.data["due"]) for event in events
            if event.event_type == "postflight_preventive_decision"] == [(4, False), (8, True), (4, False)]
    second = next(event for event in events if event.event_type == "postflight_check_started"
                  and event.data["task_id"] == "TASK-2")
    timeline = [
        (event.event_type, event.data.get("job_kind"), event.time - second.time)
        for event in events if second.time <= event.time < 1440
        and event.event_type in {"postflight_check_completed", "crew_started", "aircraft_available"}
    ]
    assert timeline == [
        ("postflight_check_completed", None, 1), ("crew_started", "preventive", 1),
        ("crew_started", "servicing", 3), ("aircraft_available", None, 5),
    ]


@pytest.mark.parametrize("allow_deferred", [False, True])
def test_landing_fault_repair_or_single_same_day_deferred_sortie(model_data, allow_deferred):
    aircraft = model_data["aircraft"][0]
    aircraft["postflight"] = {"inspection_minutes": 2}
    aircraft["reliability"] = {
        "mtbf_minutes": .01, "mttr_minutes": .1,
        "fault_detection": "postflight", "allow_deferred_flight": allow_deferred,
    }
    first = model_data["tasks"][0]
    model_data["tasks"].append({**first, "id": "TASK-2", "arrival": 12, "dispatch_window_end": 32})
    events = _postflight_trace(model_data)
    disposals = [event for event in events if event.event_type == "postflight_fault_decision"]
    assert [event.data["decision"] for event in disposals] == ["defer" if allow_deferred else "repair", "repair"]
    assert disposals[0].time == 8
    assert not any(event.event_type in {"task_interrupted", "fault_detected"} for event in events)
    assert sum(event.event_type == "deferred_flight_started" for event in events) == int(allow_deferred)
    corrective = [event for event in events if event.event_type == "repair_started"]
    assert len(corrective) == (1 if allow_deferred else 2)
    assert all(event.data["block_entries"] == ["postflight-repair"] for event in corrective)
    assert all(event.data["postflight"] for event in corrective)


def test_deferred_fault_waits_for_landing_check_when_deadline_expires_in_flight(model_data):
    aircraft = model_data["aircraft"][0]
    aircraft["postflight"] = {"inspection_minutes": 2}
    aircraft["reliability"] = {
        "mtbf_minutes": .01, "mttr_minutes": .1, "fault_detection": "postflight", "allow_deferred_flight": True,
    }
    first = model_data["tasks"][0]
    model_data["tasks"].extend([
        {**first, "id": "TASK-2", "arrival": 1434, "dispatch_window_end": 1443, "flight_minutes": 5},
        {**first, "id": "TASK-3", "arrival": 1450, "dispatch_window_end": 1480},
    ])
    events = _postflight_trace(model_data)
    deferral = next(event for event in events if event.event_type == "postflight_fault_deferred")
    assert deferral.data["deadline"] == 1440
    repair = next(event for event in events if event.event_type == "repair_started")
    assert repair.time == 1443
    assert repair.data["flight_task_id"] == "TASK-2"


def test_preventive_maintenance_waits_for_configured_resources(model_data):
    model_data["aircraft"][0]["postflight"] = {"preventive_interval_minutes": 2, "preventive_minutes": 1}
    model_data["resource_capacity"]["test-rig"] = 0
    model_data["repair_resources"] = {"test-rig": 1}
    events = _postflight_trace(model_data)
    unavailable = next(event for event in events if event.event_type == "postflight_resources_unavailable")
    assert unavailable.data["job_kind"] == "preventive"
    assert not any(event.event_type == "aircraft_available" for event in events)


def test_immediate_fault_is_not_hidden_by_earlier_latent_component_fault(model_data):
    model_data["aircraft"][0]["components"] = {
        "pending": {"mtbf_minutes": .001, "mttr_minutes": .1, "fault_detection": "postflight"},
        "immediate": {"mtbf_minutes": .01, "mttr_minutes": .1},
    }
    events = _postflight_trace(model_data)
    assert next(event for event in events if event.event_type == "fault_detected").data["component"] == "immediate"
    assert any(event.event_type == "task_interrupted" for event in events)


def test_configured_postflight_jobs_record_step_demands_and_actual_usage(model_data):
    model_data["aircraft"][0]["postflight"] = {
        "inspection_minutes": 99, "preventive_interval_minutes": 7, "preventive_minutes": 99,
        "turnaround_minutes": 99, "servicing_minutes": 99,
    }
    first = model_data["tasks"][0]
    model_data["tasks"].append({**first, "id": "TASK-2", "arrival": 12, "dispatch_window_end": 32})
    model_data["postflight_jobs"] = {
        "check": [
            {"name": "检查告警", "minutes": 1, "personnel": 2, "resources": {"tractor": 2}},
            {"name": "记录结果", "minutes": 2, "personnel": 1},
        ],
        "preventive": [{"name": "预防维护", "minutes": 2, "personnel": 2, "resources": {"tractor": 2}}],
        "turnaround": [{"name": "补充准备", "minutes": 1, "personnel": 2, "resources": {"tractor": 1}}],
        "servicing": [{"name": "设备收尾", "minutes": 1, "personnel": 0, "resources": {"tractor": 1}}],
    }
    model = AirportModel.model_validate(model_data)
    batch, (trace,) = run_batch(model, AirportBatchSettings(record_replay=True))
    assert trace.tasks == {"TASK-1": "completed", "TASK-2": "completed"}
    steps = [event for event in trace.events if event.event_type == "support_step_started" and "flight_task_id" in event.data]
    assert [(event.data["job_kind"], event.data["step_name"], event.time) for event in steps] == [
        ("check", "检查告警", 6), ("check", "记录结果", 7), ("turnaround", "补充准备", 9),
        ("check", "检查告警", 18), ("check", "记录结果", 19), ("preventive", "预防维护", 21),
        ("servicing", "设备收尾", 23),
    ]
    assert [(event.data["personnel"], event.data["resources"]) for event in steps[:2]] == [
        (2, {"tractor": 2}), (1, {}),
    ]
    ends = [event for event in trace.events if event.event_type == "support_step_completed" and "flight_task_id" in event.data]
    assert [event.time for event in ends] == [event.time + event.data["step_minutes"] for event in steps]
    assert batch.metrics["personnel_utilization"] == pytest.approx(18 / (2 * 36))
    assert batch.metrics["resource_utilization"] == pytest.approx(14 / (2 * 36))


def test_postflight_inspection_queues_for_crew_and_rejects_unknown_equipment(model_data):
    model_data["aircraft"].append({"id": "AC-2", "preparation_minutes": {"transport": 0}})
    first = model_data["tasks"][0]
    first["flight_minutes"] = 1
    model_data["tasks"].append({**first, "id": "TASK-2", "support_requirement": "long", "flight_minutes": 2})
    model_data["support_minutes"]["long"] = 4
    check = {"name": "检查", "minutes": 2, "personnel": 1, "resources": {"unknown": 1}}
    model_data["postflight_jobs"] = {"check": [check]}
    with pytest.raises(ValidationError, match="未定义的保障资源"):
        AirportModel.model_validate(model_data)

    check["resources"] = {"tractor": 1}
    events = _postflight_trace(model_data)
    landing = next(event for event in events if event.event_type == "postflight_check_requested")
    start = next(event for event in events if event.event_type == "postflight_check_started")
    decision = next(event for event in events if event.event_type == "postflight_fault_decision")
    assert (landing.time, start.time, decision.time) == (3, 6, 8)
    assert landing.entity_id == start.entity_id == decision.entity_id == "AC-1"

    model_data["resource_capacity"]["tractor"] = 1
    check["resources"]["tractor"] = 2
    blocked = _postflight_trace(model_data)
    assert any(event.event_type == "postflight_resources_unavailable" and event.data["job_kind"] == "check"
               for event in blocked)
    assert not any(event.event_type == "postflight_check_started" for event in blocked)
