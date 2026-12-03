import { useEffect, useState } from "react";

import { findNode } from "../flow/nested";
import {
  firstTaskId,
  validateDetectionRateInput,
  validateLambdaInput,
  validateTestTimeInput,
} from "../reliability";
import { lambdaUnitFor, lambdaUnitLabel, unitLabel } from "../project.js";

function collectSubflowTasks(node, result = []) {
  for (const child of node?.subflow?.nodes || []) {
    if (child.type === "task") result.push(child);
    if (child.subflow) collectSubflowTasks(child, result);
  }
  return result;
}

function looksLikeTestNode(node) {
  if (node?.type !== "task") return false;
  const text = String(node.name || "").trim();
  if (text.includes("场")) return false;
  return text.includes("检测") || text.endsWith("测试");
}

function isRepairNode(node) {
  if (node?.type !== "task") return false;
  const text = `${node.id || ""} ${node.name || ""}`.toLowerCase();
  return text.includes("repair") || text.includes("维修");
}

const TYPE_LABEL = {
  start: "开始",
  task: "业务活动",
  decision: "判断",
  end: "结束",
  subprocess: "嵌套流程块",
};

const EDGE_KIND_LABEL = {
  normal: "普通出口",
  conditional: "条件出口",
  default: "默认兜底",
  failure: "故障出口",
};

function parseJsonArray(text, fieldName) {
  const parsed = JSON.parse(text || "[]");
  if (!Array.isArray(parsed)) {
    throw new Error(`${fieldName} 必须是 JSON 数组`);
  }
  return parsed;
}

function StatusOptions({ statuses, value, onChange, id }) {
  return (
    <select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">未指定</option>
      {statuses.map((status) => (
        <option key={status.id} value={status.id}>
          {status.name} ({status.id})
          {status.counts_as_available ? " · 计入完好" : " · 不计入完好"}
        </option>
      ))}
    </select>
  );
}

function shortHash(hash) {
  return hash ? hash.replace(/^sha256:/, "").slice(0, 12) : "未保存";
}

function NodeEditor({
  node,
  spec,
  onUpdate,
  onDelete,
  reliabilityNode,
  reliabilityContext,
  onSaveReliability,
  selectedNodePath = [],
  project,
  initialTab = "business",
}) {
  const [tab, setTab] = useState(initialTab);
  const [name, setName] = useState(node.name);
  const [type, setType] = useState(node.type);
  const [description, setDescription] = useState(node.description || "");
  const initialDuration =
    node.type === "subprocess"
      ? node.subflow?.total_duration
      : node.duration;
  const [duration, setDuration] = useState(
    initialDuration === null || initialDuration === undefined
      ? ""
      : String(initialDuration),
  );
  const [statusOnEnter, setStatusOnEnter] = useState(node.status_on_enter || "");
  const [statusOnComplete, setStatusOnComplete] = useState(
    node.status_on_complete || "",
  );
  const [effectsEnter, setEffectsEnter] = useState(
    JSON.stringify(node.on_enter || [], null, 2),
  );
  const [effectsComplete, setEffectsComplete] = useState(
    JSON.stringify(node.on_complete || [], null, 2),
  );
  const [outcomes, setOutcomes] = useState(
    JSON.stringify(node.outcomes || [], null, 2),
  );
  const [error, setError] = useState("");
  const [moduleType, setModuleType] = useState(
    node.type === "subprocess"
      ? "stage"
      : reliabilityNode?.module_type === "test" || looksLikeTestNode(node)
        ? "test"
        : "activity",
  );
  const [lambdaInput, setLambdaInput] = useState(
    reliabilityNode?.lambda === null || reliabilityNode?.lambda === undefined
      ? ""
      : String(reliabilityNode.lambda),
  );
  const [detectionInput, setDetectionInput] = useState(
    reliabilityNode?.detection_rate === null ||
      reliabilityNode?.detection_rate === undefined
      ? ""
      : String(reliabilityNode.detection_rate),
  );
  const [testTimeInput, setTestTimeInput] = useState(
    reliabilityNode?.test_time === null ||
      reliabilityNode?.test_time === undefined
      ? ""
      : String(reliabilityNode.test_time),
  );
  const [stageTaskInput, setStageTaskInput] = useState(
    reliabilityNode?.stage_task_id ||
      firstTaskId(node) ||
      "",
  );
  const [reliabilityError, setReliabilityError] = useState("");
  const [reliabilitySaving, setReliabilitySaving] = useState(false);

  useEffect(() => {
    setModuleType(
      node.type === "subprocess"
        ? "stage"
        : reliabilityNode?.module_type === "test" || looksLikeTestNode(node)
          ? "test"
          : "activity",
    );
    setLambdaInput(
      reliabilityNode?.lambda === null || reliabilityNode?.lambda === undefined
        ? ""
        : String(reliabilityNode.lambda),
    );
    setDetectionInput(
      reliabilityNode?.detection_rate === null ||
        reliabilityNode?.detection_rate === undefined
        ? ""
        : String(reliabilityNode.detection_rate),
    );
    setTestTimeInput(
      reliabilityNode?.test_time === null ||
        reliabilityNode?.test_time === undefined
        ? ""
        : String(reliabilityNode.test_time),
    );
    setStageTaskInput(
      reliabilityNode?.stage_task_id || firstTaskId(node) || "",
    );
    const nextDuration =
      node.type === "subprocess"
        ? node.subflow?.total_duration
        : node.duration;
    setDuration(
      nextDuration === null || nextDuration === undefined
        ? ""
        : String(nextDuration),
    );
    setReliabilityError("");
  }, [
    node,
    reliabilityNode?.node_id,
    reliabilityNode?.module_type,
    reliabilityNode?.lambda,
    reliabilityNode?.detection_rate,
    reliabilityNode?.test_time,
    reliabilityNode?.stage_task_id,
  ]);

  const apply = () => {
    setError("");
    try {
      if (!name.trim()) throw new Error("节点名称不能为空");
      let parsedDuration = null;
      if (type === "task" || type === "subprocess") {
        const text = String(duration ?? "").trim();
        if (text) {
          parsedDuration = Number(text);
          const invalid =
            !Number.isFinite(parsedDuration) ||
            (type === "task"
              ? parsedDuration < 0
              : parsedDuration <= 0);
          if (invalid) {
            throw new Error(
              type === "subprocess"
                ? "子流程总时长必须是正数"
                : "持续时间必须是非负数字",
            );
          }
        }
      }
      const updated = {
        id: node.id,
        type,
        name: name.trim(),
        description: node.description || "",
        position: node.position,
        duration: type === "task" ? parsedDuration : null,
        status_on_enter: node.status_on_enter || null,
        status_on_complete: node.status_on_complete || null,
        on_enter: node.on_enter || [],
        on_complete: node.on_complete || [],
        outcomes: node.outcomes || [],
        ...(type === "subprocess"
          ? {
              subflow: {
                ...(node.subflow || {}),
                total_duration: parsedDuration,
              },
            }
          : {}),
      };
      onUpdate(updated);
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    }
  };

  const saveReliability = async () => {
    setReliabilityError("");
    if (!reliabilityContext?.canSave) {
      setReliabilityError(
        reliabilityContext?.hint || "当前流程状态不允许保存可靠性配置",
      );
      return;
    }
    const unit = project?.simulation_unit || "day";
    let edit;
    if (node.type === "subprocess") {
      const parsed = validateLambdaInput(true, lambdaInput);
      if (parsed.error) {
        setReliabilityError(parsed.error);
        return;
      }
      if (!stageTaskInput) {
        setReliabilityError("阶段模块必须选择一个内部主任务");
        return;
      }
      edit = {
        module_type: "stage",
        participates: true,
        lambda: parsed.lambda,
        lambda_unit: lambdaUnitFor(unit),
        stage_task_id: stageTaskInput,
      };
    } else if (moduleType === "test") {
      const detection = validateDetectionRateInput(detectionInput);
      if (detection.error) {
        setReliabilityError(detection.error);
        return;
      }
      edit = {
        module_type: "test",
        participates: false,
        lambda: null,
        detection_rate: detection.detectionRate,
        test_time: null,
      };
    } else {
      edit = {
        module_type: "activity",
        participates: false,
        lambda: null,
      };
    }
    setReliabilitySaving(true);
    try {
      const result = await onSaveReliability(node.id, edit);
      if (result && !result.ok) {
        setReliabilityError(result.message || "可靠性配置保存失败");
      }
    } finally {
      setReliabilitySaving(false);
    }
  };

  const applyAll = async () => {
    setError("");
    setReliabilityError("");
    const processChanged =
      name.trim() !== node.name ||
      type !== node.type ||
      String(duration ?? "").trim() !== String(initialDuration ?? "");
    const reliabilityRelevant = node.type === "subprocess" || node.type === "task";

    if (!processChanged) {
      if (reliabilityRelevant) {
        await saveReliability();
      } else {
        setError("该节点没有可应用的修改。");
      }
      return;
    }

    if (!apply()) return;
    if (reliabilityRelevant) {
      setReliabilityError(
        "节点基础信息已应用。请先保存新版本，然后再次点击应用以保存可靠性配置。",
      );
    }
  };

  return (
    <div className="inspector-body inspector-body-editor">
      {selectedNodePath.length > 0 && (
        <p className="inspector-breadcrumb">
          层级：root / {selectedNodePath.join(" / ")}
        </p>
      )}

      <div className="field">
        <label htmlFor="node-name">节点名称</label>
        <input
          id="node-name"
          value={name}
          onChange={(event) => setName(event.target.value)}
        />
      </div>

      <div className="field-row">
        <div className="field">
          <label htmlFor="node-type">节点类型</label>
          <select
            id="node-type"
            value={type}
            onChange={(event) => setType(event.target.value)}
            disabled={node.type === "subprocess"}
          >
            {Object.entries(TYPE_LABEL)
              .filter(
                ([value]) =>
                  value !== "subprocess" || node.type === "subprocess",
              )
              .map(([value, label]) => (
                <option key={value} value={value}>
                  {label} ({value})
                </option>
              ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="node-duration">
            {type === "subprocess"
              ? `子流程总时长（${unitLabel(project?.simulation_unit || "day")}）`
              : `持续时间（${unitLabel(project?.simulation_unit || "day")}）`}
          </label>
          <input
            id="node-duration"
            type="number"
            min="0"
            step="0.1"
            value={duration}
            onChange={(event) => setDuration(event.target.value)}
            disabled={type !== "task" && type !== "subprocess"}
            placeholder={
              type === "subprocess"
                ? "例如 30；留空表示不限制"
                : "检测节点可留空"
            }
          />
        </div>
      </div>

      {node.type === "subprocess" ? (
        <div className="reliability-panel">
          <div className="reliability-formula">
            阶段故障率作用于该嵌套子流程的主任务；检测和维修期间暂停累计暴露，维修完成后清零。
          </div>
          <div className="field">
            <label htmlFor="node-lambda">
              阶段故障率 λ（次/{lambdaUnitLabel(project?.simulation_unit || "day")}）
            </label>
            <input
              id="node-lambda"
              type="number"
              min="0"
              step="any"
              value={lambdaInput}
              onChange={(event) => setLambdaInput(event.target.value)}
              placeholder="例如 0.001"
            />
          </div>
          <div className="field">
            <label htmlFor="stage-task">阶段主任务</label>
            <select
              id="stage-task"
              value={stageTaskInput}
              onChange={(event) => setStageTaskInput(event.target.value)}
            >
              <option value="">请选择</option>
              {collectSubflowTasks(node).map((task) => (
                <option key={task.id} value={task.id}>
                  {task.name}（{task.id}，持续 {task.duration ?? "未设置"}）
                </option>
              ))}
            </select>
          </div>
        </div>
      ) : node.type === "task" && moduleType === "test" ? (
        <div className="reliability-panel">
          <div className="field">
            <label htmlFor="node-detection">故障检测率 Ft（0 ~ 1）</label>
            <input
              id="node-detection"
              type="number"
              min="0"
              max="1"
              step="0.01"
              value={detectionInput}
              onChange={(event) => setDetectionInput(event.target.value)}
              placeholder="例如 0.8"
            />
          </div>
          <p className="help">
            检测节点保持零耗时，不提供检测耗时输入项。
          </p>
        </div>
      ) : node.type === "task" && isRepairNode(node) ? (
        <div className="notice">
          维修节点仅配置持续时间；维修耗时计入子流程总时长，但不计入阶段有效暴露时间。
        </div>
      ) : node.type === "task" ? (
        <div className="notice">
          普通任务仅配置持续时间；阶段故障率在所属子流程节点中配置。
        </div>
      ) : (
        <div className="reliability-placeholder">
          <span className="badge phase">不参与抽样</span>
          <h3>该节点不显示可靠性输入项</h3>
          <p>开始、判断、结束节点正常执行业务流程，不进行随机故障抽样。</p>
        </div>
      )}

      {error && <div className="form-error">{error}</div>}
      {reliabilityError && (
        <div className="form-error">{reliabilityError}</div>
      )}

      <div className="inspector-actions">
        <button
          type="button"
          className="button primary"
          onClick={applyAll}
          disabled={reliabilitySaving || reliabilityContext?.busy}
        >
          {reliabilitySaving ? "正在应用…" : "应用节点修改"}
        </button>
        <button
          type="button"
          className="button danger"
          onClick={() => {
            if (window.confirm(`删除节点「${node.name}」及其连接？`)) {
              onDelete(node.id);
            }
          }}
        >
          删除节点
        </button>
      </div>
    </div>
  );
}


function EdgeEditor({ edge, sourceNode, onUpdate, onDelete }) {
  const [kind, setKind] = useState(edge.kind);
  const [label, setLabel] = useState(edge.label || "");
  const [priority, setPriority] = useState(edge.priority ?? 0);
  const [subflowExit, setSubflowExit] = useState(edge.subflow_exit || "");
  const [condition, setCondition] = useState(
    edge.condition ? JSON.stringify(edge.condition, null, 2) : "",
  );
  const [error, setError] = useState("");

  const apply = () => {
    setError("");
    try {
      let parsedCondition = null;
      if (kind === "conditional") {
        if (!condition.trim()) throw new Error("条件出口必须填写 condition JSON");
        parsedCondition = JSON.parse(condition);
        if (typeof parsedCondition !== "object" || Array.isArray(parsedCondition)) {
          throw new Error("condition 必须是 JSON 对象");
        }
      }
      const numericPriority = Number(priority);
      if (!Number.isInteger(numericPriority)) {
        throw new Error("优先级必须是整数");
      }
      onUpdate({
        ...edge,
        kind,
        label,
        priority: numericPriority,
        condition: parsedCondition,
        subflow_exit: subflowExit || null,
      });
    } catch (err) {
      setError(err.message);
    }
  };

  return (
    <div className="inspector-body">
      <div className="inspector-heading">
        <span className="eyebrow">EDGE INSPECTOR</span>
        <h2>{edge.from} → {edge.to}</h2>
        <p>
          连接 <code>{edge.id}</code>
        </p>
      </div>

      <div className="field">
        <label>起点 / 终点</label>
        <div className="readonly-pair">
          <code>{edge.from}</code>
          <span>→</span>
          <code>{edge.to}</code>
        </div>
      </div>
      <div className="field-row">
        <div className="field">
          <label htmlFor="edge-kind">连接类型</label>
          <select
            id="edge-kind"
            value={kind}
            onChange={(event) => setKind(event.target.value)}
          >
            {Object.entries(EDGE_KIND_LABEL).map(([value, text]) => (
              <option key={value} value={value}>
                {text} ({value})
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="edge-priority">优先级</label>
          <input
            id="edge-priority"
            type="number"
            step="1"
            value={priority}
            onChange={(event) => setPriority(event.target.value)}
          />
        </div>
      </div>
      <div className="field">
        <label htmlFor="edge-label">显示标签</label>
        <input
          id="edge-label"
          value={label}
          onChange={(event) => setLabel(event.target.value)}
          placeholder="例如：合格 / 不合格 / 默认"
        />
      </div>
      {sourceNode?.type === "subprocess" && (
        <div className="field">
          <label htmlFor="edge-subflow-exit">子流程出口映射</label>
          <select
            id="edge-subflow-exit"
            value={subflowExit}
            onChange={(event) => setSubflowExit(event.target.value)}
          >
            <option value="">未指定</option>
            {(sourceNode.subflow?.end_node_ids || []).map((endId) => (
              <option key={endId} value={endId}>
                {endId}
              </option>
            ))}
          </select>
          <p className="help">
            父连接通过该字段指定从哪个子流程 end 出口返回。
          </p>
        </div>
      )}
      {kind === "conditional" && (
        <div className="field">
          <label htmlFor="edge-condition">条件表达式 JSON</label>
          <textarea
            id="edge-condition"
            rows={9}
            value={condition}
            onChange={(event) => setCondition(event.target.value)}
            placeholder='{"op":"eq","field":"attributes.inspection_passed","value":true}'
          />
          <p className="help">
            字段可使用 test_detected、last_test_detected、currently_failed、
            failure_count、repair_count、current_status、ever_failed、
            unavailable_time、attributes.* 或 node_visits.*。
            测试节点后的“故障”分支通常使用 test_detected = true。
          </p>
        </div>
      )}
      {error && <div className="form-error">{error}</div>}
      <div className="inspector-actions">
        <button type="button" className="button primary" onClick={apply}>
          应用连接修改
        </button>
        <button
          type="button"
          className="button danger"
          onClick={() => {
            if (window.confirm("删除这条连接？")) onDelete(edge.id);
          }}
        >
          删除连接
        </button>
      </div>
    </div>
  );
}

function formatCompactNumber(value, digits = 4) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return value;
  if (numeric === 0) return "0";
  if (Math.abs(numeric) >= 1000) {
    return Number(numeric.toPrecision(digits)).toString();
  }
  return numeric
    .toFixed(digits)
    .replace(/0+$/, "")
    .replace(/\.$/, "");
}

function collectInspectableNodes(nodes = [], prefix = "", result = []) {
  for (const node of nodes) {
    if (node.type === "task" || node.type === "subprocess") {
      result.push({
        id: node.id,
        name: node.name || node.id,
        type: TYPE_LABEL[node.type] || node.type,
        duration: node.duration,
        scope: prefix || "主流程",
      });
    }
    if (node.subflow?.nodes?.length) {
      collectInspectableNodes(node.subflow.nodes, node.name || node.id, result);
    }
  }
  return result;
}

function ProcessEditor({
  spec,
  onSelectNode,
  project,
  reliabilityByNode = {},
  activeNodeId,
}) {
  const inspectableNodes = collectInspectableNodes(spec.nodes);
  const currentUnit = unitLabel(project?.simulation_unit || "day");

  const parameterTag = (config) => {
    if (config?.detection_rate !== null && config?.detection_rate !== undefined) {
      return `Ft=${formatCompactNumber(config.detection_rate, 2)}`;
    }
    if (
      config?.participates &&
      config?.lambda !== null &&
      config?.lambda !== undefined
    ) {
      return `λ=${formatCompactNumber(config.lambda, 4)}`;
    }
    return "—";
  };

  return (
    <div className="inspector-body inspector-body-list">
      <div className="inspector-list">
        <table className="inspector-table">
          <thead>
            <tr>
              <th>模块名称</th>
              <th>时长</th>
              <th>故障率 / 检测率</th>
            </tr>
          </thead>
          <tbody>
            {inspectableNodes.map((item) => {
              const config = reliabilityByNode[item.id];
              return (
                <tr
                  key={item.id}
                  onClick={() => onSelectNode && onSelectNode(item.id)}
                  className={`${onSelectNode ? "is-clickable" : ""} ${
                    item.id === activeNodeId ? "active" : ""
                  }`}
                >
                  <td>
                    <span className="inspector-node-name">{item.name}</span>
                    <span className="inspector-node-type">
                      {item.scope} · {item.type}
                    </span>
                  </td>
                  <td>
                    <span className="param-tag">
                      {item.duration != null && item.duration !== ""
                        ? `${formatCompactNumber(
                            item.duration,
                            3,
                          )} ${currentUnit}`
                        : "—"}
                    </span>
                  </td>
                  <td>
                    <span className="param-tag">
                      {parameterTag(config)}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function Inspector({
  spec,
  processId,
  latestVersion,
  viewingVersion,
  versions,
  selectedNode,
  selectedNodePath = [],
  selectedEdge,
  reliabilityNode,
  reliabilityContext,
  reliabilityByNode = {},
  onUpdateNode,
  onDeleteNode,
  onUpdateEdge,
  onDeleteEdge,
  onUpdateProcess,
  onLoadVersion,
  onSaveReliability,
  project,
  initialTab = "business",
  onSelectNode,
  onClearSelection,
}) {
  const [lastSelectedId, setLastSelectedId] = useState(null);
  useEffect(() => {
    if (selectedNode) setLastSelectedId(selectedNode.id);
  }, [selectedNode]);

  const selectedEdgeSourceNode = selectedEdge
    ? findNode(spec, selectedEdge.from)?.node || null
    : null;
  const editingNode = Boolean(selectedNode);
  const editingEdge = Boolean(selectedEdge) && !editingNode;

  let kicker = "PROCESS INSPECTOR";
  let title = "模块参数检查列表";
  let subtitle = `${
    processId ? `流程 ${processId}` : "未保存草稿"
  } · 点击画布模块可编辑参数；点击空白处返回列表`;

  if (!spec) {
    kicker = "INSPECTOR";
    title = "等待流程";
    subtitle = "选择节点或连接后在此编辑属性。";
  } else if (selectedNode) {
    kicker = "NODE INSPECTOR";
    title = selectedNode.name;
    subtitle = `${TYPE_LABEL[selectedNode.type] || selectedNode.type} · ${
      selectedNode.id
    }${
      selectedNodePath.length > 0
        ? ` · ${selectedNodePath.join(" / ")}`
        : ""
    }`;
  } else if (editingEdge) {
    kicker = "EDGE INSPECTOR";
    title = "连接参数";
    subtitle = selectedEdge.id;
  }

  return (
    <aside className="inspector">
      <div className="inspector-head">
        <div className="inspector-head-text">
          <span className="eyebrow">{kicker}</span>
          <h2>{title}</h2>
          <p>{subtitle}</p>
        </div>
        {(editingNode || editingEdge) && (
          <button
            type="button"
            className="button compact"
            onClick={onClearSelection}
          >
            返回列表
          </button>
        )}
      </div>

      <div className="inspector-content">
        {!spec ? (
          <div className="inspector-empty">选择节点或连接后在此编辑属性。</div>
        ) : selectedNode ? (
          <NodeEditor
            key={`${selectedNode.id}-${selectedNode.name}-${selectedNode.type}-${selectedNode.duration ?? "none"}-${initialTab}`}
            node={selectedNode}
            spec={spec}
            onUpdate={onUpdateNode}
            onDelete={onDeleteNode}
            reliabilityNode={reliabilityNode}
            reliabilityContext={reliabilityContext}
            onSaveReliability={onSaveReliability}
            selectedNodePath={selectedNodePath}
            project={project}
            initialTab={initialTab}
          />
        ) : selectedEdge ? (
          <EdgeEditor
            key={`${selectedEdge.id}-${JSON.stringify(selectedEdge.condition)}`}
            edge={selectedEdge}
            sourceNode={selectedEdgeSourceNode}
            onUpdate={onUpdateEdge}
            onDelete={onDeleteEdge}
          />
        ) : (
          <ProcessEditor
            key={`${processId || "draft"}-${viewingVersion || 0}`}
            spec={spec}
            onSelectNode={onSelectNode}
            project={project}
            reliabilityByNode={reliabilityByNode}
            activeNodeId={lastSelectedId}
          />
        )}
      </div>
    </aside>
  );
}
