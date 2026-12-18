import assert from "node:assert/strict";
import test from "node:test";

import { api } from "../src/api.js";

test("airport model drafts are applied relative to the version they were based on", async (t) => {
  const previousRevision = "a".repeat(64);
  const updatedRevision = "b".repeat(64);
  const model = { crew_id: "GROUND-1" };
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify(model), {
    headers: { ETag: `"${updatedRevision}"` },
  }));
  assert.deepEqual(await api.updateAirportModel("model-token", model, previousRevision), {
    scenario: model, revision: updatedRevision,
  });
  const [path, request] = fetch.mock.calls[0].arguments;
  assert.equal(path, "/api/airport/model");
  assert.equal(request.method, "PUT");
  assert.equal(request.headers.Authorization, "Bearer model-token");
  assert.equal(request.headers["If-Match"], `"${previousRevision}"`);
});

test("chat includes the active axes, selected sample and draft marker", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response("{}"));
  await api.sendAirportMessage("id", "analysis-token", "解释样本", "batch-1", undefined, 2, true);
  await api.sendAirportMessage("id", "model-token", "长草稿提示词", null, "填参", null, false);
  const [, analysis] = fetch.mock.calls[0].arguments;
  const [, draft] = fetch.mock.calls[1].arguments;
  assert.deepEqual(JSON.parse(analysis.body), {
    message: "解释样本", airport_run_id: "batch-1", airport_sample_index: 2, airport_phases_on_top: true,
  });
  assert.deepEqual(JSON.parse(draft.body), { message: "长草稿提示词", airport_display_message: "填参", airport_phases_on_top: false });
});


test("deleting a history entry authorizes the experiment role and accepts an empty response", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  assert.equal(await api.deleteAirportHistory("analysis-token", "run-1"), null);
  const [path, request] = fetch.mock.calls[0].arguments;
  assert.equal(path, "/api/airport/history/run-1");
  assert.equal(request.method, "DELETE");
  assert.equal(request.headers.Authorization, "Bearer analysis-token");
});

test("stage preview sends the current draft without saving or replacing the applied model", async (t) => {
  const workflow = { phases: [{ id: "P1", name: "准备" }] };
  const edit = { action: "add_phase", id: "P2", name: "复核" };
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify(workflow)));
  await api.previewAirportStage("model-token", workflow, edit);
  const [path, req] = fetch.mock.calls[0].arguments;
  assert.equal(path, "/api/airport/model/stages/preview");
  assert.equal(req.method, "POST");
  assert.equal(req.headers.Authorization, "Bearer model-token");
  assert.deepEqual(JSON.parse(req.body), { workflow, stage_edits: [edit] });
});
