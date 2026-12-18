import { useState } from "react";
import { SelectField } from "./AirportProperties";
import { nextStageId, stageGroups, suggestedHandoff } from "./workflowStages";

const phaseOptions = (groups) => groups.map((g, index) => [g.id, `${String(index + 1).padStart(2, "0")} · ${g.name}`]);
const positions = (items) => [...items.map((item, index) => [index + 1, `第 ${index + 1} 位 · ${item.name} 之前`]),
  [items.length + 1, `第 ${items.length + 1} 位 · 末尾`]];

export function NewStage({ flow, object, submit }) {
  const groups = stageGroups(flow);
  const isPhase = object.kind === "new-phase";
  const [phase, setPhase] = useState(object.phase ?? groups[0].id);
  const items = isPhase ? groups : groups.find((g) => g.id === phase).steps;
  const [name, setName] = useState("");
  const [position, setPosition] = useState(object.position ?? items.length + 1);
  const [edge, setEdge] = useState(null);
  const operations = new Map(flow.nodes.flatMap((node) => [node, ...(node.operations ?? [])]).map((n) => [n.id, n.name]));
  const links = flow.edges.filter((e) => e.port !== "info");
  const suggested = !isPhase && suggestedHandoff(groups, links, phase, position);
  const edgeId = edge ?? suggested?.id ?? "";
  const id = nextStageId(flow, isPhase);
  function create(event) {
    event.preventDefault();
    const common = { id, name: name.trim(), position };
    submit(isPhase ? { ...common, action: "add_phase" } : { ...common, action: "add_step", phase, edge_id: edgeId });
  }
  return <form className="stage-form" onSubmit={create}>
    <label className="airport-field">{isPhase ? "阶段名称" : "小阶段名称"}
      <input value={name} required onChange={(e) => setName(e.target.value)} />
    </label>
    {!isPhase && <SelectField label="所属阶段" value={phase} options={phaseOptions(groups)} onChange={(value) => {
      setPhase(value);
      setPosition(groups.find((g) => g.id === value).steps.length + 1);
      setEdge(null);
    }} />}
    <SelectField label="插入位置" value={position} options={positions(items)}
      onChange={(value) => { setPosition(Number(value)); setEdge(null); }} />
    {!isPhase && <>
      <SelectField label="仿真插入点" value={edgeId} onChange={setEdge}
        options={[["", "请选择执行交接线"], ...links.map((e) => [e.id,
          `${e.source} ${operations.get(e.source)} → ${e.target} ${operations.get(e.target)} · ${e.label || e.id}`])]} />
      <p>{!edgeId && "请选择要插入的执行交接线。"}新步骤保留原有交接条件，默认等待 0 分钟，可在小阶段中修改。</p>
    </>}
    <button type="submit" className="button primary" disabled={!name.trim() || (!isPhase && !edgeId)}>加入草稿</button>
  </form>;
}

function DeleteStage({ flow, groups, item, isPhase, submit, cancel }) {
  const [target, setTarget] = useState("");
  const hasNotes = isPhase && flow.roles.some((role) => Object.hasOwn(role.activities, item.id));
  const simple = item.op === "step" && !item.operations?.length && flow.edges.filter((e) => e.source === item.id).length === 1;
  const transfer = isPhase ? Boolean(item.steps.length || hasNotes) : !simple;
  const candidates = isPhase ? phaseOptions(groups) :
    groups.flatMap((g) => g.steps.map((node) => [node.id, `${node.id} ${node.name} · ${g.name}`]));
  const options = candidates.filter(([id]) => id !== item.id);
  const message = isPhase
    ? (transfer ? `所含 ${item.steps.length} 个小阶段和岗位事项将移至承接阶段末尾，已有分工和连线保留。` : "该阶段为空。")
    : `将清除此小阶段的 ${Object.keys(item.participants).length} 条岗位职责。` + (simple
      ? `删除该步骤及其 ${item.minutes} 分钟等待，前后连线自动接续。`
      : "仿真动作及交接关系保留在承接小阶段中，可再次拆出。");
  return <div className="stage-delete">
    <strong>删除「{item.name}」？</strong>
    <p>{message}</p>
    {transfer && <SelectField label={isPhase ? "承接阶段" : "承接小阶段"} value={target} onChange={setTarget}
      options={[["", "请选择承接位置"], ...options]} />}
    <div className="stage-buttons">
      <button type="button" className="button stage-danger" disabled={transfer && !target}
        onClick={() => submit({ action: isPhase ? "delete_phase" : "delete_step", id: item.id, ...(transfer && { move_to: target }) })}>
        确认删除
      </button>
      <button type="button" className="button" onClick={cancel}>取消</button>
    </div>
  </div>;
}

export function StageControls({ flow, object, submit, onSelect, phasesOnTop }) {
  const groups = stageGroups(flow);
  const isPhase = object.kind === "flow-phase";
  const node = isPhase ? null : flow.nodes.find((item) => item.id === object.id);
  const group = groups.find((g) => g.id === (isPhase ? object.id : node.phase));
  const item = isPhase ? group : node;
  const siblings = isPhase ? groups : group.steps;
  const index = siblings.indexOf(item);
  const [deleting, setDeleting] = useState(false);
  const canDelete = (isPhase ? flow.phases : flow.nodes).length > 1;
  function move(position) {
    submit(isPhase ? { action: "move_phase", id: item.id, position } :
      { action: "move_step", id: item.id, phase: group.id, position });
  }
  return <div className="stage-controls">
    {!isPhase && <SelectField label="所属阶段" value={group.id} options={phaseOptions(groups)}
      onChange={(phase) => submit({ action: "move_step", id: item.id, phase,
        position: groups.find((g) => g.id === phase).steps.length + 1 })} />}
    <div className="stage-buttons">
      <span>第 {index + 1} / {siblings.length} 位</span>
      <button type="button" className="button" disabled={!index} onClick={() => move(index)}>{phasesOnTop ? "左移" : "上移"}</button>
      <button type="button" className="button" disabled={index === siblings.length - 1} onClick={() => move(index + 2)}>{phasesOnTop ? "右移" : "下移"}</button>
    </div>
    <p>调整图中位置会保留编号与分工，仿真仍按连线执行。</p>
    <div className="stage-buttons">
      <button type="button" className="button"
        onClick={() => onSelect({ kind: "new-step", phase: group.id, position: isPhase ? group.steps.length + 1 : index + 2 })}>
        {isPhase ? "在此阶段新增小阶段" : phasesOnTop ? "在右侧新增小阶段" : "在下方新增小阶段"}
      </button>
      {!deleting && <button type="button" className="button stage-danger" disabled={!canDelete} onClick={() => setDeleting(true)}>
        {isPhase ? "删除阶段" : "删除小阶段"}
      </button>}
    </div>
    {!canDelete && <p>仿真至少需要一个{isPhase ? "阶段" : "小阶段"}承接执行动作。</p>}
    {deleting && <DeleteStage flow={flow} groups={groups} item={item} isPhase={isPhase} submit={submit} cancel={() => setDeleting(false)} />}
    {isPhase && <p>{group.steps.length ? `包含 ${group.steps.length} 个小阶段，移动阶段时会一起移动。` : "这一阶段尚未添加小阶段。"}</p>}
    {node?.operations.map((op) => <div className="stage-buttons" key={op.id}>
      <span>承接 {op.id} · {op.name}</span>
      <button type="button" className="button" onClick={() => submit({
        action: "restore_step", id: op.id, phase: group.id, position: index + 2,
      })}>拆为小阶段</button>
    </div>)}
  </div>;
}
