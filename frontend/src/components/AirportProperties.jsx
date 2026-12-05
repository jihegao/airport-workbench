const capabilityNames = { patrol: "巡查", transport: "运输" };

function NumberField({ label, value, min, onChange }) {
  return (
    <label className="airport-field">
      {label}
      <input
        type="number" min={min} step="1" value={value ?? ""}
        onChange={(event) => onChange(event.target.value === "" ? null : event.target.valueAsNumber)}
      />
    </label>
  );
}

function SelectField({ label, value, options, onChange }) {
  return (
    <label className="airport-field">
      {label}
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {options.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
      </select>
    </label>
  );
}

export default function AirportProperties({ scenario, onChange, disabled, canEditModel, canConfigureRun }) {
  const capabilityOptions = scenario
    ? [...new Set(scenario.aircraft.flatMap((aircraft) => Object.keys(aircraft.preparation_minutes)))]
        .map((key) => [key, capabilityNames[key] || key])
    : [];
  const requirements = scenario ? Object.keys(scenario.support_minutes).map((key) => [key, key]) : [];

  function updateFault(key, value) {
    onChange({ ...scenario, fault: { ...scenario.fault, [key]: value } });
  }

  function updateTask(id, key, value) {
    onChange({
      ...scenario,
      tasks: scenario.tasks.map((task) => task.id === id ? { ...task, [key]: value } : task),
    });
  }

  function updatePreparation(id, capability, value) {
    onChange({
      ...scenario,
      aircraft: scenario.aircraft.map((item) => item.id === id
        ? { ...item, preparation_minutes: { ...item.preparation_minutes, [capability]: value } }
        : item),
    });
  }

  return (
    <details className="airport-properties" open>
      <summary>属性与参数 <span className="permission-access">{canEditModel ? "模型可编辑" : "模型只读"}</span></summary>
      {scenario && (
        <fieldset className="airport-properties-body" disabled={disabled} aria-label="机场模型及实验配置">
          <fieldset className="airport-permission-group" disabled={!canConfigureRun} aria-label="实验分析权限：配置运行条件">
          <details className="airport-parameter-group" open>
            <summary>实验运行条件 <span className="permission-access">{canConfigureRun ? "可编辑" : "实验分析可编辑"}</span></summary>
            <div className="airport-fields">
              <NumberField label="仿真结束（分）" min={1} value={scenario.end}
                onChange={(end) => onChange({ ...scenario, end })} />
              <SelectField label="故障飞机" value={scenario.fault.aircraft_id}
                options={scenario.aircraft.map(({ id }) => [id, id])} onChange={(value) => updateFault("aircraft_id", value)} />
              <NumberField label="故障时刻（分）" min={0} value={scenario.fault.time}
                onChange={(value) => updateFault("time", value)} />
              <NumberField label="维修用时（分）" min={1} value={scenario.fault.repair_minutes}
                onChange={(value) => updateFault("repair_minutes", value)} />
              <NumberField label="验收用时（分）" min={1} value={scenario.fault.inspection_minutes}
                onChange={(value) => updateFault("inspection_minutes", value)} />
            </div>
          </details>
          </fieldset>

          <fieldset className="airport-permission-group" disabled={!canEditModel} aria-label="模型开发权限：编辑模型参数">
          {scenario.tasks.map((task) => (
            <details className="airport-parameter-group" key={task.id}>
              <summary>任务 {task.id}</summary>
              <div className="airport-fields">
                <NumberField label="到达时刻（分）" min={0} value={task.arrival}
                  onChange={(value) => updateTask(task.id, "arrival", value)} />
                <NumberField label="派飞窗口上界（分）" min={1} value={task.dispatch_window_end}
                  onChange={(value) => updateTask(task.id, "dispatch_window_end", value)} />
                <NumberField label="优先级" value={task.priority}
                  onChange={(value) => updateTask(task.id, "priority", value)} />
                <NumberField label="飞行用时（分）" min={1} value={task.flight_minutes}
                  onChange={(value) => updateTask(task.id, "flight_minutes", value)} />
                <SelectField label="所需能力" value={task.capability} options={capabilityOptions}
                  onChange={(value) => updateTask(task.id, "capability", value)} />
                <SelectField label="保障要求" value={task.support_requirement} options={requirements}
                  onChange={(value) => updateTask(task.id, "support_requirement", value)} />
              </div>
            </details>
          ))}

          <details className="airport-parameter-group">
            <summary>飞机准备时间</summary>
            <div className="airport-fields">
              {scenario.aircraft.flatMap((aircraft) =>
                Object.entries(aircraft.preparation_minutes).map(([key, value]) => (
                  <NumberField key={`${aircraft.id}/${key}`} min={0} value={value}
                    label={`${aircraft.id} ${capabilityNames[key] || key}（分）`}
                    onChange={(next) => updatePreparation(aircraft.id, key, next)} />
                )),
              )}
            </div>
          </details>

          <details className="airport-parameter-group">
            <summary>班组与保障用时</summary>
            <div className="airport-fields">
              <label className="airport-field">班组编号
                <input value={scenario.crew_id}
                  onChange={(event) => onChange({ ...scenario, crew_id: event.target.value })} />
              </label>
              {requirements.map(([key]) => (
                <NumberField key={key} label={`${key}（分）`} min={1} value={scenario.support_minutes[key]}
                  onChange={(value) => onChange({ ...scenario, support_minutes: { ...scenario.support_minutes, [key]: value } })} />
              ))}
            </div>
          </details>
          </fieldset>
        </fieldset>
      )}
    </details>
  );
}
