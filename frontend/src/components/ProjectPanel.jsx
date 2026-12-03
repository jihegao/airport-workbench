import { PROJECT_FIELDS, SIMULATION_UNITS } from "../project.js";

function shortHash(hash) {
  return hash ? hash.replace(/^sha256:/, "").slice(0, 12) : "未保存";
}

const VALIDATION_TEXT = {
  idle: "未校验",
  checking: "校验中",
  valid: "校验通过",
  invalid: "校验失败",
  error: "校验异常",
};

export default function ProjectPanel({
  project,
  onChange,
  validation,
  processId,
  contentHash,
  validationState,
  versions = [],
  latestVersion,
  viewingVersion,
  onVersionChange,
  onReload,
  onOpenSimulation,
  simulationOpen,
  onSave,
  onRunSimulation,
  onValidate,
  validating = false,
  busy = false,
  dirty = false,
  simulationRunning = false,
}) {
  const historical = Boolean(
    processId && viewingVersion && viewingVersion !== latestVersion,
  );
  const processValid = validationState === "valid";
  const processBad =
    validationState === "invalid" || validationState === "error";

  const renderField = (field) => {
    const value = project[field.key] ?? "";
    const error = validation.fieldErrors[field.key];
    const common = {
      id: `project-${field.key}`,
      value,
      "aria-invalid": Boolean(error),
      onChange: (event) => onChange(field.key, event.target.value),
    };
    return (
      <div
        className={`field project-field project-${field.kind} project-key-${field.key} ${
          error ? "has-error" : ""
        }`}
        key={field.key}
        title={error || undefined}
      >
        <label htmlFor={`project-${field.key}`}>
          {field.required && <span className="required-mark">*</span>}
          {field.label}
        </label>
        {field.kind === "textarea" ? (
          <textarea rows={2} placeholder={field.placeholder} {...common} />
        ) : field.kind === "select" ? (
          <select {...common}>
            {SIMULATION_UNITS.map((unitOption) => (
              <option key={unitOption.value} value={unitOption.value}>
                {unitOption.label}
              </option>
            ))}
          </select>
        ) : (
          <input
            type={field.kind === "number" ? "number" : "text"}
            min={field.min}
            max={field.max}
            step={field.step}
            placeholder={field.placeholder}
            {...common}
          />
        )}
      </div>
    );
  };

  return (
    <section className="project-panel">
      <div className="project-head">
        <div className="project-head-title">
          <span className="eyebrow">PROJECT PARAMETERS</span>
          <h2>项目基本信息与仿真目标</h2>
        </div>
        <div className="project-head-actions">
          <button
            type="button"
            className="button compact"
            onClick={onValidate}
            disabled={validating || busy}
          >
            {validating ? "校验中…" : "校验流程"}
          </button>
          <button
            type="button"
            className="button compact"
            onClick={onSave}
            disabled={busy}
          >
            {dirty ? "保存新版本 *" : "保存新版本"}
          </button>
          <button
            type="button"
            className={`button compact ${simulationOpen ? "primary" : ""}`}
            onClick={onOpenSimulation}
            disabled={busy}
            title={
              validation.valid
                ? "打开仿真运行面板"
                : "打开仿真运行面板，项目参数仍可继续修正"
            }
          >
            {simulationOpen ? "仿真面板已打开" : "仿真面板"}
          </button>
          <button
            type="button"
            className="button compact primary"
            onClick={onRunSimulation}
            disabled={!validation.valid || simulationRunning}
          >
            {simulationRunning ? "仿真中..." : "运行仿真"}
          </button>
        </div>
      </div>

      <div className="project-grid project-grid-all">
        {PROJECT_FIELDS.filter(
          (field) => field.key !== "simulation_total_time",
        ).map(renderField)}
      </div>
    </section>
  );
}
