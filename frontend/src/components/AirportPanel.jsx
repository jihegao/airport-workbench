import { useEffect, useState } from "react";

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

export default function AirportPanel({ hidden }) {
  const [scenario, setScenario] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(null);

  useEffect(() => {
    if (hidden || scenario) return;
    let current = true;
    setLoadError("");
    api.getAirportScenario().then((loaded) => {
      if (current) setScenario(loaded);
    }).catch((failure) => {
      if (current) setLoadError(failure.message);
    });
    return () => { current = false; };
  }, [hidden, scenario]);

  function changeScenario(next) {
    setScenario(next);
    setResult(null);
    setSelected(null);
    setError("");
  }

  async function simulate() {
    setRunning(true);
    setError("");
    try {
      setResult(await api.simulateAirport(scenario));
      setSelected(null);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setRunning(false);
    }
  }

  function selectEvent(event, step) {
    setSelected({ seq: event.seq, step });
    if (step) {
      document.getElementById(`airport-step-${step}`)?.scrollIntoView({
        block: "nearest",
        inline: "nearest",
      });
    }
  }

  const completed = result ? Object.values(result.tasks).filter((state) => state === "completed").length : 0;
  return (
    <main className="airport-page" hidden={hidden}>
      <div className="airport-content">
        <header className="airport-title">
          <h1>机场运营泳道图</h1>
          <button className="button primary" type="button" onClick={simulate} disabled={running || !scenario}>
            {running ? "运行中…" : "运行仿真"}
          </button>
        </header>
        <div className="airport-grid">
          <AirportAgent scenario={scenario} hasTrace={result !== null} />
          <section className="airport-graph" aria-label="机场运营业务流程">
            <div className="airport-legend">
              <span><i aria-hidden="true" />流程与事件</span>
              <span><i className="is-data" aria-hidden="true" />决策数据</span>
            </div>
            <div className="airport-diagram-scroll" role="region" aria-label="可横向滚动的五泳道图" tabIndex={0}>
              <Diagram activeStep={selected?.step} />
            </div>
          </section>
          <aside className="airport-sidebar" aria-label="机场属性与事件">
            <AirportProperties scenario={scenario} onChange={changeScenario} disabled={running} />
            <section className="airport-trace" aria-labelledby="airport-trace-heading" aria-busy={running}>
              <header className="airport-trace-heading">
                <h2 id="airport-trace-heading">事件轨迹</h2>
                <p role="status">
                  {result
                    ? `${completed}/${Object.keys(result.tasks).length} 项任务完成 · ${result.events.length} 条事件`
                    : "运行仿真后显示事件"}
                </p>
              </header>
              {loadError && <p className="airport-error" role="alert">参数加载失败。{loadError}</p>}
              {error && <p className="airport-error" role="alert">仿真运行失败。{error}</p>}
              {result && (
                <ol className="airport-events" aria-label="按仿真时间排序的事件">
                  {result.events.map((event) => {
                    const [label, step] = detailsFor(event);
                    return (
                      <li key={event.seq}>
                        <button
                          type="button" className="airport-event"
                          aria-pressed={selected?.seq === event.seq}
                          onClick={() => selectEvent(event, step)}
                        >
                          <time dateTime={`PT${event.time}M`}>{event.time} 分</time>
                          <span className="airport-event-info">
                            <strong>{label}</strong>
                            <span>{roles[event.data.actor]} · {describeEvent(event)}</span>
                          </span>
                        </button>
                      </li>
                    );
                  })}
                </ol>
              )}
            </section>
          </aside>
        </div>
      </div>
    </main>
  );
}
