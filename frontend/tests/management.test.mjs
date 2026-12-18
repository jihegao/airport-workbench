import assert from "node:assert/strict";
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
const { objectParameters, updateObject } = await vite.ssrLoadModule("/src/components/AirportPlanning.jsx");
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
