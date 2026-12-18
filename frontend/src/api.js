export class ApiError extends Error {
  constructor(message, status, payload) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

async function request(path, options = {}, select = (payload) => payload) {
  const response = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = text;
    }
  }
  if (!response.ok) {
    const detail = payload && payload.detail;
    const message =
      (Array.isArray(payload?.issues) && payload.issues.map((issue) => issue.message).filter(Boolean).join("；")) ||
      (typeof detail === "string" ? detail : null) ||
      (detail && typeof detail === "object" && typeof detail.message === "string"
        ? detail.message
        : null) ||
      (Array.isArray(detail) ? detail.map((issue) => issue.msg).filter(Boolean).join("；") : null) ||
      `请求失败 (${response.status})`;
    throw new ApiError(message, response.status, payload);
  }
  return select(payload, response);
}

const authorize = (token) => ({ Authorization: `Bearer ${token}` });

export const api = {
  createAirportWorkspace: (template = "training") => request(`/api/airport/workspaces?template=${encodeURIComponent(template)}`, { method: "POST" }),
  copyAirportWorkspace: (token) => request("/api/airport/workspaces/copy", { method: "POST", headers: authorize(token) }),
  restoreAirportWorkspace: (token) => request("/api/airport/workspaces/current", { headers: authorize(token) }),
  listAirportRuns: (token) => request("/api/airport/runs", { headers: authorize(token) }),
  deleteAirportHistory: (token, id) => request(`/api/airport/history/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: authorize(token),
  }),
  getAirportBatch: (token, id) => request(`/api/airport/batches/${encodeURIComponent(id)}`, { headers: authorize(token) }),
  listAirportBatches: (token) => request("/api/airport/batches", { headers: authorize(token) }),
  runAirportBatch: (token, settings) => request("/api/airport/batches", {
    method: "POST",
    headers: authorize(token),
    body: JSON.stringify(settings),
  }),
  getAirportSample: (token, id, index) => request(
    `/api/airport/batches/${encodeURIComponent(id)}/samples/${index}`,
    { headers: authorize(token) },
  ),
  updateAirportModel: (token, model, revision) => request("/api/airport/model", {
    method: "PUT",
    headers: { ...authorize(token), "If-Match": `"${revision}"` },
    body: JSON.stringify(model),
  }, (scenario, response) => ({ scenario, revision: JSON.parse(response.headers.get("ETag")) })),
  validateAirportModel: (token, model) => request("/api/airport/model/validate", {
    method: "POST",
    headers: authorize(token),
    body: JSON.stringify(model),
  }),
  previewAirportStage: (token, workflow, edit) => request("/api/airport/model/stages/preview", {
    method: "POST",
    headers: authorize(token),
    body: JSON.stringify({ workflow, stage_edits: [edit] }),
  }),
  createAgentSession: (token, conversationId) => request(`/api/agent/sessions?conversation_id=${encodeURIComponent(conversationId)}`, {
    method: "POST", headers: authorize(token),
  }),
  getAirportConversation: (token) => request("/api/agent/airport-conversation", { headers: authorize(token) }),
  listAirportConversations: (token) => request("/api/agent/airport-conversations", { headers: authorize(token) }),
  newAirportConversation: (token) => request("/api/agent/airport-conversations", {
    method: "POST", headers: authorize(token),
  }),
  selectAirportConversation: (token, id) => request(`/api/agent/airport-conversations/${encodeURIComponent(id)}/select`, {
    method: "POST", headers: authorize(token),
  }),
  archiveAirportConversation: (token, id) => request(`/api/agent/airport-conversations/${encodeURIComponent(id)}/archive`, {
    method: "POST", headers: authorize(token),
  }),
  sendAirportMessage: (sessionId, token, message, runId, displayMessage, sampleIndex, phasesOnTop) =>
    request(`/api/agent/sessions/${encodeURIComponent(sessionId)}/messages`, {
      method: "POST",
      headers: authorize(token),
      body: JSON.stringify({
        message, airport_run_id: runId ?? undefined, airport_display_message: displayMessage,
        airport_sample_index: sampleIndex ?? undefined, airport_phases_on_top: phasesOnTop,
      }),
    }),
  agentEventsUrl: (sessionId, afterEvent) =>
    `/api/agent/sessions/${encodeURIComponent(sessionId)}/events?last_event_id=${afterEvent}`,
};
