import { Type } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const none = Type.Object({});
const fields = Type.Record(Type.String(), Type.Unknown());
const managementRole = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String({ minLength: 1 }),
  responsibility: Type.String({ minLength: 1 }),
  enabled: Type.Optional(Type.Boolean()),
  rules: Type.Array(Type.Object({
    output: Type.String({ enum: ["task_order", "aircraft_selection", "support_order"] }),
    input: Type.String({
      description: "任务排序可用 task_priority、window_remaining、waiting_minutes。选机可用 preparation_minutes、sorties。保障排序可用 job_kind、job_minutes、waiting_minutes、task_priority。",
    }),
    weight: Type.Optional(Type.Number({ exclusiveMinimum: 0, description: "正权重，默认 1" })),
    job_kind: Type.Optional(Type.String({
      description: "仅按作业类别加分时指定",
      enum: ["support", "check", "preventive", "turnaround", "servicing", "maintenance"],
    })),
  }), { minItems: 1 }),
});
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
    description: "修改并应用当前项目。先读取模型与 revision。阶段和小阶段的增删改名排序用 stage_edits。workflow_changes 按集合和编号编辑图，新增用新编号和完整字段，删除用 null，不在字段里传 id。roles 修改岗位及总体职责，duty_changes 修改小阶段的岗位职责。changes.workflow 用于整组替换。排序岗位单独使用 add_management_roles 或 management_role_changes。",
    parameters: Type.Object({
      revision: Type.String({ minLength: 64, maxLength: 64 }),
      changes: Type.Optional(fields),
      stage_edits: Type.Optional(Type.Array(Type.Object({
        action: Type.String({ enum: ["add_phase", "rename_phase", "move_phase", "delete_phase",
          "add_step", "rename_step", "move_step", "delete_step", "restore_step"] }),
        id: Type.String({ minLength: 1 }),
        name: Type.Optional(Type.String({ minLength: 1 })),
        phase: Type.Optional(Type.String({ description: "新增、移动或拆出小阶段的目标阶段编号" })),
        position: Type.Optional(Type.Integer({ minimum: 1, description: "目标显示位置，从 1 开始，执行仍按连线" })),
        edge_id: Type.Optional(Type.String({ description: "新增小阶段插入的执行交接线编号" })),
        minutes: Type.Optional(Type.Number({ minimum: 0 })),
        move_to: Type.Optional(Type.String({ description: "删除时承接内容的同级阶段或小阶段编号，普通步骤自动接续时省略" })),
      }), { description: "按顺序增删、改名、调整阶段或小阶段位置。请先读 workflow_contract.stages。" })),
      duty_changes: Type.Optional(Type.Record(Type.String(), Type.Record(Type.String(), Type.Union([Type.String(), Type.Null()])), {
        description: '按小阶段编号和岗位编号更新单元格，如 {"05":{"R08":"汇总状态","R10":null}}。null 清空，其他单元格保留。',
      })),
      workflow_changes: Type.Optional(Type.Object({
        nodes: Type.Optional(Type.Record(Type.String(), Type.Union([fields, Type.Null()]), {
          description: '按小阶段编号修改。移动流程块到岗位交叉格用 {"02":{"block_role":"R03"}}，null 作为 block_role 值恢复自动定位。连线随块移动，职责独立。',
        })),
        edges: Type.Optional(Type.Record(Type.String(), Type.Union([fields, Type.Null()]))),
        lanes: Type.Optional(Type.Record(Type.String(), Type.Union([fields, Type.Null()]))),
        phases: Type.Optional(Type.Record(Type.String(), Type.Union([fields, Type.Null()]))),
        roles: Type.Optional(Type.Record(Type.String(), Type.Union([fields, Type.Null()]))),
      })),
      task_changes: Type.Optional(Type.Record(Type.String(), fields)),
      aircraft_changes: Type.Optional(Type.Record(Type.String(), fields)),
      add_management_roles: Type.Optional(Type.Array(managementRole)),
      management_role_changes: Type.Optional(Type.Record(Type.String(), fields)),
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
