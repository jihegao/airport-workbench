import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  server: { middlewareMode: true, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { ManagementLanes, managementIssue, managementStep, newManagementRole } =
  await vite.ssrLoadModule("/src/components/AirportManagement.jsx");
const { objectParameters, updateObject, removeWorkflowRole } = await vite.ssrLoadModule("/src/components/AirportPlanning.jsx");
const { airportSnapshot } = await vite.ssrLoadModule("/src/components/AirportReplay.jsx");

const position = {
  id: "ROLE-1", name: "调度岗", enabled: true, responsibility: "优先临近截止的任务",
  rules: [
    { output: "task_order", input: "window_remaining", weight: 2 },
    { output: "aircraft_selection", input: "preparation_minutes", weight: 1 },
    { output: "support_order", input: "job_kind", job_kind: "check", weight: 5 },
  ],
};

test("the role inspector edits only its target, preserving the ID and the applied model", () => {
  const next = newManagementRole([position]);
  assert.equal(next.id, "ROLE-2");
  assert.match(managementIssue(next), /职责/);
  const model = { management_roles: [position, next] };
  const object = { kind: "management", id: next.id };
  const parameters = objectParameters(model, object);
  assert(!Object.hasOwn(parameters, "id"));
  const draft = updateObject(model, object, { ...parameters, name: "值班岗", responsibility: "安排任务", enabled: false });
  assert.equal(managementIssue(draft.management_roles[1]), "");
  assert.equal(draft.management_roles[1].id, next.id);
  assert.equal(draft.management_roles[1].enabled, false);
  assert.equal(draft.management_roles[0], position);
  assert.equal(model.management_roles[1].enabled, true);
  const rule = position.rules[0];
  assert.match(managementIssue({ ...position, rules: [{ ...rule, weight: 0 }] }), /权重/);
  assert.match(managementIssue({ ...position, rules: [rule, { ...rule, weight: 3 }] }), /重复/);
});

test("the swimlane exposes the responsibility, input, weight, destination, and recorded decisions", () => {
  const step = managementStep(position.id);
  const result = { events: [{
    time: 3, event_type: "management_decision",
    data: { role_ids: [position.id], block_entries: [step], block_exits: [step] },
  }] };
  const model = { aircraft: [], tasks: [], management_roles: [position] };
  assert.equal(airportSnapshot(model, result, 2, true).blockCounts.size, 0);
  const counts = airportSnapshot(model, result, 3, true).blockCounts;
  assert.deepEqual(counts.get(step), { in: 1, out: 1 });
  assert.deepEqual(airportSnapshot(model, result, 3, false).blockCounts, counts);
  const markup = renderToStaticMarkup(createElement(ManagementLanes, { roles: model.management_roles, counts }));
  for (const label of ["调度岗", position.responsibility, "派飞窗口剩余时间", "权重 2", "飞机选择", "飞行后检查优先",
    "保障控制员", "保障工作排序", "入 1 · 出 1"]) {
    assert.ok(markup.includes(label), label);
  }
  assert.equal(renderToStaticMarkup(createElement(ManagementLanes, { roles: [] })), "");
});

test("process diagram uses project data and node drafts preserve assignments and edges", async () => {
  const { default: AirportWorkflow } = await vite.ssrLoadModule("/src/components/AirportWorkflow.jsx");
  const flow = {
    name: "自定义流程", lanes: [{ id: "A", name: "飞机" }], phases: [{ id: "P", name: "直接准备阶段" }],
    roles: [{ id: "R", name: "质量控制员" }],
    nodes: [{ id: "verify", name: "单机复核", op: "step", lane: "A", phase: "P", row: 1,
      participants: { R: "核验" }, minutes: 2, detail: "反馈" }], edges: [],
  };
  const markup = renderToStaticMarkup(createElement(AirportWorkflow, { flow }));
  for (const text of ["质量控制员", "单机复核", "直接准备阶段", "等待 2 分", "自定义流程"]) assert.ok(markup.includes(text));
  const scenario = { workflow: flow };
  const selected = { kind: "flow", id: "verify" };
  const fields = objectParameters(scenario, selected);
  const draft = updateObject(scenario, selected, { ...fields, minutes: 5 });
  assert.equal(draft.workflow.nodes[0].minutes, 5);
  assert.equal(flow.nodes[0].minutes, 2);
  assert.deepEqual(draft.workflow.nodes[0].participants, { R: "核验" });
  assert.equal(draft.workflow.edges, flow.edges);
});

test("the swimlane groups steps along the top, transposes roles and preserves each assignment", async () => {
  const { default: AirportWorkflow } = await vite.ssrLoadModule("/src/components/AirportWorkflow.jsx");
  const example = (file) => JSON.parse(readFileSync(new URL(`../../examples/${file}.json`, import.meta.url), "utf8"));
  const flow = example("airport_operations").workflow;
  // WorkflowEdge.when is filled by the model validator before API delivery.
  const render = (flow, props = {}) => renderToStaticMarkup(createElement(AirportWorkflow, {
    flow: { ...flow, edges: flow.edges.map((edge) => ({ when: [], ...edge })) }, ...props,
  }));
  const markup = render(flow);
  const values = (html, attr) => [...html.matchAll(new RegExp(`${attr}="([^"]+)"`, "g"))].map((match) => match[1]);
  assert.deepEqual(values(markup, "data-role-header"), flow.roles.map((role) => role.id));
  assert.deepEqual(values(markup, "data-phase"), ["P1", "P2", "P3", "P4"]);
  assert.deepEqual(values(markup, "colSpan"), ["3", "3", "3", "5"]);
  assert.deepEqual(values(markup, "data-role-row"), flow.roles.map((role) => role.id));
  const header = markup.split("</thead>")[0];
  assert.deepEqual(values(header, "data-step-header"), flow.nodes.map((node) => node.id));
  assert.doesNotMatch(header, /data-node=|data-block=/);
  assert.match(markup, /<tbody><tr data-role-row="R01"><th scope="row"/);
  assert.match(markup, /行列对调/);
  assert.deepEqual(values(markup, "data-node").sort(), flow.nodes.map((node) => node.id));
  const locations = (html) => [...html.matchAll(/data-block="([^"]+)" data-block-role="([^"]+)"/g)]
    .map((m) => m.slice(1).join("/")).sort();
  assert.deepEqual(locations(markup), flow.nodes.map((node) => node.id + "/" + node.block_role));
  assert.match(markup, /data-role-row="R03"[^]*?data-block="02" data-block-role="R03"[^]*?匹配并锁定飞机/);
  assert.equal(values(markup, "data-assigned").length, 18 * 14);
  assert.equal(values(markup, "data-assigned").filter((v) => v === "true").length, 34);
  assert.doesNotMatch(markup.split("</thead>")[0], />(任务|飞机|保障)</);
  const swapped = render(flow, { phasesOnTop: false });
  assert.deepEqual(values(swapped, "rowSpan"), ["3", "3", "3", "5"]);
  assert.deepEqual(values(swapped.split("</thead>")[0], "data-role-header"), flow.roles.map((role) => role.id));
  assert.deepEqual(values(swapped, "data-step-row"), flow.nodes.map((node) => node.id));
  const duties = (html) => [...html.matchAll(/data-step="([^"]+)" data-role="([^"]+)" data-assigned="([^"]+)"/g)]
    .map((m) => m.slice(1).join("/")).sort();
  assert.deepEqual(duties(markup), duties(swapped));
  assert.deepEqual(locations(markup), locations(swapped));
  const basic = render(example("airport_basic_workflow"));
  assert.equal(values(basic, "data-node").length, 12);
  assert.equal(values(basic, "data-role-header").length, 0);
  assert.match(basic, /新增流程岗位/);
  const reordered = { ...flow, roles: flow.roles.toReversed(), nodes: [
    { ...flow.nodes[0], row: 3 }, { ...flow.nodes[1], row: 2 }, ...flow.nodes.slice(2),
  ].map(({ block_role, ...node }) => node) };
  const replay = render(reordered, { tasks: [], snapshot: { readiness: [], visits: new Map([["02", 7]]) } });
  assert.deepEqual(values(replay, "data-role-header"), reordered.roles.map((r) => r.id));
  assert.ok(locations(replay).includes("02/R06"));
  assert.deepEqual(values(replay, "data-step-header").slice(0, 3), ["03", "02", "01"]);
  assert.match(replay, /经过 7 次/);
  assert.doesNotMatch(replay, /编辑岗位|填写职责/);
});

test("manual and assistant drafts address one role or cell without changing adjacent duties or execution", () => {
  const scenario = JSON.parse(readFileSync(new URL("../../examples/airport_operations.json", import.meta.url), "utf8"));
  const original = scenario.workflow;
  const role = { kind: "flow-role", id: "R08" };
  const cell = { kind: "flow-duty", id: "05", roleId: "R08" };
  const renamed = updateObject(scenario, role, { name: "联络员", responsibility: "对接保障需求" });
  assert.deepEqual(objectParameters(renamed, role), { name: "联络员", responsibility: "对接保障需求" });
  assert.equal(renamed.workflow.nodes, original.nodes);
  const changed = updateObject(renamed, cell, { action: "报告准备情况" });
  assert.deepEqual(changed.workflow.nodes[4].participants, { ...original.nodes[4].participants, R08: "报告准备情况" });
  assert.equal(changed.workflow.nodes[3], original.nodes[3]);
  const cleared = updateObject(changed, cell, { action: "  " });
  assert.deepEqual(objectParameters(cleared, cell), { action: "" });
  assert.equal(Object.hasOwn(cleared.workflow.nodes[4].participants, "R08"), false);
  assert.throws(() => updateObject(changed, cell, { action: 2 }), /文字/);
  const added = updateObject(changed, { ...cell, id: "01" }, { action: "汇总任务" });
  const removed = removeWorkflowRole(added, "R08");
  assert.equal(removed.workflow.roles.length, 17);
  assert.ok(removed.workflow.nodes.every((n) => !Object.hasOwn(n.participants, "R08")));
  assert.deepEqual(removed.workflow.nodes[0], original.nodes[0]);
  assert.equal(removed.workflow.edges, original.edges);
  assert.equal(original.roles[7].name, "起飞线值班员");
  assert.ok(original.nodes[4].participants.R08);
});

test("replay tracks the selected task, waits for job completion and respects the time cursor", () => {
  const model = { tasks: [{ id: "T" }, { id: "U" }], aircraft: [{ id: "A" }], workflow: { nodes: [] } };
  const result = { events: [
    { time: 0, event_type: "aircraft_assigned", entity_id: "T", data: { aircraft_id: "A", actor: "task_controller" } },
    { time: 0, node_id: "04", event_type: "workflow_transition", entity_id: "A",
      data: { action: "support", aircraft_id: "A", task_id: "T", edge_id: "work" } },
    { time: 0, event_type: "support_plan_created", entity_id: "A", data: { job_id: "J", task_id: "T" } },
    { time: 1, event_type: "crew_started", entity_id: "A", data: { job_id: "J", task_id: "T" } },
    { time: 2, event_type: "crew_released", entity_id: "A", data: { job_id: "J", task_id: "T" } },
    { time: 2, node_id: "06", event_type: "workflow_transition", entity_id: "A",
      data: { action: "join", aircraft_id: "A", task_id: "T", edge_id: "ready" } },
  ] };
  const snapshot = (time, task = "T") => airportSnapshot(model, result, time, true, task);
  assert.equal(snapshot(0).readiness[0].status, "等待开工");
  assert.equal(snapshot(1).readiness[0].status, "执行中");
  assert.equal(snapshot(2).readiness[0].ready, true);
  assert.deepEqual([...snapshot(1).visitedEdges], ["work"]);
  assert.deepEqual([...snapshot(2).visitedEdges], ["work", "ready"]);
  assert.equal(snapshot(2, "U").visits.size, 0);
});

test("stage edits keep stable IDs, render empty phases, and connect the owning rows after a transfer", async () => {
  const { default: AirportWorkflow } = await vite.ssrLoadModule("/src/components/AirportWorkflow.jsx");
  const { stageGroups, stageEdges, nextStageId, suggestedHandoff } =
    await vite.ssrLoadModule("/src/components/workflowStages.js");
  const flow = JSON.parse(readFileSync(new URL("../../examples/airport_operations.json", import.meta.url), "utf8")).workflow;
  flow.edges = flow.edges.map((e) => ({ when: [], ...e }));
  const phase = { kind: "flow-phase", id: "P2" };
  const changed = updateObject({ workflow: flow }, phase, { name: "新准备阶段" });
  assert.deepEqual(objectParameters(changed, phase), { name: "新准备阶段" });
  assert.equal(changed.workflow.phases[1].id, "P2");
  assert.equal(changed.workflow.nodes, flow.nodes);
  assert.equal(objectParameters({ workflow: flow }, phase).name, "直接准备阶段");
  assert.equal(nextStageId(flow, true), "P5");
  assert.equal(nextStageId(flow, false), "15");
  const order = stageGroups(flow);
  assert.equal(suggestedHandoff(order, flow.edges, "P2", 3).id, "e05-06");
  assert.equal(suggestedHandoff(order, flow.edges, "P2", 4).id, "e06-07");
  const moved = {
    ...flow,
    phases: [...flow.phases, { id: "P5", name: "空阶段" }],
    nodes: flow.nodes.filter((node) => node.id !== "06").map((node) =>
      node.id === "05" ? { ...node, operations: [{ id: "06" }] } : node),
  };
  assert.equal(nextStageId(moved, false), "15");
  const edges = stageEdges(moved);
  assert.equal(edges.some((e) => e.source === "06" || e.target === "06"), false);
  assert.equal(edges.find((e) => e.id === "e06-10").source, "05");
  assert.equal(flow.edges.find((e) => e.id === "e06-10").source, "06");
  assert.equal(edges.some((e) => e.id === "e05-06"), false);
  const markup = renderToStaticMarkup(createElement(AirportWorkflow, { flow: moved }));
  assert.equal((markup.match(/class="flow-blank"/g) ?? []).length, moved.roles.length);
  assert.equal((markup.match(/data-assigned=/g) ?? []).length, moved.roles.length * moved.nodes.length);
  assert.match(markup, /编辑阶段 空阶段/);
  assert.match(markup, /在空阶段新增小阶段/);
  assert.match(markup, /含 1 项承接动作/);
  const replay = renderToStaticMarkup(createElement(AirportWorkflow, {
    flow: moved, snapshot: { readiness: [], visits: new Map() }, tasks: [],
  }));
  assert.doesNotMatch(replay, /编辑阶段|新增小阶段/);
  assert.match(replay, /暂无小阶段/);
});

test("a block moves independently of its duties, clears on role removal and remains visible without assignments", async () => {
  const { default: AirportWorkflow } = await vite.ssrLoadModule("/src/components/AirportWorkflow.jsx");
  const model = JSON.parse(readFileSync(new URL("../../examples/airport_operations.json", import.meta.url), "utf8"));
  const target = { kind: "flow", id: "02" };
  const fields = objectParameters(model, target);
  assert.equal(fields.block_role, "R03");
  const draft = updateObject(model, target, { ...fields, block_role: "R06" });
  const node = draft.workflow.nodes[1];
  assert.deepEqual(node, { ...model.workflow.nodes[1], block_role: "R06" });
  assert.equal(model.workflow.nodes[1].block_role, "R03");
  assert.equal(model.workflow.edges, draft.workflow.edges);
  const removed = removeWorkflowRole(draft, "R06");
  assert.equal(removed.workflow.nodes[1].block_role, null);
  const flow = removeWorkflowRole(removed, "R03").workflow;
  flow.edges = flow.edges.map((edge) => ({ when: [], ...edge }));
  for (const phasesOnTop of [true, false]) {
    const html = renderToStaticMarkup(createElement(AirportWorkflow, { flow, phasesOnTop }));
    assert.match(html, /未定位/);
    assert.equal((html.match(/data-node="02"/g) ?? []).length, 1);
    assert.doesNotMatch(html, /data-block="02" data-block-role/);
  }
});

test("grid connectors turn between cells, separate returns and transpose with their blocks", async () => {
  const { workflowPaths } = await vite.ssrLoadModule("/src/components/workflowPaths.js");
  const boxes = new Map([[0, 0], [1, 3], [2, 2], [3, 4]].map(([col, row]) => {
    const x = 80 * col + 40, y = 60 * row + 30;
    return [col, { x, y, left: x - 31, right: x + 31, top: y - 22, bottom: y + 22,
      colStart: x - 40, colEnd: x + 40, rowStart: y - 30, rowEnd: y + 30 }];
  }));
  const edges = [{ source: 0, target: 1 }, { source: 2, target: 0 }, { source: 3, target: 0 },
    { source: 1, target: 1 }, { source: 2, target: 3, port: "info" }];
  const parse = (across) => workflowPaths(edges, boxes, across).map((path) =>
    path.slice(1).split("L").map((point) => point.split(" ").map(Number)));
  const paths = parse(true);
  assert.deepEqual(paths[0], [[71, 30], [80, 30], [80, 210], [89, 210]]);
  assert.notDeepEqual(paths[1].at(-1), paths[2].at(-1));
  assert.notEqual(paths[1].at(-2)[1], paths[2].at(-2)[1]);
  assert.notDeepEqual(paths[3][0], paths[3].at(-1));
  assert.deepEqual(parse(false), paths.map((points) => points.map(([x, y]) => [y, x])));
  for (const points of paths) {
    for (const [i, [x, y]] of points.entries()) {
      if (i > 0) assert.ok(x === points[i - 1][0] || y === points[i - 1][1]);
    }
  }
});
