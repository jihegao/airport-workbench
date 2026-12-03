from __future__ import annotations

from app.domain.process_ir import ProcessSpec
from app.simulation.config import SimulationConfig
from app.simulation.engine import run_simulation
from tests.helpers import document_from_spec, reliability_document_from_process


def _stage_process(
    *,
    block_id: str = "sub_storage",
    block_name: str = "贮存子流程",
    task_id: str = "storage",
    task_name: str = "贮存",
    test_id: str = "storage_test",
    repair_id: str = "storage_repair",
    decision_id: str = "storage_dec",
    end_id: str = "storage_end",
    total_duration: float | None = 30.0,
    task_duration: float | None = 10.0,
    test_duration: float | None = 0.0,
    repair_duration: float = 1.0,
    repair_recovers: bool = False,
):
    repair_effects = (
        [{"op": "set_state", "name": "currently_failed", "value": False}]
        if repair_recovers
        else []
    )
    return {
        "schema_version": "process-ir/1.1",
        "name": "阶段总时长测试",
        "status_catalog": [],
        "start_node_id": "start",
        "end_node_ids": ["end"],
        "nodes": [
            {"id": "start", "type": "start", "name": "开始"},
            {
                "id": block_id,
                "type": "subprocess",
                "name": block_name,
                "subflow": {
                    "start_node_id": "s_start",
                    "end_node_ids": [end_id],
                    "total_duration": total_duration,
                    "nodes": [
                        {"id": "s_start", "type": "start", "name": "开始"},
                        {
                            "id": task_id,
                            "type": "task",
                            "name": task_name,
                            "duration": task_duration,
                        },
                        {
                            "id": test_id,
                            "type": "task",
                            "name": "测试",
                            "duration": test_duration,
                        },
                        {
                            "id": decision_id,
                            "type": "decision",
                            "name": "是否故障",
                        },
                        {
                            "id": repair_id,
                            "type": "task",
                            "name": "维修",
                            "duration": repair_duration,
                            "on_complete": repair_effects,
                        },
                        {"id": end_id, "type": "end", "name": "出口"},
                    ],
                    "edges": [
                        {"id": "s_start_task", "from": "s_start", "to": task_id, "kind": "normal"},
                        {"id": "task_test", "from": task_id, "to": test_id, "kind": "normal"},
                        {"id": "test_dec", "from": test_id, "to": decision_id, "kind": "normal"},
                        {
                            "id": "dec_fault",
                            "from": decision_id,
                            "to": repair_id,
                            "kind": "conditional",
                            "condition": {"op": "eq", "field": "test_detected", "value": True},
                        },
                        {
                            "id": "dec_pass",
                            "from": decision_id,
                            "to": end_id,
                            "kind": "conditional",
                            "condition": {"op": "eq", "field": "test_detected", "value": False},
                        },
                        {"id": "dec_continue", "from": decision_id, "to": task_id, "kind": "default"},
                        {"id": "repair_task", "from": repair_id, "to": task_id, "kind": "normal"},
                    ],
                },
            },
            {"id": "end", "type": "end", "name": "结束"},
        ],
        "edges": [
            {"id": "e_start_block", "from": "start", "to": block_id, "kind": "normal"},
            {
                "id": "e_block_end",
                "from": block_id,
                "to": "end",
                "kind": "normal",
                "subflow_exit": end_id,
            },
        ],
    }


def _run_stage(
    *,
    lambda_value: float = 0.0,
    ft: float = 1.0,
    entities: int = 1,
    horizon: float = 100.0,
    seed: int = 1,
    **kwargs,
):
    spec = ProcessSpec.model_validate(_stage_process(**kwargs))
    process = document_from_spec(spec)
    block_id = kwargs.get("block_id", "sub_storage")
    task_id = kwargs.get("task_id", "storage")
    test_id = kwargs.get("test_id", "storage_test")
    repair_id = kwargs.get("repair_id", "storage_repair")
    reliability = reliability_document_from_process(
        process,
        [
            {
                "node_id": block_id,
                "module_type": "stage",
                "participates": True,
                "lambda": lambda_value,
                "lambda_unit": "per_day",
                "stage_task_id": task_id,
            },
            {"node_id": task_id, "module_type": "activity", "participates": False, "lambda_unit": "per_day"},
            {
                "node_id": test_id,
                "module_type": "test",
                "participates": False,
                "detection_rate": ft,
                "lambda_unit": "per_day",
            },
            {"node_id": repair_id, "module_type": "activity", "participates": False, "lambda_unit": "per_day"},
        ],
    )
    return run_simulation(
        process,
        reliability,
        SimulationConfig(
            entity_count=entities,
            simulation_end=horizon,
            random_seed=seed,
            simulation_unit="day",
        ),
    )


def test_total_duration_loops_storage_until_deadline() -> None:
    result = _run_stage(total_duration=30, task_duration=10, test_duration=0)
    entity = result.entities[0]
    storage = entity.node_visits["storage"]
    assert storage == 3
    assert entity.final_node_id == "end"
    sampling = [event for event in entity.history if event.event_type == "stage_sampling"]
    assert [event.data["exposure_start"] for event in sampling] == [0.0, 10.0, 20.0]
    assert sampling[-1].data["exposure_end"] == 30.0
    assert [sample.cumulative_exposure for sample in result.reliability_samples][-1] == 30.0


def test_repair_completion_resets_exposure_before_next_storage_visit() -> None:
    result = _run_stage(
        lambda_value=1e9,
        ft=1.0,
        total_duration=60,
        task_duration=10,
        test_duration=0,
        repair_recovers=True,
    )
    entity = result.entities[0]
    sampling = [event for event in entity.history if event.event_type == "stage_sampling"]
    assert len(sampling) >= 3
    assert sampling[0].data["exposure_start"] == 0.0
    # After the first repair, the next storage visit must start exposure at 0.
    reset_events = [
        event for event in entity.history if event.event_type == "stage_exposure_reset"
    ]
    assert reset_events
    assert reset_events[0].data["previous_exposure"] > 0
    assert sampling[1].data["exposure_start"] == 0.0
    assert sampling[1].data["exposure_end"] > 0


def test_repair_completion_still_enters_detection_node() -> None:
    result = _run_stage(
        lambda_value=1e9,
        ft=1.0,
        total_duration=60,
        task_duration=10,
        test_duration=0,
        repair_recovers=True,
    )
    entity = result.entities[0]
    repair_completed = [
        event
        for event in entity.history
        if event.event_type == "repair_completed"
    ]
    tests = [
        event
        for event in entity.history
        if event.event_type == "test_detection"
    ]
    assert repair_completed
    assert repair_completed[0].data["currently_failed"] is False
    assert repair_completed[0].data["repaired"] is True
    assert "stage_lifecycle_repair_task_completed_retest" in {
        event.data.get("edge_id")
        for event in entity.history
        if event.event_type == "edge_taken"
    }
    assert any(event.seq > repair_completed[0].seq for event in tests)
    assert entity.currently_failed is False
    assert entity.ever_failed is True


def test_total_duration_waits_for_active_repair_before_exit() -> None:
    result = _run_stage(
        lambda_value=1e9,
        ft=1.0,
        total_duration=10,
        task_duration=10,
        test_duration=0,
        repair_duration=2,
    )
    entity = result.entities[0]
    repair_completed = [
        event for event in entity.history if event.event_type == "repair_completed"
    ]
    exits = [
        event
        for event in entity.history
        if event.event_type == "edge_taken"
        and event.data.get("edge_id")
        == "stage_lifecycle_total_duration_exit_after_repair"
    ]
    assert repair_completed
    assert exits
    assert exits[0].time >= 12.0
    assert entity.final_node_id == "end"


def test_test_node_without_duration_is_immediate() -> None:
    result = _run_stage(
        total_duration=30,
        task_duration=10,
        test_duration=None,
    )
    entity = result.entities[0]
    tests = [
        event for event in entity.history if event.event_type == "test_detection"
    ]
    storage_completed = [
        event
        for event in entity.history
        if event.event_type == "node_completed" and event.node_id == "storage"
    ]
    assert tests
    assert tests[0].time == storage_completed[0].time


def test_duty_total_duration_continues_to_deadline() -> None:
    result = _run_stage(
        block_id="sub_duty",
        block_name="值班子流程",
        task_id="duty",
        task_name="值班",
        test_id="duty_test",
        repair_id="duty_repair",
        decision_id="duty_dec",
        end_id="duty_end",
        total_duration=30,
        task_duration=10,
        test_duration=0,
    )
    entity = result.entities[0]
    assert entity.node_visits["duty"] == 3
    assert entity.final_node_id == "end"
