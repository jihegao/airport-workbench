"""Stage edits preserve typed handoffs and keep the draft isolated."""

import pytest
from pydantic import TypeAdapter, ValidationError

from app.api.airport_routes import get_airport_scenario
from app.simulation.airport import AirportModel, run_airport
from app.simulation.airport_batch import AirportBatchSettings, run_batch
from app.simulation.workflow import WorkflowEdge
from app.simulation.workflow_edit import StageEdit, StageEditError, edit_stages

edits = TypeAdapter(list[StageEdit])


def change(flow, *actions):
    return edit_stages(flow, edits.validate_python(list(actions)))


def rows(flow, phase):
    return [n.id for n in sorted(flow.nodes, key=lambda n: n.row) if n.phase == phase]


def node(flow, key):
    return next(n for n in flow.nodes if n.id == key)


def replay(flow):
    scenario = get_airport_scenario()
    scenario.workflow = flow
    model = AirportModel.model_validate(scenario.model_dump(exclude={"end", "fault"}))
    _, (result,) = run_batch(model, AirportBatchSettings(record_replay=True))
    return result


def test_phase_crud_transfers_ordered_steps_duties_and_role_notes():
    flow = get_airport_scenario().workflow
    flow.roles[2].activities = {"P1": ["核对"], "P2": ["登记"]}
    draft = change(flow, dict(action="add_phase", id="new", name="新阶段", position=2),
                   dict(action="rename_phase", id="new", name="复核"),
                   dict(action="move_phase", id="new", position=4),
                   dict(action="move_step", id="04", phase="new", position=1),
                   dict(action="move_step", id="02", phase="P1", position=3))
    assert [p.id for p in draft.phases] == ["P1", "P2", "P3", "new", "P4"]
    assert draft.phases[3].name == "复核"
    assert rows(draft, "new") == ["04"]
    assert rows(draft, "P1") == ["01", "03", "02"]
    assert rows(draft, "P2") == ["05", "06"]
    assert rows(flow, "P1") == ["01", "02", "03"]
    assert flow.edges == draft.edges
    assert replay(flow) == replay(draft)
    moved = change(draft, dict(action="delete_phase", id="P1", move_to="P2"))
    assert rows(moved, "P2") == ["05", "06", "01", "03", "02"]
    assert moved.roles[2].activities == {"P2": ["登记", "核对"]}
    assert node(moved, "01").participants == node(flow, "01").participants
    assert replay(moved) == replay(flow)
    assert change(flow, dict(action="add_phase", name="空", id="X"), dict(action="delete_phase", id="X")) == flow


def test_add_step_keeps_exit_conditions_and_delete_joins_the_chain():
    flow = get_airport_scenario().workflow
    draft = change(flow, dict(action="add_step", id="15", name="复核", phase="P2", edge_id="e05-06",
                              position=3, minutes=2),
                   dict(action="rename_step", id="15", name="状态复核"),
                   dict(action="move_step", id="15", phase="P1", position=1))
    assert rows(draft, "P1") == ["15", "01", "02", "03"]
    assert node(draft, "15").name == "状态复核"
    assert next(e for e in draft.edges if e.id == "e05-06").target == "15"
    assert any(event.node_id == "15" and event.data["minutes"] == 2 for event in replay(draft).events)
    removed = change(draft, dict(action="delete_step", id="15"))
    assert removed.edges == flow.edges
    assert replay(removed) == replay(flow)


@pytest.mark.parametrize("key", [f"{i:02}" for i in range(1, 15)])
def test_each_training_step_can_be_removed_with_valid_execution_and_replay(key):
    scenario = get_airport_scenario()
    flow = scenario.workflow
    target = "02" if key == "01" else "01"
    simple = node(flow, key).op == "step"
    baseline = run_airport(scenario)
    scenario.workflow = change(flow, dict(action="delete_step", id=key, move_to=None if simple else target))
    assert len(scenario.workflow.nodes) == 13
    assert not any(n.id == key for n in scenario.workflow.nodes)
    assert node(scenario.workflow, target).participants == node(flow, target).participants
    result = run_airport(scenario)
    assert (result.tasks, result.aircraft) == (baseline.tasks, baseline.aircraft)
    assert all(e.node_id != key for e in result.events)
    assert replay(scenario.workflow).tasks == replay(flow).tasks
    if simple:
        assert len(scenario.workflow.edges) == len(flow.edges) - 1
    else:
        assert scenario.workflow.edges == flow.edges
        assert node(scenario.workflow, target).operations[0].id == key
        assert [e.seq for e in result.events if e.data.get("operation_id") == key and e.node_id == target] == [
            e.seq for e in baseline.events if e.node_id == key
        ]
        restored = change(scenario.workflow, dict(action="restore_step", id=key, phase=node(flow, key).phase))
        assert not node(restored, target).operations
        assert node(restored, key).participants == {}
        assert node(restored, key).op == node(flow, key).op
        assert restored.edges == flow.edges


def test_complex_step_retains_its_branch_and_can_be_carried_twice():
    flow = get_airport_scenario().workflow
    flow.edges.append(WorkflowEdge(id="again", source="05", target="04", label="返工",
                                   when=[dict(field="support_round", op="lt", value=2)]))
    moved = change(flow, dict(action="delete_step", id="05", move_to="04"),
                   dict(action="delete_step", id="04", move_to="06"))
    assert [op.id for op in node(moved, "06").operations] == ["04", "05"]
    assert moved.edges == flow.edges
    assert replay(flow).tasks == replay(moved).tasks
    assert any(e.data.get("edge_id") == "again" for e in replay(moved).events)


@pytest.mark.parametrize("bad", [
    dict(action="move_phase", id="P2", position=5),
    dict(action="delete_phase", id="P3"),
    dict(action="delete_phase", id="P2", move_to="P2"),
    dict(action="delete_step", id="01"),
    dict(action="delete_step", id="06", move_to="06"),
    dict(action="move_step", id="04", phase="no", position=1),
    dict(action="add_phase", id="P3", name="重复"),
    dict(action="add_step", id="04", name="重复", phase="P1", edge_id="e01-02"),
    dict(action="add_step", id="S", name="信息线", phase="P4", edge_id="e12-13"),
    dict(action="add_step", id="S", name="延时", phase="P3", edge_id="e07-08", minutes=2),
    dict(action="rename_step", id="05", name=" "),
    dict(action="restore_step", id="05", phase="P1"),
])
def test_invalid_stage_operations_do_not_change_the_source(bad):
    flow = get_airport_scenario().workflow
    with pytest.raises((StageEditError, ValidationError)):
        change(flow, dict(action="rename_phase", id="P2", name="未保存"), bad)
    assert flow == get_airport_scenario().workflow
