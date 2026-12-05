import { Type } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const none = Type.Object({});
const fields = Type.Record(Type.String(), Type.Unknown());
const emptyTools = [
  ["get_airport_model", "读取当前已应用机场模型、版本和字段 Schema。"],
  ["get_airport_experiment", "读取当前保存的批量仿真实验设置。"],
  ["run_airport_simulation", "用已应用的机场模型和当前实验设置运行并保存批次。"],
  ["list_airport_runs", "列出此工作区的实验历史、页面显示名称（label）和记录 ID。"],
] as const;

export default function airportTools(pi: ExtensionAPI) {
  const base = process.env.RFA_API_BASE_URL?.replace(/\/+$/, "");
  const session = process.env.RFA_AIRPORT_TOOL_SESSION;
  const token = process.env.RFA_AIRPORT_TOOL_TOKEN;

  async function call(name: string, parameters: object, signal?: AbortSignal) {
    if (!base || !session || !token) throw new Error("机场工具会话未配置。");
    const response = await fetch(
      `${base}/api/agent/sessions/${encodeURIComponent(session)}/tools`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ ...parameters, tool: name }),
        redirect: "error",
        signal,
      },
    );
    if (!response.ok) {
      const body = await response.text();
      throw new Error(`机场工具失败（${response.status}） ${body}`);
    }
    const result = await response.json();
    return { content: [{ type: "text" as const, text: JSON.stringify(result) }], details: {} };
  }

  for (const [name, description] of emptyTools) {
    pi.registerTool({
      name, label: name, description, parameters: none,
      execute: (_callId, params, signal) => call(name, params, signal),
    });
  }

  pi.registerTool({
    name: "update_airport_model",
    label: "修改机场模型",
    description: "保存用户明确要求的模型修改。先读取当前版本。changes 仅替换指定顶层字段；也可按编号修改现有任务或飞机的指定字段。整组新增或移除通过替换对应列表。运行规则固定。",
    parameters: Type.Object({
      revision: Type.String({ minLength: 64, maxLength: 64 }),
      changes: Type.Optional(fields),
      task_changes: Type.Optional(Type.Record(Type.String(), fields)),
      aircraft_changes: Type.Optional(Type.Record(Type.String(), fields)),
    }),
    execute: (_callId, params, signal) => call("update_airport_model", params, signal),
  });

  pi.registerTool({
    name: "configure_airport_experiment",
    label: "修改实验设置",
    description: "保存指定的实验设置，未提供的参数沿用原值。",
    parameters: Type.Object({
      changes: Type.Object({
        random_seed: Type.Optional(Type.Integer({ minimum: 0, maximum: 4294967295 })),
        sample_count: Type.Optional(Type.Integer({ minimum: 1, maximum: 1000 })),
        record_replay: Type.Optional(Type.Boolean()),
      }),
    }),
    execute: (_callId, params, signal) => call("configure_airport_experiment", params, signal),
  });

  pi.registerTool({
    name: "delete_airport_run",
    label: "删除实验记录",
    description: "仅当用户本轮明确要求删除某条实验记录时使用。使用实验历史中的记录 ID，不使用显示序号。会永久删除该条记录和样本回放。",
    parameters: Type.Object({ run_id: Type.String({ minLength: 1, maxLength: 64 }) }),
    execute: (_callId, params, signal) => call("delete_airport_run", params, signal),
  });

  pi.registerTool({
    name: "get_airport_results",
    label: "读取推演结果",
    description: "读取指定批次（默认当前选中或最近一次运行）的真实指标。指定样本时读取已保存的回放，事件可分页；依据这些结果回答用户。",
    parameters: Type.Object({
      run_id: Type.Optional(Type.String()),
      sample_index: Type.Optional(Type.Integer({ minimum: 1, maximum: 1000 })),
      event_offset: Type.Optional(Type.Integer({ minimum: 0 })),
      event_limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 100 })),
    }),
    execute: (_callId, params, signal) => call("get_airport_results", params, signal),
  });
}
