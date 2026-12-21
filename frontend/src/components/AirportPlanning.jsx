import { WorkflowFields } from "./AirportWorkflow";
import { NewStage, StageControls } from "./AirportStages";
import { useEffect, useRef, useState } from "react";
import { ManagementFields, managementIssue, postflightWork } from "./AirportManagement";
import { NumberField, SelectField } from "./AirportProperties";

export function capabilityName(value) {
  if (value === "patrol") return "巡查";
  if (value === "transport") return "运输";
  return value;
}

export function supportName(value) {
  if (value === "patrol_preflight") return "巡查任务保障";
  if (value === "transport_preflight") return "运输任务保障";
  return value.replaceAll("_", " ");
}

export { postflightWork };

function newWorkStep(name = "新步骤") {
  return { name, minutes: 1, personnel: 1, resources: {} };
}

function totalMinutes(steps) {
  return steps?.every((step) => Number.isInteger(step?.minutes))
    ? steps.reduce((total, { minutes }) => total + minutes, 0)
    : null;
}

const postflightDefaults = {
  inspection_minutes: 0, preventive_interval_minutes: null, preventive_minutes: 0,
  turnaround_minutes: 0, servicing_minutes: 0,
};

const postflightFields = [
  ["inspection_minutes", "飞行后检查用时（分）", "check"],
  ["preventive_interval_minutes", "预防性维修间隔（累计飞行分钟，可留空）"],
  ["preventive_minutes", "预防性维修用时（分）", "preventive"],
  ["turnaround_minutes", "再次出动准备用时（分）", "turnaround"],
  ["servicing_minutes", "飞行后保障用时（分）", "servicing"],
];

const taskNumberFields = [
  ["arrival", "时间（分）", 0],
  ["flight_minutes", "时长（分）", 1],
  ["aircraft_count", "出动数量（架）", 1],
  ["dispatch_window_end", "派飞窗口上界（分）", 1],
  ["priority", "优先级"],
];

function jobSteps(scenario, id) {
  const steps = scenario.support_steps ?? {};
  return Object.hasOwn(steps, id) ? steps[id] : [{
    name: supportName(id), minutes: scenario.support_minutes[id], personnel: 1, resources: {},
  }];
}

export function objectParameters(scenario, { kind, id, roleId }) {
  if (kind === "flow-phase") return { name: scenario.workflow.phases.find((phase) => phase.id === id).name };
  if (kind === "flow-role") {
    const { name, responsibility } = scenario.workflow.roles.find((role) => role.id === id);
    return { name, responsibility };
  }
  if (kind === "flow-duty") {
    const node = scenario.workflow.nodes.find((n) => n.id === id);
    return { action: Object.hasOwn(node.participants, roleId) ? node.participants[roleId] : "" };
  }
  if (kind === "flow") {
    const node = scenario.workflow.nodes.find((n) => n.id === id);
    const params = { name: node.name, detail: node.detail, block_role: node.block_role ?? null };
    if (["step", "repair", "support"].includes(node.op)) params.minutes = node.minutes;
    if (node.op === "assign") params.select_by = node.select_by;
    if (node.op === "check") params.allow_deferral = node.allow_deferral;
    if (node.op === "service") params.service_mode = node.service_mode;
    return params;
  }
  if (kind === "management") {
    const { id: _, ...params } = scenario.management_roles.find((role) => role.id === id);
    return params;
  }
  if (kind === "task") {
    const { id: _, ...params } = scenario.tasks.find((task) => task.id === id);
    return params;
  }
  if (kind === "aircraft") {
    const { preparation_minutes, reliability = null, components = {}, postflight } =
      scenario.aircraft.find((item) => item.id === id);
    return { preparation_minutes, reliability, components, postflight: { ...postflightDefaults, ...postflight } };
  }
  if (kind === "crew") return {
    crew_id: scenario.crew_id,
    personnel_capacity: scenario.personnel_capacity ?? 1,
    resource_capacity: scenario.resource_capacity ?? {},
  };
  if (kind === "maintenance") return {
    repair_personnel: scenario.repair_personnel ?? 1,
    repair_resources: scenario.repair_resources ?? {},
  };
  if (kind === "job") return { steps: jobSteps(scenario, id) };
  if (kind === "postflight-job") return { steps: scenario.postflight_jobs?.[id] ?? [newWorkStep(postflightWork[id])] };
  return null;
}

export function updateObject(scenario, { kind, id, roleId }, parameters) {
  if (kind === "flow-phase") {
    const phases = scenario.workflow.phases.map((phase) => phase.id === id ? { ...phase, name: parameters.name } : phase);
    return { ...scenario, workflow: { ...scenario.workflow, phases } };
  }
  if (kind === "flow-role") {
    const roles = scenario.workflow.roles.map((role) => role.id === id ? { ...role, ...parameters } : role);
    return { ...scenario, workflow: { ...scenario.workflow, roles } };
  }
  if (kind === "flow-duty") {
    if (typeof parameters.action !== "string") throw new Error("职责内容必须是文字。");
    const nodes = scenario.workflow.nodes.map((node) => {
      if (node.id !== id) return node;
      const participants = { ...node.participants, [roleId]: parameters.action };
      if (!parameters.action.trim()) delete participants[roleId];
      return { ...node, participants };
    });
    return { ...scenario, workflow: { ...scenario.workflow, nodes } };
  }
  if (kind === "flow") return {
    ...scenario, workflow: {
      ...scenario.workflow,
      nodes: scenario.workflow.nodes.map((node) => node.id === id ? { ...node, ...parameters } : node),
    },
  };
  if (kind === "management") return {
    ...scenario,
    management_roles: scenario.management_roles.map((role) => role.id === id ? { ...parameters, id } : role),
  };
  if (kind === "task") return {
    ...scenario,
    tasks: scenario.tasks.map((task) => task.id === id ? { ...parameters, id } : task),
  };
  if (kind === "aircraft") return {
    ...scenario,
    aircraft: scenario.aircraft.map((item) => item.id === id ? { ...parameters, id } : item),
  };
  if (kind === "crew" || kind === "maintenance") return { ...scenario, ...parameters };
  const { steps } = parameters;
  if (!Array.isArray(steps)) throw new Error("作业步骤须为数组。");
  if (kind === "postflight-job") {
    return { ...scenario, postflight_jobs: { ...scenario.postflight_jobs, [id]: steps } };
  }
  return {
    ...scenario,
    support_steps: { ...scenario.support_steps, [id]: steps },
    support_minutes: { ...scenario.support_minutes, [id]: totalMinutes(steps) },
  };
}

function openButton(label, onClick) {
  return <button type="button" className="airport-object-button" onClick={onClick}>{label}</button>;
}

export function MissionPlanning({ scenario, editable, onChange, onSelect }) {
  const { tasks, aircraft, support_minutes: supportMinutes } = scenario;

  function addTask() {
    let number = 1;
    while (tasks.some((task) => task.id === `TASK-${number}`)) number += 1;
    const id = `TASK-${number}`;
    onChange({
      ...scenario,
      tasks: [...tasks, {
        id,
        arrival: 0,
        flight_minutes: 1,
        aircraft_count: 1,
        support_requirement: Object.keys(supportMinutes)[0],
        capability: Object.keys(aircraft[0].preparation_minutes)[0],
        priority: 0,
        dispatch_window_end: Math.max(1, ...tasks.map((task) => task.dispatch_window_end)),
      }],
    });
    onSelect({ kind: "task", id, label: id });
  }

  return (
    <section className="airport-planning">
      <div className="airport-planning-heading">
        <div>
          <h2>任务想定</h2>
          <p>按仿真开始后的分钟计。飞机配齐并完成保障后统一派飞。</p>
        </div>
        {editable && <button type="button" className="button compact" onClick={addTask}>新增任务</button>}
      </div>
      <div className="airport-planning-scroll" role="region" aria-label="任务清单" tabIndex={0}>
        <table className="airport-planning-table">
          <thead><tr>
            <th scope="col">任务编号</th>
            <th scope="col">时间（分）</th>
            <th scope="col">时长（分）</th>
            <th scope="col">出动数量（架）</th>
            <th scope="col">保障作业要求</th>
          </tr></thead>
          <tbody>
            {tasks.map((task) => (
              <tr key={task.id}>
                <th scope="row">{openButton(task.id, () => onSelect({ kind: "task", id: task.id, label: task.id }))}</th>
                <td>{task.arrival}</td><td>{task.flight_minutes}</td><td>{task.aircraft_count ?? 1}</td>
                <td>{supportName(task.support_requirement)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function ModelObjects({ section, scenario, editable, onChange, onSelect }) {
  const [newJob, setNewJob] = useState("");
  const id = newJob.trim();
  const duplicate = Object.hasOwn(scenario.support_minutes, id);

  function addJob(event) {
    event.preventDefault();
    if (!id || duplicate) return;
    const object = { kind: "job", id, label: supportName(id) };
    onChange(updateObject(scenario, object, { steps: [newWorkStep(id)] }));
    setNewJob("");
    onSelect(object);
  }

  function select(kind, objectId, label = objectId) {
    onSelect({ kind, id: objectId, label });
  }

  return (
    <div className="airport-model-objects">
      {section === "aircraft" && <section className="airport-planning">
        <div className="airport-planning-heading"><h2>飞机机群</h2></div>
        <ul className="airport-object-list">
          {scenario.aircraft.map((aircraft) => (
            <li key={aircraft.id}>
              {openButton(aircraft.id, () => select("aircraft", aircraft.id))}
              <span>{Object.keys(aircraft.preparation_minutes).map(capabilityName).join("、")}</span>
            </li>
          ))}
        </ul>
      </section>}
      {section === "support" && <section className="airport-planning">
        <div className="airport-planning-heading"><h2>保障系统</h2></div>
        <ul className="airport-object-list">
          <li>
            {openButton(scenario.crew_id || "保障班组", () => select("crew", "crew", "保障班组"))}
            <span>{scenario.personnel_capacity ?? 1} 人</span>
          </li>
          {Object.entries(scenario.resource_capacity ?? {}).map(([name, capacity]) => (
            <li key={name}>
              {openButton(name, () => select("crew", "crew", "保障班组与资源"))}
              <span>容量 {capacity}</span>
            </li>
          ))}
        </ul>
      </section>}
      {section === "jobs" && <section className="airport-planning">
        <div className="airport-planning-heading"><h2>保障作业</h2></div>
        <ul className="airport-object-list">
          {Object.entries(scenario.support_minutes).map(([key, duration]) => (
            <li key={key}>
              {openButton(supportName(key), () => select("job", key, supportName(key)))}
              <span>{duration == null ? "待填写" : `${duration} 分`}</span>
            </li>
          ))}
          {Object.entries(postflightWork).map(([key, label]) => (
            <li key={`postflight:${key}`}>
              {openButton(label, () => select("postflight-job", key, label))}
              <span>{scenario.postflight_jobs?.[key] ? `${totalMinutes(scenario.postflight_jobs[key]) ?? "待填写"} 分` : "沿用飞机参数"}</span>
            </li>
          ))}
          <li>
            {openButton("故障维修与验收", () => select("maintenance", "fault", "故障维修与验收"))}
            <span>故障触发</span>
          </li>
        </ul>
        {editable && (
          <form className="airport-new-job" onSubmit={addJob}>
            <label className="airport-field">新作业名称
              <input value={newJob} onChange={(event) => setNewJob(event.target.value)} />
            </label>
            <button className="button compact" type="submit" disabled={!id || duplicate}>新增作业</button>
            {duplicate && <span role="status">该作业已存在</span>}
          </form>
        )}
      </section>}
    </div>
  );
}

function WorkSteps({ steps, resourceCapacity, onChange }) {
  function editStep(index, patch) {
    onChange(steps.map((step, position) => position === index ? { ...step, ...patch } : step));
  }

  return (
    <ol className="airport-work-steps">
      {steps.map((step, index) => (
        <li key={index}>
          <span>第 {index + 1} 步</span>
          {onChange ? (
            <>
              <label className="airport-field">步骤名称
                <input value={step.name} onChange={(event) => editStep(index, { name: event.target.value })} />
              </label>
              <NumberField label="用时（分）" min={1} value={step.minutes}
                onChange={(minutes) => editStep(index, { minutes })} />
              <NumberField label="保障人员（人）" min={0} value={step.personnel ?? 1}
                onChange={(personnel) => editStep(index, { personnel })} />
              <ResourceDemand values={step.resources ?? {}} capacity={resourceCapacity}
                onChange={(resources) => editStep(index, { resources })} />
              {steps.length > 1 && (
                <button type="button" className="button compact" aria-label={`移除第 ${index + 1} 步`}
                  onClick={() => onChange(steps.filter((_, position) => position !== index))}>移除</button>
              )}
            </>
          ) : <p>{step.name} · {step.minutes} 分</p>}
        </li>
      ))}
    </ol>
  );
}

function ResourceDemand({ values, capacity, onChange }) {
  const names = [...new Set([...Object.keys(capacity), ...Object.keys(values)])];
  if (!names.length) return <p>在保障系统添加资源后可设置需求量。</p>;
  return <div className="airport-ir-fields">
    {names.map((name) => <NumberField key={name} label={`${name} 需求量`} min={0}
      value={values[name] ?? 0} onChange={(value) => {
        const next = { ...values };
        if (!value) delete next[name];
        else next[name] = value;
        onChange(next);
      }} />)}
  </div>;
}

function AddNamedItem({ label, action, values, onAdd }) {
  const [name, setName] = useState("");
  const id = name.trim();
  const duplicate = Object.hasOwn(values, id);
  return <div className="airport-inline-fields">
    <label className="airport-field">{label}
      <input value={name} onChange={(event) => setName(event.target.value)} />
    </label>
    <button type="button" className="button compact" disabled={!id || duplicate} onClick={() => {
      onAdd(id);
      setName("");
    }}>{action}</button>
    {duplicate && <span role="status">名称已存在</span>}
  </div>;
}

const reliabilityFields = [
  ["mtbf_minutes", "平均故障间隔 MTBF（分）", 0],
  ["mttr_minutes", "平均维修时间 MTTR（分）", 0],
  ["spare_hit_rate", "备件命中率（0–1）", 0, 1],
  ["spare_delay_minutes", "缺件延误（分）", 0],
  ["test_minutes", "单次验收用时（分）", 0],
  ["test_pass_rate", "单次验收通过概率（大于 0，至 1）", 0, 1],
];

function newReliability() {
  return {
    mtbf_minutes: null, mttr_minutes: null, spare_hit_rate: 1,
    spare_delay_minutes: 0, test_minutes: 0, test_pass_rate: 1,
    fault_detection: "in_flight", allow_deferred_flight: false,
  };
}

function ReliabilityFields({ value, onChange }) {
  return <div className="airport-ir-fields">
    {reliabilityFields.map(([key, label, min, max]) => (
      <NumberField key={key} label={label} min={min} max={max} step="any" value={value[key]}
        onChange={(next) => onChange({ ...value, [key]: next })} />
    ))}
    <SelectField label="故障发现时机" value={value.fault_detection ?? "in_flight"}
      options={[["in_flight", "飞行中发现"], ["postflight", "飞行后检查发现"]]}
      onChange={(next) => onChange({
        ...value, fault_detection: next, allow_deferred_flight: next === "postflight" && value.allow_deferred_flight === true,
      })} />
    {value.fault_detection === "postflight" && (
      <SelectField label="允许当天带故再次出动一次" value={value.allow_deferred_flight ? "yes" : "no"}
        options={[["no", "不允许，转维修"], ["yes", "允许递延"]]}
        onChange={(next) => onChange({ ...value, allow_deferred_flight: next === "yes" })} />
    )}
  </div>;
}

function AircraftParameters({ params, postflightJobs, onChange }) {
  const mode = params.reliability ? "aircraft" : Object.keys(params.components).length ? "components" : "none";
  const [basis, setBasis] = useState(mode);

  function changeBasis(value) {
    setBasis(value);
    onChange({ reliability: value === "aircraft" ? newReliability() : null, components: {} });
  }

  return <>
    <div className="airport-ir-fields">
      <h3>能力与派飞准备</h3>
      {Object.entries(params.preparation_minutes).map(([capability, minutes]) => (
        <NumberField key={capability} label={`${capabilityName(capability)}准备时间（分）`} min={0} value={minutes}
          onChange={(value) => onChange({ preparation_minutes: { ...params.preparation_minutes, [capability]: value } })} />
      ))}
      <AddNamedItem label="新增能力名称" action="新增能力" values={params.preparation_minutes}
        onAdd={(name) => onChange({ preparation_minutes: { ...params.preparation_minutes, [name]: 0 } })} />
    </div>
    <div className="airport-ir-fields">
      <h3>飞行后检查与保障</h3>
      <p>已定义的工序和用时在「保障作业」配置。</p>
      {postflightFields.filter(([, , job]) => !job || !postflightJobs?.[job]).map(([key, label]) => (
        <NumberField key={key} label={label} min={0} step="any" value={params.postflight[key]}
          onChange={(value) => onChange({ postflight: { ...params.postflight, [key]: value } })} />
      ))}
    </div>
    <div className="airport-ir-fields">
      <h3>故障、维修与验收</h3>
      <p>故障时钟按飞行时间计。可为整机或各组件配置参数。</p>
      <SelectField label="故障参数来源" value={mode === "none" ? basis : mode}
        options={[["none", "未配置随机故障"], ["aircraft", "整机"], ["components", "组件"]]}
        onChange={changeBasis} />
      {params.reliability && <ReliabilityFields value={params.reliability}
        onChange={(reliability) => onChange({ reliability })} />}
      {(mode === "components" || (mode === "none" && basis === "components")) && <>
        {Object.entries(params.components).map(([name, value]) => <details key={name} open>
          <summary>{name}</summary>
          <ReliabilityFields value={value}
            onChange={(next) => onChange({ components: { ...params.components, [name]: next } })} />
          <button type="button" className="button compact" onClick={() => {
            const components = { ...params.components };
            delete components[name];
            setBasis("components");
            onChange({ components });
          }}>移除组件</button>
        </details>)}
        <AddNamedItem label="新组件名称" action="新增组件" values={params.components}
          onAdd={(name) => onChange({ components: { ...params.components, [name]: newReliability() } })} />
      </>}
    </div>
  </>;
}

export function removeWorkflowRole(scenario, id) {
  const { workflow } = scenario;
  const roles = workflow.roles.filter((role) => role.id !== id);
  const nodes = workflow.nodes.map((node) => {
    if (!Object.hasOwn(node.participants, id) && node.block_role !== id) return node;
    const { [id]: removed, ...participants } = node.participants;
    return { ...node, participants, ...(node.block_role === id && { block_role: null }) };
  });
  return { ...scenario, workflow: { ...workflow, roles, nodes } };
}

const inspectorTitles = {
  management: "管理岗位", "flow-role": "流程岗位", "flow-duty": "小阶段职责",
  "new-phase": "新增阶段", "new-step": "新增小阶段", "flow-phase": "编辑阶段", flow: "编辑小阶段",
};
const fillExamples = {
  "flow-phase": "例如，将阶段改名为飞行准备阶段",
  "flow-role": "例如，调整岗位名称，并概括岗位的总体职责",
  "flow-duty": "例如，补充需要交接的内容和接收岗位",
  flow: "例如，把等待时间改为 2 分钟",
  management: "例如，让窗口更近的任务优先，权重为 2",
};

export function ObjectInspector({ object, scenario, disabled, onChange, onClose, onFill, onApply, onStage, onSelect, phasesOnTop }) {
  const [instruction, setInstruction] = useState("");
  const [filling, setFilling] = useState(false);
  const [staging, setStaging] = useState(false);
  const [stageError, setStageError] = useState("");
  const [message, setMessage] = useState("");
  const close = useRef(null);
  const params = objectParameters(scenario, object);
  const { kind, id } = object;
  const locked = disabled || filling || staging;
  const isStage = kind === "flow-phase" || kind === "flow";
  const missingName = (isStage || kind === "flow-role") && !params.name.trim();
  useEffect(() => { close.current?.focus(); }, []);

  function edit(patch) {
    setMessage("");
    setStageError("");
    onChange(updateObject(scenario, object, { ...params, ...patch }));
  }

  async function submitStage(patch) {
    setStageError("");
    setStaging(true);
    try {
      await onStage(patch);
    } catch (failure) {
      setStageError(failure.message);
    } finally {
      setStaging(false);
    }
  }

  async function fill(event) {
    event.preventDefault();
    setFilling(true);
    setMessage("");
    try {
      await onFill(object, instruction.trim());
      setMessage("参数已填入草稿。");
    } catch (failure) {
      setMessage(failure.message);
    } finally {
      setFilling(false);
    }
  }

  const capabilities = [...new Set(scenario.aircraft.flatMap((item) => Object.keys(item.preparation_minutes)))];
  return (
    <aside className="airport-object-inspector" role="dialog" aria-labelledby="airport-inspector-title" onKeyDown={(event) => {
      if (event.key === "Escape") onClose();
    }}>
      <header>
        <div>
          <h2 id="airport-inspector-title">{inspectorTitles[kind] ?? "属性与参数"}</h2>
          {id && <p>{isStage || kind === "management" || kind === "flow-role" ? id : object.label}</p>}
        </div>
        <button ref={close} type="button" className="button compact" onClick={onClose}>关闭</button>
      </header>
      <div className="airport-inspector-body">
        <fieldset disabled={locked} className="airport-permission-group airport-inspector-fields">
          {["new-phase", "new-step"].includes(kind) && <NewStage flow={scenario.workflow} object={object} submit={submitStage} />}
          {isStage && <>
            <label className="airport-field">{kind === "flow-phase" ? "阶段名称" : "小阶段名称"}
              <input value={params.name} onChange={(event) => edit({ name: event.target.value })} />
            </label>
            {missingName && <p className="airport-role-issue">请填写名称。</p>}
            <StageControls flow={scenario.workflow} object={object} submit={submitStage} onSelect={onSelect} phasesOnTop={phasesOnTop} />
          </>}
          {stageError && <p role="alert" className="airport-role-issue">{stageError}</p>}
          {kind === "flow-role" && <>
            <label className="airport-field">岗位名称
              <input value={params.name} onChange={(event) => edit({ name: event.target.value })} />
            </label>
            {!params.name.trim() && <p className="airport-role-issue">请填写岗位名称。</p>}
            <label className="airport-field">岗位总体职责
              <textarea rows="4" value={params.responsibility} onChange={(event) => edit({ responsibility: event.target.value })} />
            </label>
            <p>点击该岗位与小阶段的交叉格，可编辑对应职责。</p>
            <button type="button" className="button" onClick={() => {
              const count = scenario.workflow.nodes.filter((node) => Object.hasOwn(node.participants, id)).length;
              if (!window.confirm(`移除岗位「${params.name || id}」及其 ${count} 条小阶段职责？应用草稿后生效。`)) return;
              onChange(removeWorkflowRole(scenario, id));
              onClose();
            }}>移除流程岗位</button>
          </>}
          {kind === "flow-duty" && <>
            <strong>{scenario.workflow.roles.find((role) => role.id === object.roleId).name} · {object.roleId}</strong>
            <label className="airport-field">职责内容
              <textarea rows="6" value={params.action} placeholder="填写该岗位在本小阶段承担的工作"
                onChange={(event) => edit({ action: event.target.value })} />
            </label>
            <button type="button" className="button" disabled={!params.action} onClick={() => edit({ action: "" })}>清空职责</button>
            <p>留空表示该岗位在此小阶段没有分工。职责文字不改变仿真用时和交接条件。</p>
          </>}
          {kind === "management" && <ManagementFields params={params} onChange={edit} onRemove={() => {
            onChange({ ...scenario, management_roles: scenario.management_roles.filter((role) => role.id !== id) });
            onClose();
          }} />}
          {kind === "task" && <>
            {taskNumberFields.map(([key, label, min]) => (
              <NumberField key={key} label={label} min={min} value={params[key]} onChange={(value) => edit({ [key]: value })} />
            ))}
            <SelectField label="所需能力" value={params.capability} options={capabilities.map((key) => [key, capabilityName(key)])}
              onChange={(capability) => edit({ capability })} />
            <SelectField label="保障作业要求" value={params.support_requirement}
              options={Object.keys(scenario.support_minutes).map((key) => [key, supportName(key)])}
              onChange={(support_requirement) => edit({ support_requirement })} />
            {scenario.tasks.length > 1 && (
              <button type="button" className="button compact" onClick={() => {
                onChange({ ...scenario, tasks: scenario.tasks.filter((task) => task.id !== id) });
                onClose();
              }}>移除任务</button>
            )}
          </>}
          {kind === "aircraft" && <AircraftParameters params={params} postflightJobs={scenario.postflight_jobs} onChange={edit} />}
          {kind === "crew" && <>
            <label className="airport-field">班组编号
              <input value={params.crew_id} onChange={(event) => edit({ crew_id: event.target.value })} />
            </label>
            <NumberField label="班组人员容量（人）" min={1} value={params.personnel_capacity}
              onChange={(personnel_capacity) => edit({ personnel_capacity })} />
            <div className="airport-ir-fields">
              <h3>设备与资源容量</h3>
              {Object.entries(params.resource_capacity).map(([name, capacity]) => (
                <NumberField key={name} label={name} min={0} value={capacity}
                  onChange={(value) => edit({ resource_capacity: { ...params.resource_capacity, [name]: value } })} />
              ))}
              <AddNamedItem label="新资源名称" action="新增资源" values={params.resource_capacity}
                onAdd={(name) => edit({ resource_capacity: { ...params.resource_capacity, [name]: 1 } })} />
            </div>
          </>}
          {(kind === "job" || kind === "postflight-job") && <>
            {kind === "job" ? (
              <p>派飞前 · 班组 {scenario.crew_id} · {scenario.tasks.filter((task) => task.support_requirement === id).map((task) => task.id).join("、") || "暂无引用任务"}</p>
            ) : (
              <p>{scenario.postflight_jobs?.[id] ? `适用于机群 · 班组 ${scenario.crew_id}` : "编辑并应用后，机群使用这套工序。"}</p>
            )}
            <WorkSteps steps={params.steps} resourceCapacity={scenario.resource_capacity ?? {}} onChange={(steps) => edit({ steps })} />
            <button type="button" className="button compact" onClick={() => edit({ steps: [...params.steps, newWorkStep()] })}>新增步骤</button>
            <p>工序总用时 {totalMinutes(params.steps) ?? "待填写"} 分。{kind === "job" && "飞机准备时间另计。"}</p>
          </>}
          {kind === "maintenance" && <>
            <p>故障后由班组 {scenario.crew_id} 执行维修与验收。故障间隔、备件延误和验收参数在飞机中配置。</p>
            <NumberField label="维修保障人员（人）" min={0} value={params.repair_personnel}
              onChange={(repair_personnel) => edit({ repair_personnel })} />
            <ResourceDemand values={params.repair_resources} capacity={scenario.resource_capacity ?? {}}
              onChange={(repair_resources) => edit({ repair_resources })} />
          </>}
          {kind === "flow" && <WorkflowFields flow={scenario.workflow} id={id} params={params} edit={edit} />}
          {kind === "logic" && <p>{object.detail}。基础流程由仿真器执行。可在泳道图中新增或编辑管理岗位，调整任务排序、选机和保障排程。</p>}
        </fieldset>
        {params && <form className="airport-autofill" onSubmit={fill}>
          <label className="airport-field">填写要求
            <textarea rows="3" value={instruction} disabled={locked}
              placeholder={fillExamples[kind] ?? "例如，时长改为 5 分，出动 2 架"}
              onChange={(event) => setInstruction(event.target.value)} />
          </label>
          <button type="submit" className="button primary compact" disabled={locked || !instruction.trim()}>
            {filling ? "正在填写…" : kind === "flow-role" || kind === "flow-duty" ? "让建模助手填写" : "让建模助手填参"}
          </button>
          {message && <p role="status">{message}</p>}
        </form>}
      </div>
      {params && onApply && <footer>
        <button type="button" className="button primary compact" disabled={locked || missingName || (kind === "management" && Boolean(managementIssue(params)))} onClick={onApply}>应用草稿</button>
      </footer>}
    </aside>
  );
}
