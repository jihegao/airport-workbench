import { capabilityName, postflightWork, supportName } from "./AirportPlanning";
import { managementStep } from "./AirportManagement";

const taskStates = {
  not_arrived: "未到达", waiting_aircraft: "等待飞机", assigned: "已分配", flying: "执行中",
  completed: "已完成", expired: "已超期", interrupted: "已中断",
};

const aircraftStates = {
  available: "可用", reserved: "已锁定", flying: "执行任务", maintenance_pending: "待维修",
  waiting_spare: "待备件", repairing: "维修中", inspecting: "验收中",
  postflight_check: "飞行后检查", ground_support: "飞行后保障",
};

const jobStates = {
  queued: "等待开工", active: "执行中", completed: "已完成", cancelled: "已撤销", invalidated: "已失效", blocked: "资源不足",
};

const minuteFormat = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 3 });
export const formatMinutes = (value) => minuteFormat.format(value);

export function airportSnapshot(scenario, result, time, isBatch) {
  const aircraft = Object.fromEntries(scenario.aircraft.map(({ id }) => [id, { state: "available", taskId: null, sorties: 0 }]));
  const tasks = Object.fromEntries(scenario.tasks.map(({ id }) => [id, { state: "not_arrived", sorties: 0 }]));
  const jobs = new Map();
  const postflightSteps = new Map();
  const standaloneChecks = new Map();
  const occupations = new Map();
  const blockCounts = new Map();

  for (const event of result.events) {
    if (event.time > time) break;
    const data = event.data ?? {};
    const id = event.entity_id;
    const type = event.event_type;
    accumulateBlockCounts(blockCounts, event, isBatch);
    switch (type) {
      case "task_arrived": tasks[id].state = "waiting_aircraft"; break;
      case "aircraft_assigned":
        tasks[id].state = "assigned";
        Object.assign(aircraft[data.aircraft_id], { state: "reserved", taskId: id });
        break;
      case "waiting_for_aircraft": tasks[id].state = "waiting_aircraft"; break;
      case "postflight_check_requested":
      case "postflight_check_started":
        Object.assign(aircraft[id], { state: "postflight_check", taskId: data.task_id });
        if (type === "postflight_check_started" && !data.job_id) {
          const jobId = `check-${event.seq}`;
          standaloneChecks.set(id, jobId);
          jobs.set(jobId, {
            jobId, kind: "check", aircraftId: id, taskId: data.task_id, state: "active", startAt: event.time,
          });
        }
        break;
      case "postflight_check_completed": {
        const job = jobs.get(standaloneChecks.get(id));
        if (job) Object.assign(job, { state: "completed", endsAt: event.time });
        standaloneChecks.delete(id);
        break;
      }
      case "postflight_fault_deferred":
        aircraft[id].deferredComponent = data.component;
        break;
      case "postflight_fault_decision":
        if (data.decision === "repair") {
          Object.assign(aircraft[id], { state: "maintenance_pending", deferredComponent: null });
        }
        break;
      case "postflight_deferral_expired":
        Object.assign(aircraft[id], { state: "maintenance_pending", deferredComponent: null });
        break;
      case "fault_detected":
        Object.assign(aircraft[id], { state: "maintenance_pending", taskId: data.task_id ?? null, deferredComponent: null });
        break;
      case "spare_wait":
        aircraft[id].state = "waiting_spare";
        break;
      case "spares_available":
      case "spare_available":
        aircraft[id].state = "maintenance_pending";
        break;
      case "aircraft_unbound": {
        const plane = aircraft[data.aircraft_id];
        if (["reserved", "flying"].includes(plane.state)) plane.state = "available";
        plane.taskId = null;
        if (data.reason === "preflight_fault") tasks[id].state = "waiting_aircraft";
        break;
      }
      case "postflight_job_planned":
      case "postflight_resources_unavailable":
        Object.assign(aircraft[id], {
          state: data.job_kind === "check" ? "postflight_check" : "ground_support",
          groundWork: postflightWork[data.job_kind],
        });
        jobs.set(data.job_id ?? `blocked-${event.seq}`, jobFromEvent(
          event, type === "postflight_job_planned" ? "queued" : "blocked",
        ));
        break;
      case "postflight_job_instant":
        jobs.set(`instant-${event.seq}`, {
          ...jobFromEvent(event, "completed"), startAt: event.time, endsAt: event.time,
        });
        break;
      case "support_plan_created":
      case "maintenance_planned":
        jobs.set(data.job_id, jobFromEvent(event, "queued"));
        break;
      case "support_resources_unavailable":
      case "repair_resources_unavailable":
        jobs.set(data.job_id ?? `blocked-${event.seq}`, jobFromEvent(event, "blocked"));
        break;
      case "crew_started": {
        const job = {
          ...jobFromEvent(event, "active"), requirement: jobs.get(data.job_id)?.requirement,
        };
        jobs.set(data.job_id, job);
        occupations.set(data.job_id, job);
        break;
      }
      case "support_step_started": {
        const job = jobs.get(data.job_id);
        if (job) job.stepName = data.step_name;
        if (Object.hasOwn(postflightWork, data.job_kind)) {
          if (job) Object.assign(job, { personnel: data.personnel, resources: data.resources });
          const stepId = `${data.job_id}-${data.step_number}`;
          postflightSteps.set(stepId, {
            id: stepId, kind: data.job_kind, aircraftId: id, taskId: data.flight_task_id,
            name: data.step_name, number: data.step_number, personnel: data.personnel,
            resources: data.resources, startedAt: event.time,
          });
        }
        break;
      }
      case "support_step_completed": {
        const job = jobs.get(data.job_id);
        if (job) job.stepName = null;
        const step = postflightSteps.get(`${data.job_id}-${data.step_number}`);
        if (step) step.completedAt = event.time;
        break;
      }
      case "repair_started":
        aircraft[id].state = "repairing";
        if (jobs.has(data.job_id)) jobs.get(data.job_id).stepName = "维修";
        break;
      case "inspection_started":
        aircraft[id].state = "inspecting";
        if (jobs.has(data.job_id)) jobs.get(data.job_id).stepName = "验收";
        break;
      case "crew_released": {
        const job = jobs.get(data.job_id);
        if (job?.state === "active") Object.assign(job, { state: "completed", stepName: null });
        occupations.delete(data.job_id);
        break;
      }
      case "support_plan_cancelled":
      case "support_plan_invalidated": {
        const job = jobs.get(data.job_id);
        if (job) job.state = type === "support_plan_cancelled" ? "cancelled" : "invalidated";
        break;
      }
      case "crew_plan_adjusted": {
        const job = jobs.get(data.job_id);
        if (job) Object.assign(job, { startAt: data.planned_start, endsAt: data.planned_end });
        break;
      }
      case "task_dispatched": {
        const aircraftIds = data.aircraft_ids ?? [data.aircraft_id];
        tasks[id].state = "flying";
        tasks[id].sorties += aircraftIds.length;
        for (const aircraftId of aircraftIds) {
          Object.assign(aircraft[aircraftId], { state: "flying", taskId: id });
          aircraft[aircraftId].sorties += 1;
        }
        break;
      }
      case "task_completed": tasks[id].state = "completed"; break;
      case "task_expired": tasks[id].state = "expired"; break;
      case "task_interrupted": tasks[id].state = "interrupted"; break;
      case "aircraft_available":
        Object.assign(aircraft[id], { state: "available", taskId: null, deferredComponent: data.deferred_component ?? null });
        break;
      default: break;
    }
  }

  return {
    aircraft, tasks, jobs: [...jobs.values()], postflightSteps: [...postflightSteps.values()],
    occupations: [...occupations.values()], blockCounts,
  };
}

function jobFromEvent({ data, entity_id, event_type }, state) {
  return {
    jobId: data.job_id, kind: data.job_kind ?? (event_type.startsWith("repair") ? "maintenance" : "support"),
    taskId: data.task_id ?? data.flight_task_id, aircraftId: data.aircraft_id ?? entity_id,
    requirement: data.support_requirement ?? data.requirement, startAt: data.planned_start, endsAt: data.planned_end,
    personnel: data.personnel, resources: data.resources, state,
  };
}

// Older recordings predate block annotations. Derive only boundaries witnessed in their event logs.
const recordedFlow = {
  task_arrived: [["arrival", "assign"], ["arrival"]],
  waiting_for_aircraft: [["wait-aircraft"], ["assign"]],
  aircraft_assigned: [["fleet", "lock", "requirements", "aircraft-requirements"], ["assign", "fleet", "lock"]],
  support_plan_created: [["crew-state", "plan"], ["requirements", "aircraft-requirements", "crew-state", "plan"]],
  support_plan_rejected: [["crew-state", "plan"], ["crew-state", "plan"]],
  waiting_for_crew: [["wait-crew"], []],
  crew_started: [["work"], []],
  support_completed: [["feedback", "ready"], ["work", "feedback", "ready"]],
  task_dispatched: [["dispatch", "flight"], ["dispatch"]],
  task_completed: [["outcome"], ["flight", "outcome"]],
  task_expired: [["status", "outcome"], ["status", "outcome"]],
  task_interrupted: [["status", "outcome"], ["flight", "status", "outcome"]],
  fault_detected: [["fault", "unavailable", "status"], ["fault", "status"]],
  aircraft_unbound: [["reassign"], ["reassign"]],
  support_plan_cancelled: [["repair-plan"], ["repair-plan"]],
  maintenance_planned: [["repair-plan"], ["repair-plan"]],
  repair_started: [["repair"], ["unavailable"]],
  inspection_passed: [["restore", "wake"], ["repair", "restore", "wake"]],
};

function accumulateBlockCounts(counts, event, isBatch) {
  const data = event.data ?? {};
  let [entries, exits] = recordedFlow[event.event_type] ?? [[], []];
  if (!isBatch && event.event_type === "management_decision") {
    entries = exits = data.role_ids.map(managementStep);
  }
  if (event.event_type === "aircraft_unbound" && data.reason === "task_completed") {
    entries = [];
    exits = [];
  }
  if (event.event_type === "crew_started" && data.job_kind === "maintenance") entries = [];
  for (const [blocks, direction] of [
    [isBatch ? data.block_entries : entries, "in"], [isBatch ? data.block_exits : exits, "out"],
  ]) {
    for (const block of blocks ?? []) {
      const count = counts.get(block) ?? { in: 0, out: 0 };
      count[direction] += 1;
      counts.set(block, count);
    }
  }
}

function ReplayTable({ name, columns, rows }) {
  return (
    <section className="airport-planning">
      <div className="airport-planning-heading"><h2>{name}</h2></div>
      {rows.length ? <div className="airport-planning-scroll" role="region" aria-label={name} tabIndex={0}>
        <table className="airport-planning-table">
          <thead><tr>{columns.map((column) => <th scope="col" key={column}>{column}</th>)}</tr></thead>
          <tbody>{rows.map(({ id, values }) => (
            <tr key={id}>
              <th scope="row">{values[0]}</th>
              {values.slice(1).map((value, index) => <td key={columns[index + 1]}>{value}</td>)}
            </tr>
          ))}</tbody>
        </table>
      </div> : <p className="airport-no-run">当前时刻暂无记录。</p>}
    </section>
  );
}

export function ReplayEntities({ section, snapshot, scenario }) {
  if (section === "tasks") {
    return <ReplayTable name="任务状态" columns={["任务", "状态", "任务到达（分）", "计划出动", "已派飞"]}
      rows={scenario.tasks.map(({ id, arrival, aircraft_count: count }) => ({
        id, values: [id, taskStates[snapshot.tasks[id].state], arrival, `${count ?? 1} 架`, `${snapshot.tasks[id].sorties} 架次`],
      }))} />;
  }
  if (section === "aircraft") {
    return <ReplayTable name="飞机状态" columns={["飞机", "状态", "支持能力", "关联任务", "累计出动"]}
      rows={scenario.aircraft.map(({ id, preparation_minutes: preparation }) => {
        const { state, taskId, sorties, deferredComponent, groundWork: work } = snapshot.aircraft[id];
        const status = state === "ground_support" ? work : aircraftStates[state];
        return { id, values: [id, deferredComponent ? `${status} · 递延故障 ${deferredComponent}` : status, Object.keys(preparation).map(capabilityName).join("、"), taskId ?? "—", sorties] };
      })} />;
  }
  if (section === "support") {
    const occupiedPersonnel = snapshot.occupations.reduce((sum, job) => sum + (job.personnel ?? 1), 0);
    const capacity = scenario.personnel_capacity ?? 1;
    const used = new Map();
    for (const job of snapshot.occupations) {
      for (const [name, units] of Object.entries(job.resources ?? {})) {
        used.set(name, (used.get(name) ?? 0) + units);
      }
    }
    return <ReplayTable name="保障系统占用" columns={["资源", "占用", "可用", "配置容量"]}
      rows={[
        { id: "crew", values: [`${scenario.crew_id} 人员`, occupiedPersonnel, capacity - occupiedPersonnel, capacity] },
        ...Object.entries(scenario.resource_capacity ?? {}).map(([name, total]) => ({
          id: `equipment:${name}`, values: [name, used.get(name) ?? 0, total - (used.get(name) ?? 0), total],
        })),
      ]} />;
  }
  return <>
    <ReplayTable name="保障作业状态" columns={["作业", "飞机 / 任务", "状态", "当前步骤", "计划时间（分）"]}
      rows={snapshot.jobs.map((job, index) => ({
        id: job.jobId ?? index,
        values: [
          job.requirement ? supportName(job.requirement) : postflightWork[job.kind] ?? (job.kind === "maintenance" ? "维修与验收" : "派飞保障"),
          [job.aircraftId, job.taskId].filter(Boolean).join(" / "),
          jobStates[job.state], job.stepName ?? "—",
          job.startAt == null || job.endsAt == null ? "—" : `${formatMinutes(job.startAt)}–${formatMinutes(job.endsAt)}`,
        ],
      }))} />
    {snapshot.postflightSteps.length > 0 && (
      <ReplayTable name="飞行后保障工序" columns={["作业", "飞机 / 任务", "工序", "人员（人）", "设备", "执行时间（分）"]}
        rows={snapshot.postflightSteps.map((step) => ({
          id: step.id,
          values: [
            postflightWork[step.kind], [step.aircraftId, step.taskId].filter(Boolean).join(" / "),
            `第 ${step.number} 步 ${step.name}`, step.personnel,
            Object.entries(step.resources ?? {}).map(([name, count]) => `${name} × ${count}`).join("、") || "—",
            `${formatMinutes(step.startedAt)}–${step.completedAt == null ? "执行中" : formatMinutes(step.completedAt)}`,
          ],
        }))} />
    )}
  </>;
}
