import { NumberField, SelectField } from "./AirportProperties";

export const postflightWork = {
  check: "飞行后检查",
  preventive: "预防性维修", turnaround: "再次出动准备", servicing: "飞行后保障",
};

export const jobKinds = { support: "派飞保障", maintenance: "维修与验收", ...postflightWork };

export const decisions = {
  task_order: { label: "任务排序", target: "任务控制员", inputs: ["window_remaining", "task_priority", "waiting_minutes"] },
  aircraft_selection: { label: "飞机选择", target: "任务控制员", inputs: ["preparation_minutes", "sorties"] },
  support_order: { label: "保障工作排序", target: "保障控制员", inputs: ["job_kind", "job_minutes", "waiting_minutes", "task_priority"] },
};

const signals = {
  window_remaining: ["派飞窗口剩余时间", "最早截止优先", "每剩余 1 分钟减"],
  task_priority: ["任务优先级", "高优先级任务优先", "每 1 级加"],
  waiting_minutes: ["已等待时间", "等待最久优先", "每等待 1 分钟加"],
  preparation_minutes: ["飞机准备时间", "准备时间短优先", "每需 1 分钟减"],
  sorties: ["累计出动架次", "出动架次少优先", "每出动 1 架次减"],
  job_kind: ["保障作业类别", "指定作业优先", "匹配时加"],
  job_minutes: ["保障作业用时", "短作业优先", "每需 1 分钟减"],
};

function makeRule(output, input = decisions[output].inputs[0], weight = 1) {
  return { output, input, weight, ...(input === "job_kind" ? { job_kind: "maintenance" } : {}) };
}

export function newManagementRole(roles) {
  let number = 1;
  while (roles.some((role) => role.id === `ROLE-${number}`)) number += 1;
  return {
    id: `ROLE-${number}`, name: "", responsibility: "", enabled: true, rules: [makeRule("task_order")],
  };
}

export function managementIssue(role) {
  if (!role.name.trim() || !role.responsibility.trim()) return "请填写岗位名称和职责。";
  if (role.rules.some((rule) => !(rule.weight > 0))) return "权重须大于 0。";
  const paths = role.rules.map((rule) => [rule.output, rule.input, rule.job_kind].join("/"));
  if (new Set(paths).size !== paths.length) return "输入输出关系重复，请合并权重或更换输入。";
  return "";
}

export function managementStep(id) {
  return `management:${id}`;
}

function Arrow() {
  return <svg aria-hidden="true" className="airport-rule-arrow" viewBox="0 0 32 12">
    <path d="M0 6H29" stroke="currentColor" strokeDasharray="4 3" />
    <path d="M24 2L31 6L24 10Z" fill="currentColor" />
  </svg>;
}

export function ManagementLanes({ roles, activeStep, activeRoleIds, counts, onSelect }) {
  if (!roles.length) return null;
  return (
    <div className="airport-management-lanes" role="group" aria-label="管理岗位泳道">
      {roles.map((role) => {
        const step = managementStep(role.id);
        const count = counts?.get(step);
        const name = role.name || role.id;
        return <button type="button" key={role.id} className="airport-management-lane"
          aria-pressed={activeStep === step || Boolean(activeRoleIds?.includes(role.id))}
          onClick={() => onSelect({ kind: "management", id: role.id, label: name })}>
          <span className="airport-role-description">
            <strong>{name}{!role.enabled && "（已停用）"}</strong>
            <span>{role.responsibility || "待填写岗位职责"}</span>
            {counts && <span>入 {count?.in ?? 0} · 出 {count?.out ?? 0}</span>}
          </span>
          <span className="airport-role-rules">
            {role.rules.map((rule, index) => {
              const decision = decisions[rule.output];
              const [input, preference] = signals[rule.input];
              const source = rule.output === "aircraft_selection" ? "飞机机群"
                : rule.output === "task_order" || rule.input === "task_priority" ? "任务信息表" : "保障队列";
              return <span className="airport-rule" key={index}>
                <span>{input}<span>{source}</span></span>
                <Arrow />
                <span className="airport-rule-mechanism">
                  <strong>{rule.input === "job_kind" ? `${jobKinds[rule.job_kind]}优先` : preference}</strong>
                  <span>权重 {rule.weight ?? "待填写"}</span>
                </span>
                <Arrow />
                <span><strong>{decision.label}</strong><span>{decision.target}</span></span>
              </span>;
            })}
          </span>
        </button>;
      })}
    </div>
  );
}

export function ManagementFields({ params, onChange, onRemove }) {
  const { rules } = params;
  const issue = managementIssue(params);
  function update(index, next) {
    onChange({ rules: rules.map((rule, position) => position === index ? next : rule) });
  }
  function addRule() {
    const output = Object.keys(decisions).find((key) => !rules.some((rule) => rule.output === key));
    onChange({ rules: [...rules, makeRule(output ?? "support_order")] });
  }
  return <>
    <label className="airport-field">岗位名称
      <input required value={params.name} placeholder="例如，运行协调岗"
        onChange={(event) => onChange({ name: event.target.value })} />
    </label>
    <label className="airport-field">岗位职责
      <textarea required rows="2" value={params.responsibility} placeholder="根据剩余窗口安排任务，协调飞机和班组"
        onChange={(event) => onChange({ responsibility: event.target.value })} />
    </label>
    <label className="airport-record-replay">
      <input type="checkbox" checked={params.enabled} onChange={(event) => onChange({ enabled: event.target.checked })} />
      启用岗位
    </label>
    <div className="airport-ir-fields">
      <h3>输入输出与影响机制</h3>
      <p>同一决策汇总所有启用岗位的加权得分，高分优先。平分保留原顺序。只重排未开工的作业。</p>
      <ol className="airport-work-steps">
        {rules.map((rule, index) => {
          const decision = decisions[rule.output];
          return <li key={index}>
            <div className="airport-rule-heading">
              <strong>规则 {index + 1}</strong>
              {rules.length > 1 && <button type="button" className="airport-object-button" aria-label={`移除规则 ${index + 1}`}
                onClick={() => onChange({ rules: rules.filter((_, position) => position !== index) })}>移除</button>}
            </div>
            <SelectField label="输出决策" value={rule.output}
              options={Object.entries(decisions).map(([key, item]) => [key, `${item.target} · ${item.label}`])}
              onChange={(output) => update(index, makeRule(output, undefined, rule.weight))} />
            <div className="airport-rule-inputs">
              <SelectField label="输入数据" value={rule.input} options={decision.inputs.map((key) => [key, signals[key][0]])}
                onChange={(input) => update(index, makeRule(rule.output, input, rule.weight))} />
              <NumberField label="权重" min={0} step="any" value={rule.weight}
                onChange={(weight) => update(index, { ...rule, weight })} />
            </div>
            {rule.input === "job_kind" && <SelectField label="优先作业" value={rule.job_kind} options={Object.entries(jobKinds)}
              onChange={(job_kind) => update(index, { ...rule, job_kind })} />}
            {rule.weight > 0 && <p>{signals[rule.input][2]} {rule.weight} 分。{rule.input === "task_priority" && rule.output === "support_order" && "非派飞保障计 0 分。"}</p>}
          </li>;
        })}
      </ol>
      <button type="button" className="button compact" onClick={addRule}>新增规则</button>
      {issue && <p className="airport-role-issue" role="status">{issue}</p>}
    </div>
    <button type="button" className="button compact airport-delete-run" onClick={onRemove}>移除岗位</button>
  </>;
}
