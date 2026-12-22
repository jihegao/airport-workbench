import { useEffect, useMemo, useRef, useState } from "react";

import { api, ApiError } from "../api";
import AirportAgent from "./AirportAgent";
import AirportWorkflow from "./AirportWorkflow";
import { operationOwners } from "./workflowStages";
import {
  decisions, jobKinds, ManagementLanes, managementIssue, managementStep, newManagementRole,
} from "./AirportManagement";
import {
  MissionPlanning, ModelObjects, ObjectInspector, objectParameters, postflightWork, updateObject,
} from "./AirportPlanning";
import AirportProperties from "./AirportProperties";
import { airportSnapshot, eventForTask, formatMinutes, ReplayEntities } from "./AirportReplay";
import "./airport.css";

const lanes = [
  ["任务信息表"],
  ["任务控制员", "Agent"],
  ["飞机机群"],
  ["保障控制员", "Agent"],
  ["保障系统", "人员与设备"],
];

const phases = [
  [59, "任务入表与分配"],
  [218, "保障排程与执行"],
  [446, "派飞与任务回写"],
  [609, "飞行后检查与保障"],
  [1140, "飞行中故障与维修", true],
];

const steps = [
  ["arrival", 0, 96, "输入任务数据", "校验后进入待分配队列"],
  ["assign", 1, 96, "有合格飞机？", "健康、能力、可用时段"],
  ["fleet", 2, 96, "飞机状态", "健康与占用状态"],
  ["wait-aircraft", 0, 162, "等待可用飞机", "机群状态变化后重算"],
  ["lock", 2, 162, "锁定飞机", "绑定飞机与指定任务"],
  ["requirements", 0, 254, "任务保障要求", "工序、用时与资源"],
  ["aircraft-requirements", 2, 254, "飞机任务要求", "任务能力与准备时间"],
  ["crew-state", 4, 254, "当前作业状态", "人员与设备占用"],
  ["plan", 3, 318, "编排保障计划", "工序和资源时窗可行？"],
  ["wait-crew", 3, 390, "等待班组", "资源释放后重新评估"],
  ["work", 4, 390, "按计划作业", "人员与设备依序执行"],
  ["feedback", 4, 482, "回传作业结果", "更新作业与班组状态"],
  ["ready", 3, 482, "确认保障齐套", "齐套后通知任务控制员"],
  ["dispatch", 1, 482, "复核派飞条件", "飞机健康、保障及时窗"],
  ["flight", 2, 553, "执行飞机任务", "任务结束后进行检查"],
  ["outcome", 0, 553, "回写任务结果", "完成、超期或中断"],
  ["postflight-check", 2, 646, "飞行后检查", "检查飞机并上报故障"],
  ["postflight-fault", 3, 646, "故障如何处置？", "检查结果与放行规则"],
  ["defer-fault", 2, 725, "允许带故飞行", "限当天再出动一次"],
  ["postflight-repair", 4, 725, "转维修与验收", "验收合格后继续"],
  ["preventive-decision", 3, 819, "需要预防性维修？", "核对累计飞行时间"],
  ["preventive", 4, 819, "执行预防性维修", "维护后重置累计时间"],
  ["postflight-plan", 3, 921, "当天还有任务？", "核对同日待飞任务"],
  ["turnaround", 4, 921, "再次出动准备", "衔接当天后续任务"],
  ["servicing", 4, 993, "飞行后保障", "完成本次飞行收尾"],
  ["postflight-ready", 2, 1068, "回到可用机群", "等待下一次任务分配"],
  ["fault", 2, 1177, "飞行中发生故障", "中断该架飞机的任务"],
  ["status", 0, 1246, "更新任务状态", "待分配、超期或中断"],
  ["reassign", 1, 1246, "解除任务绑定", "释放未故障飞机"],
  ["unavailable", 2, 1246, "移出可用机群", "可移交时转入维修"],
  ["repair-plan", 3, 1246, "调整保障与排维修", "撤销未执行预约"],
  ["repair", 4, 1246, "执行维修与验收", "验收未通过则复验"],
  ["wake", 1, 1316, "唤醒待分配任务", "按新机群状态重算"],
  ["restore", 2, 1316, "验收后恢复可用", "更新健康状态与计量"],
];

const arrows = [
  ["M164 119H196"], ["M376 119H344", true],
  ["M270 142V185H164"], ["M270 185H376"], ["M524 185H630V318"],
  ["M90 300V351H556", true], ["M450 300V332H556", true],
  ["M810 300V340H704", true],
  ["M630 364V390"], ["M704 355H810V390"], ["M810 436V482"],
  ["M736 505H704"], ["M556 505H344"],
  ["M270 528V570H376"], ["M376 589H164"],
  ["M450 599V646"], ["M524 669H556"],
  ["M578 692V710H450V725"], ["M704 680H810V725"],
  ["M630 692V819"],
  ["M450 771V796H630V819"], ["M810 771V796H630"],
  ["M704 842H736"], ["M630 865V921"], ["M810 865V899H630V921"],
  ["M704 944H736"], ["M630 967V1016H736"],
  ["M884 944H892V1091H524"], ["M810 1039V1091"],
  ["M376 577H366V1200H376"],
  ["M450 1223V1246"], ["M376 1269H344"], ["M196 1269H164"],
  ["M524 1269H556"], ["M704 1269H736"],
  ["M810 1292V1339H524"], ["M376 1339H344"],
];

const arrowLabels = [
  [224, 177, "否"], [322, 177, "是"], [613, 381, "等待"],
  [757, 347, "下发计划"], [450, 497, "保障齐套"], [324, 562, "通过"],
  [270, 582, "任务结果"],
  [507, 705, "可递延"], [774, 711, "需维修"], [654, 748, "无故障"],
  [716, 833, "做"], [648, 894, "跳过"], [716, 935, "有"], [651, 1008, "无"],
  [658, 1329, "验收合格"],
];

const roles = {
  task_table: "任务信息表",
  task_controller: "任务控制员",
  aircraft_fleet: "飞机机群",
  support_controller: "保障控制员",
  support_system: "保障系统",
};

const eventSteps = {
  task_arrived: ["任务进入", "arrival"],
  aircraft_assigned: ["锁定飞机", "lock"],
  support_plan_created: ["生成保障计划", "plan"],
  support_window_missed: ["预约无法赶上派飞窗口", "plan"],
  support_plan_rejected: ["重排后无法赶上派飞窗口，未预约", "plan"],
  support_step_started: ["开始保障步骤", "work"],
  support_step_completed: ["完成保障步骤", "work"],
  waiting_for_crew: ["等待班组", "wait-crew"],
  fault_detected: ["发现飞机故障", "fault"],
  support_plan_cancelled: ["撤销旧保障预约", "repair-plan"],
  support_plan_invalidated: ["保障计划失效", "repair-plan"],
  crew_plan_adjusted: ["调整作业排程", "plan"],
  aircraft_unbound: ["解除飞机绑定", "reassign"],
  maintenance_planned: ["预约维修与验收", "repair-plan"],
  waiting_for_aircraft: ["等待可用飞机", "wait-aircraft"],
  support_completed: ["保障作业完成", "feedback"],
  crew_released: ["班组释放", "feedback"],
  task_dispatched: ["复核通过，派飞", "dispatch"],
  crew_started: ["班组开工", "work"],
  repair_started: ["开始维修", "repair"],
  task_completed: ["任务完成", "outcome"],
  task_expired: ["任务超期", "outcome"],
  aircraft_available: ["飞机恢复可用", "restore"],
  repair_completed: ["维修完成", "repair"],
  inspection_started: ["开始验收", "repair"],
  inspection_passed: ["验收合格", "repair"],
  inspection_failed: ["验收未通过", "repair"],
  task_interrupted: ["任务中断", "outcome"],
  spare_wait: ["等待备件", "repair"],
  spares_available: ["备件到位", "repair"],
  repair_resources_unavailable: ["维修资源不足", "repair-plan"],
  support_resources_unavailable: ["任务保障资源不足", "plan"],
  postflight_check_requested: ["申请飞行后检查", "postflight-check"],
  postflight_check_started: ["开始飞行后检查", "postflight-check"],
  postflight_check_completed: ["完成飞行后检查", "postflight-check"],
  postflight_fault_deferred: ["批准带故飞行", "defer-fault"],
  deferred_flight_started: ["按递延许可出动", "defer-fault"],
  postflight_deferral_expired: ["递延期限到期，转维修", "postflight-repair"],
};

function detailsFor(event) {
  const { event_type: type, data } = event;
  if (type === "management_decision") {
    return [`岗位决策 · ${decisions[data.output].label}`, data.output === "support_order" ? "plan" : "assign"];
  }
  if (type === "support_plan_cancelled" && data.reason === "window_after_reorder") {
    return ["重排后无法赶上派飞窗口，撤销预约", "plan"];
  }
  const [label, step] = eventSteps[type] || [type, null];
  const work = postflightWork[data.job_kind];
  const workStep = data.job_kind === "check" ? "postflight-check" : data.job_kind;
  if (type === "postflight_fault_decision") {
    return [{ clear: "检查无故障", repair: "决定转维修", defer: "决定递延故障" }[data.decision], "postflight-fault"];
  }
  if (type === "postflight_preventive_decision") {
    return [data.due ? "已达到预防性维修间隔" : "本次跳过预防性维修", "preventive-decision"];
  }
  if (type === "postflight_service_decision") return [`决定安排${work}`, "postflight-plan"];
  if (type === "postflight_resources_unavailable") return [`${work}资源不足`, workStep];
  if (type === "postflight_job_planned") return [`排程${work}`, workStep];
  if (type === "postflight_job_instant") return [`${work}完成`, workStep];
  if (work && data.step_name) return [label, workStep];
  if (work && type === "crew_started") return [`开始${work}`, workStep];
  if (work && type === "crew_released") return [`${work}完成`, workStep];
  if (data.postflight) return [label, "postflight-repair"];
  if (type === "aircraft_available" && data.reason === "postflight_complete") return ["飞行后作业完成，回到可用机群", "postflight-ready"];
  if (type === "crew_started" && data.job_kind === "maintenance") return ["班组开始维修", "repair"];
  if (type === "crew_released" && data.job_kind === "maintenance") return [label, "repair"];
  if (type === "aircraft_available" && data.reason === "task_completed") return ["任务结束，飞机可用", "fleet"];
  if (type === "aircraft_unbound" && data.reason === "task_completed") return [label, "flight"];
  if (type === "aircraft_assigned" && data.attempt > 1) return ["换机并锁定", step];
  return [label, step];
}

function describeEvent(event, managementRoles) {
  const { data, entity_id: entityId } = event;
  if (event.event_type === "management_decision") {
    const names = managementRoles.filter((role) => data.role_ids.includes(role.id)).map((role) => role.name);
    const order = data.ranking.map((item) => {
      const label = item.job_kind ? [item.task_id, item.aircraft_id, jobKinds[item.job_kind]].filter(Boolean).join(" / ") : item.id;
      return `${label}（得分 ${formatMinutes(item.score)}）`;
    });
    return [names.join("、"), data.output === "aircraft_selection" && entityId, order.join(" → ")].filter(Boolean).join(" · ");
  }
  const values = [...new Set([entityId, data.aircraft_id, ...(data.aircraft_ids ?? data.failed_aircraft_ids ?? []), data.task_id, data.flight_task_id].filter(Boolean))];
  if (data.required) values.push(`就绪 ${data.ready_count}/${data.required} 架`);
  if (data.missing?.length) values.push(`等待 ${data.missing.join("、")}`);
  if (data.components?.length) values.push(data.components.join("、"));
  if (data.component) values.push(data.component);
  if (data.next_tasks?.length) values.push(`后续任务 ${data.next_tasks.join("、")}`);
  if (data.step_name) {
    values.push(`第 ${data.step_number} 步 ${data.step_name}`);
    if (data.step_minutes != null) {
      values.push(`${formatMinutes(data.step_minutes)} 分 · ${data.personnel} 人`);
      values.push(...Object.entries(data.resources ?? {}).map(([name, quantity]) => `${name} × ${quantity}`));
    }
  }
  if (data.deadline != null) values.push(`最迟 ${formatMinutes(data.deadline)} 分钟`);
  if (data.waited > 0) values.push(`已等 ${formatMinutes(data.waited)} 分钟`);
  if (["support_plan_created", "maintenance_planned", "postflight_job_planned", "crew_plan_adjusted"].includes(event.event_type)) {
    values.push(`预约 ${formatMinutes(data.planned_start)}–${formatMinutes(data.planned_end)} 分钟`);
  }
  return values.join(" · ");
}

function Diagram({ activeStep, onSelect, counts, managementRoles }) {
  const activeRole = managementRoles.find((role) => role.enabled && managementStep(role.id) === activeStep);
  return (
    <svg className="airport-diagram" viewBox="0 0 900 1375" role="group" aria-labelledby="airport-chart-title airport-chart-desc">
      <title id="airport-chart-title">机场运营业务流程</title>
      <desc id="airport-chart-desc">
        任务信息表接收任务。任务控制员选用健康可用飞机，保障控制员依据任务和资源状态排程，保障系统执行并回传。
        飞机完成飞行后进行检查。保障控制员决定维修或递延故障、是否做预防性维修，
        并按当天剩余任务安排再次出动准备或飞行后保障。飞行中故障走单独的维修分支。
      </desc>
      <defs>
        <marker id="airport-arrow" viewBox="0 0 8 8" markerWidth="6" markerHeight="6" refX="7" refY="4" orient="auto">
          <path d="M0 0L8 4L0 8Z" />
        </marker>
      </defs>
      {lanes.map(([name, subtitle], index) => {
        const laneX = index * 180;
        const center = laneX + 90;
        const agent = index === 1 || index === 3;
        return (
          <g key={name}>
            <rect className={agent ? "airport-lane-agent" : "airport-lane"} x={laneX} width="180" height="1375" />
            <rect className={agent ? "airport-lane-head is-agent" : "airport-lane-head"} x={laneX} width="180" height="49" />
            {index > 0 && <path className="airport-lane-rule" d={`M${laneX} 0V1375`} />}
            <text className="airport-lane-label" x={center} y={subtitle ? 22 : 30}>{name}</text>
            {subtitle && <text className="airport-svg-sub" x={center} y="39">{subtitle}</text>}
          </g>
        );
      })}
      {phases.map(([y, label, maintenance]) => (
        <g key={label} className={maintenance ? "airport-phase is-maintenance" : "airport-phase"}>
          <rect y={y} width="900" height="25" />
          <text x="16" y={y + 17}>{label}</text>
          {maintenance && <text className="airport-phase-note" x="883" y={y + 17}>飞行阶段触发</text>}
        </g>
      ))}
      {arrows.map(([path, dataLine]) => (
        <path
          key={path} className={dataLine ? "airport-arrow is-data" : "airport-arrow"}
          d={path} markerEnd="url(#airport-arrow)"
        />
      ))}
      {arrowLabels.map(([x, y, label]) => (
        <text className="airport-svg-sub" x={x} y={y} key={label}>{label}</text>
      ))}
      {steps.map(([id, lane, y, label, detail]) => {
        const x = lane * 180 + 90;
        const count = counts?.get(id);
        const subtitle = counts ? `入 ${count?.in ?? 0} · 出 ${count?.out ?? 0}` : detail;
        const active = activeStep === id || activeRole?.rules.some((rule) =>
          id === (rule.output === "support_order" ? "plan" : "assign"));
        const style = y >= 1177 ? " is-maintenance" : lane === 1 || lane === 3 ? " is-agent" : "";
        const open = () => onSelect({ kind: "logic", id, label, detail });
        return (
          <g key={id} id={`airport-step-${id}`} className={`airport-step${style}${active ? " is-active" : ""}`}
            role="button" aria-label={`${label} · ${subtitle}`} tabIndex={0} onClick={open} onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                open();
              }
            }}>
            <rect x={x - 74} y={y} width="148" height="46" rx="7" />
            <text x={x} y={y + 20}>{label}</text>
            <text className="airport-svg-sub" x={x} y={y + 36}>{subtitle}</text>
          </g>
        );
      })}
    </svg>
  );
}

const sections = [
  ["logic", "运行逻辑"],
  ["tasks", "任务"],
  ["aircraft", "飞机"],
  ["support", "保障系统"],
  ["jobs", "保障作业"],
];

function compareHistory(first, second) {
  const elapsed = Date.parse(first.created_at) - Date.parse(second.created_at);
  return elapsed || (first.id < second.id ? -1 : first.id > second.id ? 1 : 0);
}

async function openWorkspace(tokens) {
  if (typeof tokens?.model_development !== "string" || typeof tokens?.experiment_analysis !== "string") {
    throw new Error("浏览器保存的工作区凭据不完整。");
  }
  const [workspace, runs, batches] = await Promise.all([
    api.restoreAirportWorkspace(tokens.model_development),
    api.listAirportRuns(tokens.experiment_analysis),
    api.listAirportBatches(tokens.experiment_analysis),
  ]);
  const history = [...runs, ...batches].sort(compareHistory);
  return { ...workspace, tokens, history };
}

function ObjectTabs({ prefix, selected, onSelect }) {
  return (
    <nav className="airport-subtabs" role="tablist" aria-label={prefix === "model" ? "建模对象" : "回放对象"}>
      {sections.map(([id, label], index) => (
        <button key={id} type="button" role="tab" id={`airport-${prefix}-${id}`}
          aria-selected={selected === id} aria-controls={`airport-${prefix}-objects`} tabIndex={selected === id ? 0 : -1}
          onClick={() => onSelect(id)}
          onKeyDown={(event) => {
            const offsets = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: sections.length - 1 };
            if (!Object.hasOwn(offsets, event.key)) return;
            event.preventDefault();
            const next = sections.at(offsets[event.key] % sections.length)[0];
            onSelect(next);
            document.getElementById(`airport-${prefix}-${next}`).focus();
          }}>
          {label}
        </button>
      ))}
    </nav>
  );
}

function logicStep(object) {
  if (object?.kind === "flow-role" || object?.kind === "flow-phase") return undefined;
  return object?.kind === "management" ? managementStep(object.id) : object?.id;
}

function LogicView({ scenario, inspected, selectedRole, selectedPhase, activeRoleIds, snapshot, onSelect, onAdd, onAddRole, editable, taskId, onTask, phasesOnTop, onTranspose }) {
  const flow = scenario.workflow?.nodes?.length ? scenario.workflow : null;
  return (
    <section className="airport-graph" aria-label="机场运营逻辑">
      <div className="airport-legend">
        <strong>{flow ? flow.name : snapshot ? "节点累计入 / 出事件" : "机场运营泳道图"}</strong>
        <span><i aria-hidden="true" />流程与事件</span>
        <span><i className="is-data" aria-hidden="true" />{flow ? "信息汇总" : "决策数据"}</span>
        {onAdd && <div className="flow-actions">
          {flow && <>
            <button type="button" className="button" onClick={() => onSelect({ kind: "new-phase" })} disabled={!editable}>新增阶段</button>
            <button type="button" className="button" onClick={() => onSelect({ kind: "new-step",
              phase: selectedPhase ?? flow.nodes.find((n) => n.id === inspected)?.phase })} disabled={!editable}>新增小阶段</button>
          </>}
          {flow && <button type="button" className="button" onClick={onAddRole} disabled={!editable}>新增流程岗位</button>}
          <button type="button" className="button" onClick={onAdd} disabled={!editable}>{flow ? "新增排序岗位" : "新增管理岗位"}</button>
        </div>}
      </div>
      <div role="region" aria-label="机场运营泳道图">
        <ManagementLanes roles={scenario.management_roles} activeStep={inspected} activeRoleIds={activeRoleIds}
          counts={snapshot?.blockCounts} onSelect={onSelect} />
        {flow ? <AirportWorkflow flow={flow} selected={inspected} selectedRole={selectedRole} selectedPhase={selectedPhase} snapshot={snapshot}
          phasesOnTop={phasesOnTop} onTranspose={onTranspose}
          tasks={scenario.tasks} taskId={taskId} onTask={onTask} onSelect={onSelect} /> :
        <div className="airport-diagram-scroll" tabIndex={0}>
          <Diagram activeStep={inspected} counts={snapshot?.blockCounts} onSelect={onSelect} managementRoles={scenario.management_roles} />
        </div>}
      </div>
    </section>
  );
}

export default function AirportPanel({ activeView, navigation, project, projectControls, onStaleWorkspace }) {
  const [scenario, setScenario] = useState(null);
  const [tokens, setTokens] = useState(null);
  const [modelDraft, setModelDraft] = useState(null);
  const [modelRevision, setModelRevision] = useState(null);
  const [draftBase, setDraftBase] = useState(null);
  const [experiment, setExperiment] = useState(null);
  const [saving, setSaving] = useState(false);
  const workspaceRequest = useRef(null);
  const [loadError, setLoadError] = useState("");
  const [history, setHistory] = useState([]);
  const [runId, setRunId] = useState(null);
  const selectedRun = useRef(null);
  const [deletingRun, setDeletingRun] = useState(null);
  const [sampleIndex, setSampleIndex] = useState(null);
  const [sample, setSample] = useState(null);
  const [sampleError, setSampleError] = useState("");
  const [sampleAttempt, setSampleAttempt] = useState(0);
  const [modelSection, setModelSection] = useState("logic");
  const [replaySection, setReplaySection] = useState("logic");
  const [phasesOnTop, setPhasesOnTop] = useState(true);
  const flowLayout = { phasesOnTop, onTranspose: () => setPhasesOnTop((value) => !value) };
  const [inspected, setInspected] = useState(null);
  const modelAgent = useRef(null);
  const draftRevision = useRef(0);
  const latestModelRefresh = useRef(0);
  const latestToolBatch = useRef(null);
  const pendingToolBatches = useRef(new Set());
  const inspectedTrigger = useRef(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(null);
  const [playbackTime, setPlaybackTime] = useState(0);
  const [traceTask, setTraceTask] = useState("");
  const [playing, setPlaying] = useState(false);
  const canEditModel = activeView === "model";
  const canConfigureRun = activeView === "simulation";
  const activeRun = history.find((entry) => entry.id === runId);
  const isBatch = Boolean(activeRun?.settings);
  const sampleMatches = sample?.runId === runId && sample.index === sampleIndex;
  const result = activeRun?.result ?? (activeRun && sampleMatches ? sample.result : null);
  const snapshot = useMemo(() => result && airportSnapshot(activeRun.scenario, result, playbackTime, isBatch, traceTask),
    [activeRun, result, playbackTime, isBatch, traceTask]);
  const model = modelDraft ?? scenario;
  const draftStale = modelDraft !== null && draftBase !== modelRevision;

  useEffect(() => {
    let current = true;
    workspaceRequest.current ??= openWorkspace(project.tokens);
    workspaceRequest.current.then((workspace) => {
      if (current) {
        setTokens(workspace.tokens);
        setScenario(workspace.scenario);
        setHistory(workspace.history);
        selectRun(workspace.history.at(-1)?.id ?? null);
        setModelRevision(workspace.model_revision);
        setExperiment(workspace.experiment_settings);
      }
    }).catch((failure) => {
      if (!current) return;
      if (failure instanceof ApiError && failure.status === 401 && onStaleWorkspace) {
        onStaleWorkspace().catch((recoverFailure) => { if (current) setLoadError(recoverFailure.message); });
        return;
      }
      setLoadError(failure.message);
    });
    return () => { current = false; };
  }, []);

  useEffect(() => {
    if (runId === null && history.length) selectRun(history.at(-1).id);
  }, [runId, history]);

  useEffect(() => {
    if (!sampleIndex) return undefined;
    let current = true;
    api.getAirportSample(tokens.experiment_analysis, runId, sampleIndex).then((loaded) => {
      if (current) setSample({ runId, index: sampleIndex, result: loaded });
    }).catch((failure) => {
      if (current) setSampleError(failure.message);
    });
    return () => { current = false; };
  }, [tokens, runId, sampleIndex, sampleAttempt]);

  useEffect(() => {
    if (!canConfigureRun || !playing || !result) return undefined;
    const timer = window.setInterval(() => {
      setPlaybackTime((time) => Math.min(result.end, time + 1));
    }, 550);
    return () => window.clearInterval(timer);
  }, [canConfigureRun, playing, result]);

  useEffect(() => {
    if (playing && result && playbackTime >= result.end) setPlaying(false);
  }, [playing, playbackTime, result]);

  function clearPlayback() {
    setTraceTask("");
    setSelected(null);
    setPlaybackTime(0);
    setPlaying(false);
    setSampleError("");
  }

  function selectRun(id) {
    selectedRun.current = id;
    setRunId(id);
    setSampleIndex(null);
    setSample(null);
    clearPlayback();
  }

  function selectSample(index) {
    if (index === sampleIndex && !sampleError) return;
    if (index === sampleIndex) setSampleAttempt((current) => current + 1);
    setSampleIndex(index);
    setSample(null);
    clearPlayback();
  }

  function discardDraft() {
    draftRevision.current += 1;
    setModelDraft(null);
    setInspected(null);
    setError("");
  }

  function changeModel(next) {
    const { end, fault, ...parameters } = next;
    draftRevision.current += 1;
    if (!modelDraft) setDraftBase(modelRevision);
    setModelDraft(parameters);
    setError("");
  }

  async function saveModel() {
    if (!canEditModel || !modelDraft || draftStale || saving || running) return;
    const emptyPhase = modelDraft.workflow?.phases.find((phase) => !phase.name.trim());
    const emptyStep = modelDraft.workflow?.nodes.find((node) => !node.name.trim());
    if (emptyPhase || emptyStep) {
      const id = (emptyPhase ?? emptyStep).id;
      setError(`请填写${emptyPhase ? "阶段" : "小阶段"} ${id} 的名称。`);
      setModelSection("logic");
      inspectObject({ kind: emptyPhase ? "flow-phase" : "flow", id });
      return;
    }
    const emptyRole = modelDraft.workflow?.roles.find((role) => !role.name.trim());
    if (emptyRole) {
      setError(`请填写流程岗位 ${emptyRole.id} 的名称。`);
      setModelSection("logic");
      inspectObject({ kind: "flow-role", id: emptyRole.id });
      return;
    }
    const invalid = modelDraft.management_roles.find(managementIssue);
    if (invalid) {
      setError(`${invalid.name || invalid.id} · ${managementIssue(invalid)}`);
      setModelSection("logic");
      inspectObject({ kind: "management", id: invalid.id, label: invalid.name || invalid.id });
      return;
    }
    draftRevision.current += 1;
    setSaving(true);
    setError("");
    try {
      const applied = await api.updateAirportModel(tokens.model_development, modelDraft, draftBase);
      setScenario(applied.scenario);
      setModelRevision(applied.revision);
      setModelDraft(null);
    } catch (failure) {
      setError(`模型应用失败：${failure.message}`);
      if (failure.status === 409) await syncWorkspace("airport_model_applied", {});
    } finally {
      setSaving(false);
    }
  }

  async function simulate() {
    if (!canConfigureRun || !scenario || running || saving) return;
    if (!Number.isInteger(experiment.random_seed) || !Number.isInteger(experiment.sample_count)) {
      setError("请填写随机种子和样本数量。");
      return;
    }
    setRunning(true);
    setError("");
    try {
      const run = await api.runAirportBatch(tokens.experiment_analysis, experiment);
      addRun(run);
      selectRun(run.id);
    } catch (failure) {
      setError(`仿真运行失败：${failure.message}`);
    } finally {
      setRunning(false);
    }
  }

  async function deleteRun(id, label) {
    if (deletingRun || !window.confirm(`删除${label}及其样本回放？`)) return;
    setDeletingRun(id);
    setError("");
    try {
      await api.deleteAirportHistory(tokens.experiment_analysis, id);
      removeRun(id);
    } catch (failure) {
      setError(`实验记录删除失败：${failure.message}`);
    } finally {
      setDeletingRun(null);
    }
  }

  function removeRun(id) {
    pendingToolBatches.current.delete(id);
    if (selectedRun.current === id) selectRun(null);
    setHistory((previous) => previous.filter((entry) => entry.id !== id));
  }

  function addRun(run) {
    setHistory((previous) => previous.some((entry) => entry.id === run.id)
      ? previous : [...previous, run].sort(compareHistory));
  }

  async function syncWorkspace(kind, data) {
    try {
      switch (kind) {
        case "airport_model_applied": {
          const version = ++latestModelRefresh.current;
          const workspace = await api.restoreAirportWorkspace(tokens.model_development);
          if (version !== latestModelRefresh.current) return;
          draftRevision.current += 1;
          setScenario(workspace.scenario);
          setModelRevision(workspace.model_revision);
          if (!modelDraft) setInspected(null);
          break;
        }
        case "airport_experiment_configured":
          setExperiment(data);
          break;
        case "airport_batch_completed": {
          latestToolBatch.current = data.id;
          pendingToolBatches.current.add(data.id);
          try {
            const run = await api.getAirportBatch(tokens.experiment_analysis, data.id);
            if (pendingToolBatches.current.has(run.id)) {
              addRun(run);
              if (latestToolBatch.current === run.id) selectRun(run.id);
            }
          } catch (failure) {
            if (pendingToolBatches.current.has(data.id)) throw failure;
          } finally {
            pendingToolBatches.current.delete(data.id);
          }
          break;
        }
        case "airport_run_deleted":
          removeRun(data.id);
          break;
      }
    } catch (failure) {
      setError(`助手操作已完成，工作区刷新失败：${failure.message}`);
    }
  }

  function selectEvent(event, step) {
    const roleIds = event.data.role_ids;
    const keepFilter = selected?.filter && (selected.step === step || roleIds?.some((id) => managementStep(id) === selected.step));
    setSelected(keepFilter ? { ...selected, seq: event.seq } : { seq: event.seq, step, roleIds });
    setPlaybackTime(event.time);
    setPlaying(false);
  }

  function inspectObject(object) {
    if (!document.activeElement?.closest(".airport-object-inspector")) inspectedTrigger.current = document.activeElement;
    setInspected(object);
  }

  async function editStage(edit) {
    const revision = draftRevision.current;
    const workflow = await api.previewAirportStage(tokens.model_development, model.workflow, edit);
    if (revision !== draftRevision.current) throw new Error("草稿已更新，请重新确认阶段调整。");
    changeModel({ ...model, workflow });
    if (edit.action.startsWith("delete_")) {
      closeInspector();
    } else if (edit.action.startsWith("add_") || edit.action === "restore_step") {
      setInspected({ kind: edit.action === "add_phase" ? "flow-phase" : "flow", id: edit.id });
    }
  }

  function addManagementRole() {
    const role = newManagementRole(model.management_roles);
    changeModel({ ...model, management_roles: [...model.management_roles, role] });
    inspectObject({ kind: "management", id: role.id, label: role.id });
  }

  function addWorkflowRole() {
    const { workflow } = model;
    let index = workflow.roles.length + 1;
    let id;
    do { id = "R" + String(index++).padStart(2, "0"); } while (workflow.roles.some((role) => role.id === id));
    const role = { id, name: `新岗位 ${id}`, responsibility: "", activities: {} };
    changeModel({ ...model, workflow: { ...workflow, roles: [...workflow.roles, role] } });
    inspectObject({ kind: "flow-role", id });
  }

  function closeInspector() {
    setInspected(null);
    inspectedTrigger.current?.focus();
  }

  async function fillObject(object, instruction) {
    const revision = draftRevision.current;
    const parameters = objectParameters(model, object);
    const role = object.kind === "flow-duty" && model.workflow.roles.find((item) => item.id === object.roleId);
    const target = role ? `${object.label} · ${role.name}` : parameters.name || object.label || object.id;
    const prompt = [
      `为对象 ${object.kind} / ${object.id} 拟定参数草稿。`,
      ...(role ? [`小阶段和岗位为 ${target}（${role.id}），岗位总体职责为「${role.responsibility}」。只填写该岗位在此小阶段的 action 文字，清空用空字符串。`] : []),
      ...(object.kind === "flow" ? [`block_role 仅控制流程块显示位置，可选岗位为 ${JSON.stringify(model.workflow.roles.map(({ id, name }) => [id, name]))}，自动定位填 null。`] : []),
      ...(object.kind === "flow-role" ? ["name 是流程岗位名称，responsibility 是跨小阶段的总体职责。"] : []),
      `根据以下当前参数和用户要求工作：${JSON.stringify(parameters)}`,
      "返回恰好一个 JSON 代码块，内容为仅包含要修改字段的 JSON 对象。保留字段名和类型，不修改其他对象。值必须满足机场模型的约束。",
      `用户要求：${instruction}`,
    ].join("\n");
    const answer = await modelAgent.current.requestFill(prompt, `填写 ${target} 的参数：${instruction}`);
    const block = answer.match(/```json\s*([\s\S]*?)```/i)?.[1] ?? answer.trim();
    let changes;
    try {
      changes = JSON.parse(block);
    } catch {
      throw new Error("助手未返回有效的参数 JSON，请补充要求后重试。");
    }
    if (!changes || Array.isArray(changes) || typeof changes !== "object"
        || !Object.keys(changes).length
        || Object.keys(changes).some((key) => !Object.hasOwn(parameters, key))) {
      throw new Error("助手返回的字段不属于当前对象。");
    }
    const { end, fault, ...updated } = updateObject(model, object, { ...parameters, ...changes });
    const validated = await api.validateAirportModel(tokens.model_development, updated);
    if (draftRevision.current !== revision) throw new Error("模型草稿已变化，请重新请求填参。");
    draftRevision.current += 1;
    if (!modelDraft) setDraftBase(modelRevision);
    setModelDraft(validated);
  }

  const editProps = { scenario: model, editable: !running && !saving && !draftStale, onChange: changeModel, onSelect: inspectObject };

  return (
    <main className="airport-page">
      <div className="airport-content">
        <div className="airport-workspace">
          <aside className="airport-agent-rail" aria-label="建模助手">
            <header className="identity airport-identity">
              <div className="logo" aria-hidden="true">AM</div>
              <h1>机场建模助手</h1>
            </header>
            <div hidden={!canEditModel}>
              <AirportAgent ref={modelAgent} role="model_development" token={tokens?.model_development} phasesOnTop={phasesOnTop} onWorkspaceChange={syncWorkspace} />
            </div>
            <div hidden={!canConfigureRun}>
              <AirportAgent role="experiment_analysis" token={tokens?.experiment_analysis} phasesOnTop={phasesOnTop}
                runId={runId} sampleIndex={sampleMatches ? sampleIndex : null} hasReplay={Boolean(result)} onWorkspaceChange={syncWorkspace} />
            </div>
          </aside>
          <section className="airport-view-main" aria-label="机场模型工作区">
            <div className="airport-view-toolbar">
              {navigation}
              {projectControls(Boolean(modelDraft || saving || running || deletingRun))}
              {modelDraft && <button type="button" disabled={saving} className="button compact" onClick={discardDraft}>放弃草稿</button>}
              {canEditModel && modelDraft && !draftStale && (
                <button className="button primary compact" type="button" onClick={saveModel} disabled={saving || running}>
                  {saving ? "正在应用…" : "应用模型"}
                </button>
              )}
            </div>
            <div className="airport-view-body">
              {loadError && <p className="airport-error airport-page-error" role="alert">工作区加载失败：{loadError}</p>}
              {error && <p className="airport-error airport-page-error" role="alert">{error}</p>}
              {canEditModel && draftStale && <p className="airport-error airport-page-error" role="alert">已应用模型发生更新。放弃旧草稿后可继续编辑最新模型。</p>}
              {canEditModel && model && (
                <div className="airport-model-main" role="tabpanel" id="airport-view-panel" aria-labelledby="airport-tab-model">
                  <ObjectTabs prefix="model" selected={modelSection} onSelect={(id) => { setInspected(null); setModelSection(id); }} />
                  <div role="tabpanel" id="airport-model-objects" aria-labelledby={`airport-model-${modelSection}`} tabIndex={0}>
                    {modelSection === "logic" && <LogicView {...editProps} {...flowLayout} inspected={logicStep(inspected)}
                      selectedRole={inspected?.kind === "flow-role" ? inspected.id : inspected?.roleId}
                      selectedPhase={inspected?.kind === "flow-phase" ? inspected.id : undefined}
                      onAdd={addManagementRole} onAddRole={addWorkflowRole} />}
                    {modelSection === "tasks" && <MissionPlanning {...editProps} />}
                    {["aircraft", "support", "jobs"].includes(modelSection) && <ModelObjects section={modelSection} {...editProps} />}
                  </div>
                  {inspected && (
                    <ObjectInspector key={JSON.stringify([inspected.kind, inspected.id, inspected.roleId, inspected.phase, inspected.position])} object={inspected} scenario={model}
                      disabled={saving || running || draftStale} onChange={changeModel} onClose={closeInspector} onFill={fillObject}
                      onStage={editStage} onSelect={inspectObject} phasesOnTop={phasesOnTop}
                      onApply={modelDraft && !draftStale ? saveModel : null} />
                  )}
                </div>
              )}

              {canConfigureRun && scenario && (
                <div className="airport-simulation-layout" role="tabpanel" id="airport-view-panel" aria-labelledby="airport-tab-simulation">
                  <AirportProperties settings={experiment} disabled={running || saving} running={running}
                    onChange={setExperiment} onRun={simulate} />
                  {modelDraft && <p className="airport-no-run">有未应用的模型变更。本次仿真使用已应用的模型。</p>}
                  <RunHistory history={history} selectedId={runId} deletingId={deletingRun} onSelect={selectRun} onDelete={deleteRun} />
                  {isBatch && <BatchStatistics run={activeRun} />}
                  {activeRun?.result && <LegacyRunStatistics result={activeRun.result} />}
                  {isBatch && Boolean(activeRun.samples.length) && (
                    <SampleList samples={activeRun.samples} selected={sampleIndex} onSelect={selectSample} />
                  )}
                  {isBatch && !activeRun.settings.record_replay && <p className="airport-no-run">本次推演未记录回放。</p>}
                  {sampleIndex && !result && !sampleError && <p className="airport-no-run" role="status">正在加载样本回放…</p>}
                  {sampleError && <p className="airport-error airport-page-error" role="alert">样本加载失败：{sampleError}</p>}
                  {result && snapshot && (
                    <>
                      <section className="airport-playback" aria-label="仿真时间回放">
                        <div className="playback-clock"><strong>{formatMinutes(playbackTime)}</strong><span>分</span><i>/</i><span>{formatMinutes(result.end)} 分</span></div>
                        <button className="button compact" type="button" onClick={() => {
                          if (playbackTime >= result.end) setPlaybackTime(0);
                          setPlaying((value) => !value);
                        }}>{playing ? "暂停回放" : "播放回放"}</button>
                        <input aria-label="仿真时间" type="range" min="0" max={result.end} step="any" value={playbackTime}
                          onChange={(event) => { setPlaying(false); setSelected(null); setPlaybackTime(event.target.valueAsNumber); }} />
                        <span className="playback-end">回放时刻</span>
                      </section>
                      <ObjectTabs prefix="replay" selected={replaySection} onSelect={setReplaySection} />
                      <div role="tabpanel" id="airport-replay-objects" aria-labelledby={`airport-replay-${replaySection}`} tabIndex={0}>
                        {replaySection === "logic" ? (
                          <LogicView {...flowLayout} scenario={activeRun.scenario} inspected={selected?.step} activeRoleIds={selected?.roleIds} snapshot={snapshot}
                            taskId={traceTask} onTask={(id) => { setTraceTask(id); setSelected(null); }}
                            onSelect={(object) => {
                              const step = logicStep(object);
                              setSelected((previous) => previous?.filter && previous.step === step ? null : { step, filter: true });
                            }} />
                        ) : <ReplayEntities section={replaySection} scenario={activeRun.scenario} snapshot={snapshot} />}
                      </div>
                      <section className="airport-trace" aria-label="运行事件">
                        <header className="airport-trace-heading">
                          <h2>运行事件</h2>
                          {replaySection === "logic" && selected?.filter && (
                            <button className="button compact" type="button" onClick={() => setSelected(null)}>显示全部事件</button>
                          )}
                        </header>
                        <EventList flow={activeRun.scenario.workflow} taskId={replaySection === "logic" ? traceTask : ""} events={result.events} managementRoles={activeRun.scenario.management_roles}
                          selected={selected} onSelect={selectEvent} playbackTime={playbackTime}
                          stepFilter={replaySection === "logic" && selected?.filter ? selected.step : null} isBatch={isBatch} />
                      </section>
                    </>
                  )}
                </div>
              )}
            </div>
          </section>
        </div>
      </div>
    </main>
  );
}

const runDate = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
});
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });

function RunHistory({ history, selectedId, deletingId, onSelect, onDelete }) {
  return (
    <section className="airport-planning airport-run-history" aria-labelledby="airport-run-history-title">
      <div className="airport-planning-heading">
        <h2 id="airport-run-history-title">实验历史</h2>
        <span>{history.length} 次运行</span>
      </div>
      {history.length ? <ol className="airport-object-list" reversed>
        {history.map((run, index) => {
          const label = `实验 ${index + 1}`;
          return <li key={run.id}>
            <button type="button" className="airport-object-button" aria-pressed={selectedId === run.id}
              onClick={() => onSelect(run.id)}>{label}</button>
            <span>{runDate.format(new Date(run.created_at))} · {run.settings
              ? `${run.settings.sample_count} 个样本 · 种子 ${run.settings.random_seed}`
              : `${formatMinutes(run.result.end)} 分 · 旧版记录`}</span>
            <button type="button" className="button compact airport-delete-run" disabled={Boolean(deletingId)}
              onClick={() => onDelete(run.id, label)} aria-label={`删除${label}`}>
              {deletingId === run.id ? "删除中…" : "删除"}
            </button>
          </li>;
        }).reverse()}
      </ol> : <p className="airport-no-run">本工作区还没有实验记录。</p>}
    </section>
  );
}

const metrics = [
  ["availability", "使用可用度", "percent", "未因故障停用的飞机分钟占全部飞机分钟的比例，含在飞时段。"],
  ["sorties_per_aircraft_day", "出动架次率", " 架次/架·天", "实际出动架次除以机群规模及任务派生时段的天数。"],
  ["sortie_fulfillment", "出动满足率", "percent", "实际出动架次占计划架次的比例。"],
  ["re_sortie_preparation_minutes", "再次出动准备时间", " 分", "再次派飞前从申请保障到完成的平均时间，包含等待。"],
  ["personnel_satisfaction", "保障人员满足率", "percent", "作业开工时满足的人员数量占总需求量的比例。"],
  ["personnel_utilization", "保障人员利用率", "percent", "人员占用时间占可用人员总时间的比例。"],
  ["resource_satisfaction", "保障资源满足率", "percent", "作业开工时满足的设备数量占总需求量的比例。"],
  ["resource_utilization", "保障资源利用率", "percent", "设备占用时间占设备总容量时间的比例。"],
];

function BatchStatistics({ run }) {
  return (
    <section className="airport-planning" aria-labelledby="airport-statistics-title">
      <div className="airport-planning-heading">
        <h2 id="airport-statistics-title">结果指标</h2>
        <span>{run.settings.sample_count} 个样本 · 每样本 {formatMinutes(run.scenario.end)} 分</span>
      </div>
      <dl className="airport-run-metrics">
        {metrics.map(([key, label, unit, definition]) => {
          const value = run.metrics[key];
          return <div key={key} title={definition}><dt>{label}</dt><dd>{value == null ? "—" : unit === "percent"
            ? percent.format(value) : `${formatMinutes(value)}${unit}`}</dd></div>;
        })}
      </dl>
    </section>
  );
}

function LegacyRunStatistics({ result }) {
  const tasks = Object.values(result.tasks);
  const completed = tasks.filter((state) => state === "completed").length;
  const expired = tasks.filter((state) => state === "expired").length;
  let sorties = 0;
  let occupied = 0;
  let started = null;
  for (const event of result.events) {
    if (event.event_type === "task_dispatched") sorties += event.data.aircraft_ids?.length ?? 1;
    if (event.event_type === "crew_started") started = event.time;
    if (event.event_type === "crew_released" && started !== null) {
      occupied += event.time - started;
      started = null;
    }
  }
  if (started !== null) occupied += result.end - started;
  return (
    <section className="airport-planning" aria-labelledby="airport-statistics-title">
      <div className="airport-planning-heading"><h2 id="airport-statistics-title">结果指标</h2><span>旧版记录</span></div>
      <dl className="airport-run-metrics">
        <div><dt>任务完成</dt><dd>{completed} / {tasks.length}</dd></div>
        <div><dt>任务超期</dt><dd>{expired} 项</dd></div>
        <div><dt>累计出动</dt><dd>{sorties} 架次</dd></div>
        <div><dt>班组占用</dt><dd>{formatMinutes(occupied)} 分</dd></div>
        <div><dt>运行事件</dt><dd>{result.events.length} 条</dd></div>
      </dl>
    </section>
  );
}

function SampleList({ samples, selected, onSelect }) {
  return (
    <section className="airport-planning airport-samples" aria-labelledby="airport-samples-title">
      <div className="airport-planning-heading">
        <h2 id="airport-samples-title">回放样本</h2>
        <span>{selected ? `已选择样本 ${selected}` : `选择样本以查看回放 · 共 ${samples.length} 个`}</span>
      </div>
      <ol className="airport-sample-list">
        {samples.map(({ index, seed }) => (
          <li key={index}>
            <button type="button" aria-pressed={index === selected} onClick={() => onSelect(index)}>
              样本 {index}<small>种子 {seed}</small>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}

function EventList({ events, managementRoles, selected, onSelect, playbackTime, stepFilter, isBatch, flow, taskId }) {
  const nodes = new Map(flow?.nodes?.map((node) => [node.id, node]));
  const owners = flow ? operationOwners(flow) : new Map();
  const edges = new Map(flow?.edges?.map((edge) => [edge.id, edge]));
  const shown = events.filter((event) => {
    if (!eventForTask(event, taskId)) return false;
    if (!stepFilter || event.node_id === stepFilter) return true;
    if (event.node_id && !stepFilter.startsWith("management:")) return false;
    if (event.event_type === "management_decision") return event.data.role_ids.some((id) => managementStep(id) === stepFilter);
    return isBatch
      ? event.data.block_entries?.includes(stepFilter) || event.data.block_exits?.includes(stepFilter)
        || (Object.hasOwn(postflightWork, event.data.job_kind) && detailsFor(event)[1] === stepFilter)
      : detailsFor(event)[1] === stepFilter;
  });
  if (!shown.length) return <p className="event-empty">没有记录到相关运行事件。</p>;
  return (
    <ol className="airport-events" aria-label="按仿真时间排序的事件">
      {shown.map((event) => {
        const node = nodes.get(event.node_id);
        const edge = edges.get(event.data.edge_id);
        const [action, legacyStep] = detailsFor(event);
        const step = event.node_id ?? legacyStep;
        const from = edge && (owners.get(edge.source) ?? edge.source);
        const operation = event.data.operation_id && node.operations.find((op) => op.id === event.data.operation_id);
        const label = edge ? `${from === step ? "" : from + " → "}${step} · ${node.name}` :
          event.event_type === "workflow_review" ? node.name : action;
        const summary = event.event_type === "workflow_review"
          ? [...Object.entries(event.data.results).map(([id, state]) =>
            `${id} ${({ completed: "完成", interrupted: "中断", expired: "超期" })[state] ?? state}`),
            `未恢复飞机 ${event.data.unfinished.join("、") || "无"}`].join(" · ")
          : describeEvent(event, managementRoles);
        const details = [operation && `承接 ${operation.id} ${operation.name}`, edge?.label || roles[event.data.actor], summary, event.data.job_id,
          edge && event.data.minutes > 0 && `${event.data.minutes} 分钟`].filter(Boolean).join(" · ");
        return <li key={event.seq}><button type="button" className="airport-event" aria-pressed={selected?.seq === event.seq}
          data-future={event.time > playbackTime} onClick={() => onSelect(event, step)}>
          <time dateTime={`PT${event.time}M`}>{formatMinutes(event.time)} 分</time>
          <span className="airport-event-info"><strong>{label}</strong><span>{details}</span></span>
        </button></li>;
      })}
    </ol>
  );
}
