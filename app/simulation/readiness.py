"""Pre-run parameter checks for formal simulations.

The low-level runtime still supports legacy task-level reliability. The formal
experiment endpoint uses these checks to reject equipment-support simulations
that silently omit stage lambdas, test detection rates or activity durations.
"""

from __future__ import annotations

from app.domain.process_ir import ProcessDocument, ProcessNode
from app.domain.reliability_ir import (
    ReliabilityDocument,
    lambda_unit_for_simulation_unit,
)
from app.simulation.models import SimulationIssue

EQUIPMENT_STAGE_TERMS = ("贮存", "值班")


def _iter_nodes(nodes: list[ProcessNode]):
    for node in nodes:
        yield node
        if node.subflow is not None:
            yield from _iter_nodes(node.subflow.nodes)


def _module_type(config) -> str:
    return getattr(config, "module_type", "activity")


def _is_test_name(name: str) -> bool:
    text = (name or "").strip()
    if "场" in text:
        return False
    return "检测" in text or text.endswith("测试")


def _is_repair_node(node: ProcessNode) -> bool:
    return "repair" in node.id.lower() or "维修" in node.name


def _is_transport_node(node: ProcessNode | None) -> bool:
    if node is None:
        return False
    return "运输" in node.name or "transport" in node.id.lower()


def _iter_scope_nodes(node: ProcessNode) -> list[ProcessNode]:
    if node.subflow is None:
        return []
    result: list[ProcessNode] = []
    for child in node.subflow.nodes:
        result.append(child)
        if child.subflow is not None:
            result.extend(_iter_scope_nodes(child))
    return result


def _has_path(
    start_id: str,
    target_id: str,
    edges: list,
) -> bool:
    if start_id == target_id:
        return True
    outgoing: dict[str, list[str]] = {}
    for edge in edges:
        outgoing.setdefault(edge.source, []).append(edge.target)
    seen: set[str] = set()
    stack = [start_id]
    while stack:
        current = stack.pop()
        if current == target_id:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(outgoing.get(current, []))
    return False


def _condition_field(edge) -> str | None:
    if edge.condition is None:
        return None
    return edge.condition.field


def _iter_edges(nodes: list[ProcessNode], edges: list):
    yield from edges
    for node in nodes:
        if node.subflow is not None:
            yield from _iter_edges(node.subflow.nodes, node.subflow.edges)


def check_simulation_readiness(
    process: ProcessDocument,
    reliability: ReliabilityDocument,
    simulation_unit: str,
) -> list[SimulationIssue]:
    nodes = list(_iter_nodes(process.nodes))
    text = " ".join(
        [process.name, process.description, *(node.name for node in nodes)]
    )
    if not any(term in text for term in EQUIPMENT_STAGE_TERMS):
        return []

    issues: list[SimulationIssue] = []
    configs = {config.node_id: config for config in reliability.nodes}
    expected_unit = lambda_unit_for_simulation_unit(simulation_unit)

    for node in nodes:
        if node.type == "subprocess" and any(
            term in node.name for term in EQUIPMENT_STAGE_TERMS
        ):
            config = configs.get(node.id)
            if config is None or _module_type(config) != "stage":
                issues.append(
                    SimulationIssue(
                        code="missing_stage_reliability",
                        message=(
                            f"阶段流程块「{node.name}」缺少阶段故障率 λ 配置"
                        ),
                        node_id=node.id,
                        field="reliability.nodes",
                    )
                )
                continue
            if config.lambda_per_day is None:
                issues.append(
                    SimulationIssue(
                        code="missing_stage_lambda",
                        message=f"阶段流程块「{node.name}」缺少故障率 λ",
                        node_id=node.id,
                        field="lambda",
                    )
                )
            if config.lambda_unit != expected_unit:
                issues.append(
                    SimulationIssue(
                        code="reliability_lambda_unit_mismatch",
                        message=(
                            f"阶段流程块「{node.name}」的 λ 单位 "
                            f"{config.lambda_unit} 与仿真单位 "
                            f"{simulation_unit} 不一致"
                        ),
                        node_id=node.id,
                        field="lambda_unit",
                    )
                )

    for node in nodes:
        if node.type != "task":
            continue
        is_test = _is_test_name(node.name)
        config = configs.get(node.id)
        if is_test:
            if config is None or _module_type(config) != "test":
                issues.append(
                    SimulationIssue(
                        code="missing_test_detection_module",
                        message=(
                            f"测试节点「{node.name}」尚未配置为测试模块"
                        ),
                        node_id=node.id,
                        field="module_type",
                    )
                )
                continue
            if config.detection_rate is None:
                issues.append(
                    SimulationIssue(
                        code="missing_detection_rate",
                        message=f"测试模块「{node.name}」缺少故障检测率 Ft",
                        node_id=node.id,
                        field="detection_rate",
                    )
                )
        else:
            if (
                config is not None
                and _module_type(config) == "activity"
                and getattr(config, "participates", False)
            ):
                issues.append(
                    SimulationIssue(
                        code="activity_lambda_not_allowed",
                        message=(
                            f"普通活动「{node.name}」不应配置故障率 λ；"
                            "故障率只能配置在贮存/值班阶段 subprocess 上"
                        ),
                        node_id=node.id,
                        field="participates",
                    )
                )
            if node.duration is None:
                issues.append(
                    SimulationIssue(
                        code="missing_duration",
                        message=f"普通活动「{node.name}」缺少持续时间",
                        node_id=node.id,
                        field="duration",
                    )
                )

    all_edges = list(_iter_edges(process.nodes, process.edges))
    outgoing: dict[str, list] = {}
    for edge in all_edges:
        outgoing.setdefault(edge.source, []).append(edge)

    for block in nodes:
        if block.type != "subprocess":
            continue
        is_storage = "贮存" in block.name
        is_duty = "值班" in block.name or "duty" in block.id.lower()
        if not is_storage and not is_duty:
            continue
        scope_nodes = _iter_scope_nodes(block)
        tests = [
            node
            for node in scope_nodes
            if node.id in configs
            and _module_type(configs[node.id]) == "test"
        ]
        repairs = [node for node in scope_nodes if _is_repair_node(node)]
        if len(tests) != 1 or len(repairs) != 1:
            issues.append(
                SimulationIssue(
                    code="stage_lifecycle_missing_test_or_repair",
                    message=(
                        f"阶段「{block.name}」需要且只能有一个测试模块和一个"
                        "维修节点，以便执行“测试—维修—重新测试”生命周期"
                    ),
                    node_id=block.id,
                    field="subflow.nodes",
                )
            )
            continue
        test = tests[0]
        repair = repairs[0]
        decision_targets = [
            edge.target
            for edge in outgoing.get(test.id, [])
            if edge.target in {node.id for node in scope_nodes}
            and next(
                (node for node in scope_nodes if node.id == edge.target),
                None,
            )
            is not None
            and next(
                node for node in scope_nodes if node.id == edge.target
            ).type
            == "decision"
        ]
        if not decision_targets:
            issues.append(
                SimulationIssue(
                    code="stage_test_without_decision",
                    message=(
                        f"阶段「{block.name}」的测试节点「{test.name}」没有"
                        "连接故障判断节点"
                    ),
                    node_id=test.id,
                    field="edges",
                )
            )
            continue
        decision_id = decision_targets[0]
        decision_edges = outgoing.get(decision_id, [])
        condition_fields = {
            _condition_field(edge)
            for edge in decision_edges
            if _condition_field(edge) is not None
        }
        fail_edges = [
            edge
            for edge in decision_edges
            if edge.target == repair.id
            and (edge.kind == "failure" or edge.condition is not None)
        ]
        if not fail_edges:
            issues.append(
                SimulationIssue(
                    code="stage_fault_condition_missing",
                    message=(
                        f"阶段「{block.name}」的故障判断缺少进入维修节点"
                        f"「{repair.name}」的故障出口"
                    ),
                    node_id=decision_id,
                    field="condition",
                )
            )
        subflow_edges = list(
            _iter_edges(block.subflow.nodes, block.subflow.edges)
        )
        if not _has_path(repair.id, test.id, subflow_edges):
            issues.append(
                SimulationIssue(
                    code="stage_repair_does_not_return_to_test",
                    message=(
                        f"阶段「{block.name}」的维修节点「{repair.name}」"
                        "没有回到测试节点的路径；维修后必须重新检测"
                    ),
                    node_id=repair.id,
                    field="edges",
                )
            )
        if is_storage:
            parent_edges = [
                edge
                for edge in outgoing.get(block.id, [])
                if edge.kind == "normal"
            ]
            transport_targets = [
                edge.target
                for edge in parent_edges
                if _is_transport_node(next((n for n in nodes if n.id == edge.target), None))
            ]
            if not transport_targets:
                issues.append(
                    SimulationIssue(
                        code="storage_exit_not_connected_to_transport",
                        message=(
                            f"贮存阶段「{block.name}」的正常出口没有连接到"
                            "运输阶段"
                        ),
                        node_id=block.id,
                        field="edges",
                    )
                )
        if is_duty:
            # An open-ended duty subflow is allowed to have no normal exit.
            pass

    for block in nodes:
        if block.type != "subprocess" or block.subflow is None:
            continue
        if block.subflow.total_duration is None:
            continue
        config = configs.get(block.id)
        if config is None or _module_type(config) != "stage":
            issues.append(
                SimulationIssue(
                    code="total_duration_requires_stage",
                    message=(
                        f"子流程「{block.name}」配置了总时长，但它不是 "
                        "Reliability IR 的 stage 模块"
                    ),
                    node_id=block.id,
                    field="subflow.total_duration",
                )
            )
        if not block.subflow.end_node_ids:
            issues.append(
                SimulationIssue(
                    code="total_duration_missing_exit",
                    message=(
                        f"子流程「{block.name}」配置了总时长，但没有可用于"
                        "总时长到期的子流程出口"
                    ),
                    node_id=block.id,
                    field="subflow.end_node_ids",
                )
            )

    return issues


__all__ = ["check_simulation_readiness"]
