export function NumberField({ label, value, min, max, step = 1, onChange }) {
  return (
    <label className="airport-field">
      {label}
      <input
        type="number" min={min} max={max} step={step} value={value ?? ""}
        onChange={(event) => onChange(event.target.value === "" ? null : event.target.valueAsNumber)}
      />
    </label>
  );
}

export function SelectField({ label, value, options, onChange }) {
  return (
    <label className="airport-field">
      {label}
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {options.map(([id, text]) => <option key={id} value={id}>{text}</option>)}
      </select>
    </label>
  );
}

export default function AirportProperties({ settings, disabled, onChange, onRun, running }) {
  const update = (key, value) => onChange({ ...settings, [key]: value });
  return (
    <form className="airport-planning airport-experiment-settings" onSubmit={(event) => { event.preventDefault(); onRun(); }}>
      <div className="airport-planning-heading"><h2>实验设置</h2></div>
      <fieldset disabled={disabled} className="airport-permission-group airport-experiment-options">
        <NumberField label="随机种子" min={0} max={4294967295} value={settings.random_seed}
          onChange={(value) => update("random_seed", value)} />
        <NumberField label="样本数量（1–1000）" min={1} max={1000} value={settings.sample_count}
          onChange={(value) => update("sample_count", value)} />
        <label className="airport-record-replay">
          <input type="checkbox" checked={settings.record_replay}
            onChange={(event) => update("record_replay", event.target.checked)} />
          记录回放
        </label>
        <button className="button primary compact" type="submit">{running ? "正在运行…" : "运行仿真"}</button>
      </fieldset>
    </form>
  );
}
