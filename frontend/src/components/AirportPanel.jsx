import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import AirportAgent from "./AirportAgent";
import AirportProperties from "./AirportProperties";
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
  [609, "故障与预防性维修", true],
];

const steps = [
  ["arrival", 0, 96, "输入任务数据", "校验后进入待分配队列"],
  ["assign", 1, 96, "有合格飞机？", "健康、能力、可用时段"],
  ["fleet", 2, 96, "飞机状态", "健康、占用与维修余量"],
  ["wait-aircraft", 0, 162, "等待可用飞机", "机群状态变化后重算"],
  ["lock", 2, 162, "锁定飞机", "绑定飞机与指定任务"],
  ["requirements", 0, 254, "任务保障要求", "工序、用时与资源"],
  ["aircraft-requirements", 2, 254, "飞机任务要求", "能力、构型与时间窗"],
  ["crew-state", 4, 254, "当前作业状态", "人员与设备占用"],
  ["plan", 3, 318, "编排保障计划", "工序和资源时窗可行？"],
  ["wait-crew", 3, 390, "等待班组", "资源释放后重新评估"],
  ["work", 4, 390, "按计划作业", "人员与设备依序执行"],
  ["feedback", 4, 482, "回传作业结果", "更新作业与班组状态"],
  ["ready", 3, 482, "确认保障齐套", "齐套后通知任务控制员"],
  ["dispatch", 1, 482, "复核派飞条件", "飞机健康、保障及时窗"],
  ["flight", 2, 553, "执行飞机任务", "结束后释放飞机"],
  ["outcome", 0, 553, "回写任务结果", "完成、超期或中断"],
  ["fault", 2, 646, "发生故障或维修到期", "停止分配与派飞"],
  ["status", 0, 715, "更新任务状态", "待分配、超期或中断"],
  ["reassign", 1, 715, "调整受影响任务", "解除绑定并重新分配"],
  ["unavailable", 2, 715, "移出可用机群", "可移交时转入维修"],
  ["repair-plan", 3, 715, "调整保障与排维修", "撤销未执行预约"],
  ["repair", 4, 715, "执行维修与验收", "验收未通过则继续维修"],
  ["wake", 1, 785, "唤醒待分配任务", "按新机群状态重算"],
  ["restore", 2, 785, "验收后恢复可用", "更新健康状态与计量"],
];

const arrows = [
  ["M164 119H196"], ["M376 119H344", true],
  ["M270 142V185H164"], ["M270 185H376"], ["M524 185H630V318"],
  ["M90 300V351H556", true], ["M450 300V332H556", true],
  ["M810 300V340H704", true],
  ["M630 364V390"], ["M704 355H810V390"], ["M810 436V482"],
  ["M736 505H704"], ["M556 505H344"],
  ["M270 528V570H376"], ["M376 589H164"],
  ["M450 692V715"], ["M376 738H344"], ["M196 738H164"],
  ["M524 738H556"], ["M704 738H736"],
  ["M810 761V808H524"], ["M376 808H344"],
];

const arrowLabels = [
  [224, 177, "否"], [322, 177, "是"], [613, 381, "等待"],
  [757, 347, "下发计划"], [450, 497, "保障齐套"], [324, 562, "通过"],
  [270, 582, "任务结果"], [658, 798, "验收合格"],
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
  waiting_for_crew: ["等待班组", "wait-crew"],
  fault_detected: ["发现派飞前故障", "fault"],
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
};

function detailsFor(event) {
  const { event_type: type, data } = event;
  const [label, step] = eventSteps[type] || [type, null];
  if (type === "crew_started" && data.job_kind === "maintenance") return ["班组开始维修", "repair"];
  if (type === "crew_released" && data.job_kind === "maintenance") return [label, "repair"];
  if (type === "aircraft_available" && data.reason === "task_completed") return ["任务结束，飞机可用", "fleet"];
  if (type === "aircraft_unbound" && data.reason === "task_completed") return [label, "flight"];
  if (type === "aircraft_assigned" && data.attempt > 1) return ["换机并锁定", step];
  return [label, step];
}

function describeEvent(event) {
  const { data, entity_id: entityId } = event;
  const values = [...new Set([entityId, data.aircraft_id, data.task_id].filter(Boolean))];
  if (data.waited > 0) values.push(`已等 ${data.waited} 分钟`);
  if (["support_plan_created", "maintenance_planned", "crew_plan_adjusted"].includes(event.event_type)) {
    values.push(`预约 ${data.planned_start}–${data.planned_end} 分钟`);
  }
  return values.join(" · ");
}

function Diagram({ activeStep }) {
  return (
    <svg className="airport-diagram" viewBox="0 0 900 844" role="img" aria-labelledby="airport-chart-title airport-chart-desc">
      <title id="airport-chart-title">机场运营五泳道业务流程</title>
      <desc id="airport-chart-desc">
        任务信息表接收任务。任务控制员选用健康可用飞机，保障控制员依据任务和资源状态排程，保障系统执行并回传。
        飞机通过放行复核后执行任务。故障或预防性维修到期时退出可用机群，验收后恢复。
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
            <rect className={agent ? "airport-lane-agent" : "airport-lane"} x={laneX} width="180" height="844" />
            <rect className={agent ? "airport-lane-head is-agent" : "airport-lane-head"} x={laneX} width="180" height="49" />
            {index > 0 && <path className="airport-lane-rule" d={`M${laneX} 0V844`} />}
            <text className="airport-lane-label" x={center} y={subtitle ? 22 : 30}>{name}</text>
            {subtitle && <text className="airport-svg-sub" x={center} y="39">{subtitle}</text>}
          </g>
        );
      })}
      {phases.map(([y, label, maintenance]) => (
        <g key={label} className={maintenance ? "airport-phase is-maintenance" : "airport-phase"}>
          <rect y={y} width="900" height="25" />
          <text x="16" y={y + 17}>{label}</text>
          {maintenance && <text className="airport-phase-note" x="883" y={y + 17}>任一阶段触发</text>}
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
        const active = activeStep === id;
        const style = y >= 646 ? " is-maintenance" : lane === 1 || lane === 3 ? " is-agent" : "";
        return (
          <g key={id} id={`airport-step-${id}`} className={`airport-step${style}${active ? " is-active" : ""}`}>
            <rect x={x - 74} y={y} width="148" height="46" rx="7" />
            <text x={x} y={y + 20}>{label}</text>
            <text className="airport-svg-sub" x={x} y={y + 36}>{detail}</text>
          </g>
        );
      })}
    </svg>
  );
}

export default function AirportPanel({ activeView, navigation }) {
  const [scenario, setScenario] = useState(null);
  const [tokens, setTokens] = useState(null);
  const [modelDraft, setModelDraft] = useState(null);
  const [experimentDraft, setExperimentDraft] = useState(null);
  const [saving, setSaving] = useState(false);
  const workspaceRequest = useRef(null);
  const [loadError, setLoadError] = useState("");
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(null);
  const [playbackTime, setPlaybackTime] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [assistantRole, setAssistantRole] = useState("model_development");
  const canEditModel = assistantRole === "model_development";
  const canConfigureRun = assistantRole === "experiment_analysis";

  useEffect(() => {
    let current = true;
    workspaceRequest.current ??= api.createAirportWorkspace();
    workspaceRequest.current.then((workspace) => {
      if (current) {
        setTokens(workspace.tokens);
        setScenario(workspace.scenario);
      }
    }).catch((failure) => {
      if (current) setLoadError(failure.message);
    });
    return () => { current = false; };
  }, []);

  useEffect(() => {
    if (!playing || !result || !scenario) return undefined;
    const timer = window.setInterval(() => {
      setPlaybackTime((time) => Math.min(scenario.end, time + 1));
    }, 550);
    return () => window.clearInterval(timer);
  }, [playing, result, scenario]);

  useEffect(() => {
    if (playing && scenario && playbackTime >= scenario.end) setPlaying(false);
  }, [playing, playbackTime, scenario]);

  function clearPlayback() {
    setSelected(null);
    setPlaybackTime(0);
    setPlaying(false);
  }

  function changeScenario(next) {
    const { end, fault, ...model } = next;
    if (canEditModel) setModelDraft(model);
    if (canConfigureRun) setExperimentDraft({ end, fault });
    setError("");
  }

  async function saveModel() {
    if (!canEditModel || !modelDraft || saving || running) return;
    setSaving(true);
    setError("");
    try {
      const model = await api.updateAirportModel(tokens.model_development, modelDraft);
      setScenario((previous) => ({ ...previous, ...model }));
      setModelDraft(null);
      setResult(null);
      clearPlayback();
    } catch (failure) {
      setError(`模型应用失败：${failure.message}`);
    } finally {
      setSaving(false);
    }
  }

  async function simulate() {
    if (!canConfigureRun || !scenario || running || saving) return;
    const experiment = experimentDraft ?? { end: scenario.end, fault: scenario.fault };
    setRunning(true);
    setError("");
    try {
      const run = await api.simulateAirport(tokens.experiment_analysis, experiment);
      setScenario((previous) => ({ ...previous, ...experiment }));
      setExperimentDraft(null);
      setResult(run);
      clearPlayback();
    } catch (failure) {
      setError(`仿真运行失败：${failure.message}`);
    } finally {
      setRunning(false);
    }
  }

  function selectEvent(event, step) {
    setSelected({ seq: event.seq, step });
    setPlaybackTime(event.time);
    setPlaying(false);
    if (step) {
      document.getElementById(`airport-step-${step}`)?.scrollIntoView({
        block: "nearest",
        inline: "nearest",
      });
    }
  }

  const completed = result ? Object.values(result.tasks).filter((state) => state === "completed").length : 0;
  const snapshot = scenario ? airportSnapshot(scenario, result, playbackTime) : null;
  const settings = scenario && {
    ...scenario,
    ...(canEditModel ? modelDraft : experimentDraft),
  };

  return (
    <main className="airport-page">
      <div className="airport-content">
        <div className="airport-workspace">
          <aside className="airport-agent-rail" aria-label="建模助手">
            <header className="identity airport-identity">
              <div className="logo" aria-hidden="true">AM</div>
              <h1>机场建模助手</h1>
            </header>
            <div className="assistant-mode-picker" role="group" aria-label="选择助手身份">
              <button type="button" aria-pressed={canEditModel} onClick={() => setAssistantRole("model_development")}>
                模型开发
              </button>
              <button type="button" aria-pressed={canConfigureRun} onClick={() => setAssistantRole("experiment_analysis")}>
                实验分析
              </button>
            </div>
            <p className="assistant-permission-copy">{canEditModel ? "可编辑模型参数 · 仿真由实验分析助手运行" : "模型只读 · 可配置运行条件并执行仿真"}</p>
            <div hidden={assistantRole !== "model_development"}>
              <AirportAgent role="model_development" token={tokens?.model_development} hasTrace={result !== null} />
            </div>
            <div hidden={assistantRole !== "experiment_analysis"}>
              <AirportAgent role="experiment_analysis" token={tokens?.experiment_analysis} hasTrace={result !== null} />
            </div>
          </aside>
          <section className="airport-view-main" aria-label="机场模型工作区">
            <div className="airport-view-toolbar">
              {navigation}
              {canEditModel && modelDraft && (
                <button className="button primary compact" type="button" onClick={saveModel} disabled={saving || running}>
                  {saving ? "正在应用…" : "应用模型"}
                </button>
              )}
              {canConfigureRun && (
                <button className="button primary compact" type="button" onClick={simulate} disabled={running || saving || !scenario}>
                  {running ? "正在运行…" : result ? "重新运行仿真" : "运行仿真"}
                </button>
              )}
            </div>
            <div className="airport-view-body">
              {loadError && <p className="airport-error airport-page-error" role="alert">模型参数加载失败：{loadError}</p>}
              {error && <p className="airport-error airport-page-error" role="alert">{error}</p>}
              {scenario && result && (
                <section className="airport-playback" aria-label="仿真时间回放">
                  <div className="playback-clock"><strong>{playbackTime}</strong><span>分</span><i>/</i><span>{scenario.end} 分</span></div>
                  <button className="button compact" type="button" onClick={() => {
                    if (playbackTime >= scenario.end) setPlaybackTime(0);
                    setPlaying((value) => !value);
                  }}>{playing ? "暂停回放" : "播放回放"}</button>
                  <input
                    aria-label="仿真时间"
                    type="range"
                    min="0"
                    max={scenario.end}
                    step="1"
                    value={playbackTime}
                    onChange={(event) => { setPlaying(false); setPlaybackTime(Number(event.target.value)); }}
                  />
                  <span className="playback-end">{result.events.length} 条运行事件</span>
                </section>
              )}
              {activeView === "logic" && (
                <div className="airport-grid airport-logic-grid" role="tabpanel" id="airport-view-panel" aria-labelledby="airport-tab-logic">
                  <section className="airport-graph" aria-label="机场运营业务流程">
                    <div className="airport-legend">
                      <span><i aria-hidden="true" />流程与事件</span>
                      <span><i className="is-data" aria-hidden="true" />决策数据</span>
                      <span className="logic-status">{result ? `回放至 ${playbackTime} 分` : "逻辑结构"}</span>
                    </div>
                    <div className="airport-diagram-scroll" role="region" aria-label="可横向滚动的五泳道图" tabIndex={0}>
                      <Diagram activeStep={selected?.step} />
                    </div>
                  </section>
                  <aside className="airport-sidebar" aria-label="模型参数与仿真事件">
                    <AirportProperties scenario={settings} onChange={changeScenario} disabled={running || saving} canEditModel={canEditModel} canConfigureRun={canConfigureRun} />
                    <section className="airport-trace" aria-labelledby="airport-trace-heading" aria-busy={running}>
                      <header className="airport-trace-heading">
                        <h2 id="airport-trace-heading">运行事件</h2>
                        <p role="status">{result ? `${completed}/${Object.keys(result.tasks).length} 项任务完成 · ${result.events.length} 条事件` : "运行仿真后查看事件"}</p>
                      </header>
                      <EventList result={result} selected={selected} onSelect={selectEvent} />
                    </section>
                  </aside>
                </div>
              )}

              {activeView === "fleet" && scenario && snapshot && (
                <section className="airport-fleet-view" role="tabpanel" id="airport-view-panel" aria-labelledby="airport-tab-fleet">
                  <div className="fleet-summary" aria-label="机群运行摘要">
                    <div><span>机群规模</span><strong>{scenario.aircraft.length}</strong><small>架</small></div>
                    <div><span>可用飞机</span><strong>{countAircraft(snapshot, "available")}</strong><small>架</small></div>
                    <div><span>执行任务</span><strong>{countAircraft(snapshot, "flying")}</strong><small>架</small></div>
                    <div><span>维修保障</span><strong>{countAircraft(snapshot, "maintenance")}</strong><small>架</small></div>
                    <div><span>任务完成</span><strong>{Object.values(snapshot.tasks).filter((state) => state === "completed").length}</strong><small>项</small></div>
                  </div>
                  <div className="fleet-section-heading"><h2>飞机实时状态</h2><span>{result ? `仿真时刻 ${playbackTime} / ${scenario.end} 分` : "运行仿真后显示状态变化"}</span></div>
                  <div className="fleet-aircraft-list">
                    {scenario.aircraft.map((aircraft) => {
                      const current = snapshot.aircraft[aircraft.id];
                      return (
                        <article className={`aircraft-row state-${current.state}`} key={aircraft.id}>
                          <div className="aircraft-mark" aria-hidden="true">{aircraft.id.slice(0, 2)}</div>
                          <div className="aircraft-main">
                            <div className="aircraft-title"><h3>{aircraft.id}</h3><span className={`status-tag state-${current.state}`}>{aircraftStateName(current.state)}</span></div>
                            <p>{current.taskId ? `关联任务 ${current.taskId}` : "当前无绑定任务"}</p>
                            <div className="capability-list">{Object.entries(aircraft.preparation_minutes).map(([capability, minutes]) => <span key={capability}>{capabilityName(capability)} <b>准备 {minutes} 分</b></span>)}</div>
                          </div>
                          <div className="aircraft-task"><span>任务状态</span><strong>{current.taskId ? taskStateName(snapshot.tasks[current.taskId]) : "待分配"}</strong></div>
                        </article>
                      );
                    })}
                  </div>
                  {result && <section className="fleet-task-table" aria-label="任务执行状态"><div className="fleet-section-heading"><h2>任务执行情况</h2><span>{Object.keys(snapshot.tasks).length} 项任务</span></div><div className="task-table-head"><span>任务</span><span>当前状态</span><span>所需能力</span><span>派飞窗口</span></div>{scenario.tasks.map((task) => <div className="task-table-row" key={task.id}><strong>{task.id}</strong><span>{taskStateName(snapshot.tasks[task.id])}</span><span>{capabilityName(task.capability)}</span><span>0–{task.dispatch_window_end} 分</span></div>)}</section>}
                </section>
              )}

              {activeView === "support" && scenario && snapshot && (
                <section className="airport-support-view" role="tabpanel" id="airport-view-panel" aria-labelledby="airport-tab-support">
                  <section className="crew-status-panel">
                    <div className="crew-panel-heading"><div><h2>保障班组</h2><p>当前模型配置的单班组资源</p></div><span className={`status-tag ${snapshot.crew ? "state-busy" : "state-available"}`}>{snapshot.crew ? "作业中" : "可用"}</span></div>
                    <div className="crew-resource-line"><strong>{scenario.crew_id}</strong><span>{snapshot.crew ? `${snapshot.crew.kind === "maintenance" ? "维修与验收" : "任务保障"} · ${snapshot.crew.taskId || snapshot.crew.aircraftId}` : "当前无占用作业"}</span></div>
                    {snapshot.crew && <div className="crew-progress"><div><span>作业进度</span><b>{Math.max(0, playbackTime - snapshot.crew.startedAt)} / {Math.max(1, snapshot.crew.endsAt - snapshot.crew.startedAt)} 分</b></div><span className="crew-progress-track"><i style={{ transform: `scaleX(${Math.min(1, Math.max(0, (playbackTime - snapshot.crew.startedAt) / Math.max(1, snapshot.crew.endsAt - snapshot.crew.startedAt)))})` }} /></span></div>}
                  </section>
                  <section className="support-worktypes"><div className="fleet-section-heading"><h2>保障作业类型</h2><span>模型定义的标准用时</span></div>{Object.entries(scenario.support_minutes).map(([name, minutes]) => <div className="support-worktype" key={name}><span className="support-worktype-icon" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span><div><strong>{supportName(name)}</strong><small>保障作业 · {scenario.crew_id}</small></div><b>{minutes} 分</b></div>)}</section>
                  <section className="support-queue"><div className="fleet-section-heading"><h2>作业排程</h2><span>{snapshot.queue.length} 项待处理</span></div>{snapshot.queue.length ? <ol>{snapshot.queue.map((job) => <li key={job.jobId}><span>{job.kind === "maintenance" ? "维修" : supportName(job.requirement || "任务保障")}</span><strong>{job.taskId || job.aircraftId}</strong><small>计划 {job.startAt}–{job.endsAt} 分</small></li>)}</ol> : <p className="support-empty">当前没有排队中的保障作业</p>}</section>
                  <section className="support-event-list"><div className="fleet-section-heading"><h2>保障事件</h2><span>{result ? `${snapshot.visibleEvents.length} 条 · 截至 ${playbackTime} 分` : "运行仿真后显示"}</span></div><EventList result={result ? { events: snapshot.visibleEvents.filter((event) => ["support_plan_created", "maintenance_planned", "waiting_for_crew", "crew_started", "repair_started", "repair_completed", "inspection_started", "inspection_passed", "support_completed", "crew_released", "crew_plan_adjusted", "support_plan_cancelled"].includes(event.event_type)) } : null} selected={selected} onSelect={selectEvent} /></section>
                </section>
              )}
            </div>
          </section>
        </div>
      </div>
    </main>
  );
}

function EventList({ result, selected, onSelect }) {
  if (!result) return <p className="event-empty">运行仿真后显示事件轨迹</p>;
  if (!result.events.length) return <p className="event-empty">当前时间之前没有事件</p>;
  return (
    <ol className="airport-events" aria-label="按仿真时间排序的事件">
      {result.events.map((event) => {
        const [label, step] = detailsFor(event);
        return <li key={event.seq}><button type="button" className="airport-event" aria-pressed={selected?.seq === event.seq} onClick={() => onSelect(event, step)}><time dateTime={`PT${event.time}M`}>{event.time} 分</time><span className="airport-event-info"><strong>{label}</strong><span>{roles[event.data.actor]} · {describeEvent(event)}</span></span></button></li>;
      })}
    </ol>
  );
}

function airportSnapshot(scenario, result, time) {
  const aircraft = Object.fromEntries(scenario.aircraft.map(({ id }) => [id, { state: "available", taskId: null }]));
  const tasks = Object.fromEntries(scenario.tasks.map(({ id }) => [id, "not_arrived"]));
  let crew = null;
  const jobs = new Map();
  const visibleEvents = (result?.events || []).filter((event) => event.time <= time);
  for (const event of visibleEvents) {
    const data = event.data || {};
    const id = event.entity_id;
    switch (event.event_type) {
      case "task_arrived": tasks[id] = "waiting_aircraft"; break;
      case "aircraft_assigned":
        tasks[id] = "assigned";
        aircraft[data.aircraft_id] = { state: "reserved", taskId: id };
        break;
      case "waiting_for_aircraft": tasks[id] = "waiting_aircraft"; break;
      case "fault_detected":
        aircraft[id] = { state: "maintenance_pending", taskId: data.task_id || null };
        break;
      case "aircraft_unbound":
        if (data.aircraft_id && aircraft[data.aircraft_id]?.state !== "maintenance_pending") aircraft[data.aircraft_id] = { ...aircraft[data.aircraft_id], state: "available", taskId: null };
        if (data.reason === "preflight_fault") tasks[id] = "waiting_aircraft";
        break;
      case "support_plan_created":
      case "maintenance_planned":
        jobs.set(data.job_id, { jobId: data.job_id, kind: data.job_kind, taskId: data.task_id, aircraftId: id, requirement: data.support_requirement, startAt: data.planned_start, endsAt: data.planned_end });
        break;
      case "crew_started":
        crew = { ...jobs.get(data.job_id), jobId: data.job_id, kind: data.job_kind, taskId: data.task_id, aircraftId: id, startedAt: event.time, endsAt: data.planned_end };
        break;
      case "repair_started": aircraft[id] = { state: "repairing", taskId: null }; break;
      case "inspection_started": aircraft[id] = { state: "inspecting", taskId: null }; break;
      case "crew_released": jobs.delete(data.job_id); crew = null; break;
      case "support_plan_cancelled":
      case "support_plan_invalidated": jobs.delete(data.job_id); break;
      case "crew_plan_adjusted": {
        const prior = jobs.get(data.job_id);
        if (prior) jobs.set(data.job_id, { ...prior, startAt: data.planned_start, endsAt: data.planned_end });
        break;
      }
      case "task_dispatched":
        tasks[id] = "flying";
        aircraft[data.aircraft_id] = { state: "flying", taskId: id };
        break;
      case "task_completed": tasks[id] = "completed"; break;
      case "task_expired": tasks[id] = "expired"; break;
      case "aircraft_available": aircraft[id] = { state: "available", taskId: null }; break;
      default: break;
    }
  }
  return { aircraft, tasks, crew, queue: [...jobs.values()].filter((job) => job.jobId !== crew?.jobId).sort((a, b) => a.startAt - b.startAt), visibleEvents };
}

function countAircraft(snapshot, state) {
  return Object.values(snapshot.aircraft).filter(({ state: value }) => state === "maintenance" ? ["maintenance_pending", "repairing", "inspecting"].includes(value) : value === state).length;
}

function aircraftStateName(state) {
  return ({ available: "可用", reserved: "已锁定", flying: "执行任务", maintenance_pending: "待维修", repairing: "维修中", inspecting: "验收中" })[state] || state;
}

function taskStateName(state) {
  return ({ not_arrived: "未到达", waiting_aircraft: "等待飞机", assigned: "已分配", flying: "执行中", completed: "已完成", expired: "已超期" })[state] || state;
}

function capabilityName(value) {
  return ({ patrol: "巡查", transport: "运输" })[value] || value;
}

function supportName(value) {
  return ({ patrol_preflight: "巡查任务保障", transport_preflight: "运输任务保障" })[value] || value.replaceAll("_", " ");
}
