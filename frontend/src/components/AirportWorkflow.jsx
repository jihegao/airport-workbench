import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { NumberField, SelectField } from "./AirportProperties";
import { stageEdges, stageGroups } from "./workflowStages";
import "./airportWorkflow.css";

const actionNames = {
  receive: "接收任务", assign: "选择合格飞机", support: "班组排程与作业", join: "全机齐套判断",
  fly: "派飞与任务计时", monitor: "逐机监控", repair: "故障维修与验收", check: "飞后检查",
  service: "后续保障", release: "恢复可用", outcome: "任务结算", review: "汇总讲评",
  step: "流程步骤", hold: "阻塞至超期",
};
const fieldNames = {
  support_round: "已保障次数", time: "当前时间", priority: "任务优先级", window_remaining: "窗口剩余分钟", aircraft_count: "需求架数",
  task_id: "任务", aircraft_id: "机号", capability: "能力", support_requirement: "保障要求", status: "任务状态", sorties: "已飞架次",
};
const comparisons = { eq: "=", ne: "≠", gt: ">", ge: "≥", lt: "<", le: "≤" };

function condition(edge) {
  return edge.when.map(({ field, op, value }) => `${fieldNames[field]} ${comparisons[op]} ${value}`).join(" 且 ");
}

export function WorkflowFields({ flow, id, params, edit }) {
  const node = flow.nodes.find((item) => item.id === id);
  const roles = new Map(flow.roles.map((role) => [role.id, role.name]));
  const nodes = new Map(flow.nodes.flatMap((item) => [item, ...item.operations]).map((item) => [item.id, item.name]));
  const owned = new Set([id, ...node.operations.map((op) => op.id)]);
  return <>
    <strong>{id} · {actionNames[node.op]}</strong>
    <label className="airport-field">执行说明<textarea rows="2" value={params.detail} onChange={(e) => edit({ detail: e.target.value })} /></label>
    {["step", "support", "repair"].includes(node.op) &&
      <NumberField label={node.op === "step" ? "等待时间（分，不占班组）" : "追加班组用时（分）"}
        min={0} step="any" value={params.minutes} onChange={(minutes) => edit({ minutes })} />}
    {node.op === "assign" && <SelectField label="候选飞机基础顺序" value={node.select_by ?? "id"}
      options={[["id", "机号"], ["least_sorties", "架次少优先"], ["shortest_preparation", "准备时间短优先"]]}
      onChange={(select_by) => edit({ select_by })} />}
    {node.op === "check" && <label><input type="checkbox" checked={node.allow_deferral !== false}
      onChange={(e) => edit({ allow_deferral: e.target.checked })} /> 满足模型条件时允许递延</label>}
    {node.op === "service" && <SelectField label="飞后作业策略" value={node.service_mode ?? "same_day"}
      options={[["same_day", "按当日适配任务判断"], ["turnaround", "再次出动准备"], ["servicing", "飞行后保障"]]}
      onChange={(service_mode) => edit({ service_mode })} />}
    <strong>岗位分工</strong>
    {Object.entries(node.participants).map(([key, action]) => <div key={key}>
      {roles.get(key)}<p>{action}</p>
    </div>)}
    <strong>交接与条件</strong>
    {flow.edges.filter((edge) => owned.has(edge.source) || owned.has(edge.target)).map((edge) => (
      <div key={edge.id}>{nodes.get(edge.source)} → {nodes.get(edge.target)}
        <p>{[edge.label, condition(edge), edge.port === "info" && "仅汇总记录"].filter(Boolean).join(" · ")}</p>
      </div>
    ))}
    <p>点击岗位与小阶段的交叉格可编辑分工。调整连线可直接告诉模型开发助手。</p>
  </>;
}

// Adjacent steps connect directly. Branches and returns use the space between
// the stage and the step numbers, sharing a track only when they don't overlap.
function edgeTracks(edges, nodes) {
  const index = new Map(nodes.map((node, i) => [node.id, i]));
  const tracks = [];
  const routes = edges.map((edge) => {
    const a = index.get(edge.source);
    const b = index.get(edge.target);
    if (b === a + 1 && edge.port !== "info") return 0;
    const start = Math.min(a, b);
    const end = Math.max(a, b);
    let track = tracks.find((ranges) => ranges.every(([lo, hi]) => hi < start || lo > end));
    if (!track) {
      track = [];
      tracks.push(track);
    }
    track.push([start, end]);
    return tracks.indexOf(track) + 1;
  });
  return { routes, width: 10 + tracks.length * 6 };
}

const strokes = { main: "#8297aa", alert: "#b25b1a", info: "#8192a4", active: "#2455e5", used: "#08786c" };

function Connections({ board, edges, routes, selected, visited, roleNodes, phasesOnTop }) {
  const prefix = useId().replaceAll(":", "");
  const rail = useRef(null);
  const [boxes, setBoxes] = useState(new Map());
  useEffect(() => {
    const table = board.current;
    const cells = [...table.querySelectorAll("[data-node]")];
    function measure() {
      // The rail shares the frozen axis with the step headers, so scrolling
      // moves both endpoints and the SVG together without a scroll handler.
      const { top, left } = rail.current.getBoundingClientRect();
      table.parentElement.style.setProperty("--header", `${table.tHead.offsetHeight}px`);
      setBoxes(new Map(cells.map((cell) => {
        const box = cell.querySelector(".flow-index").getBoundingClientRect();
        return [cell.dataset.node, {
          left: box.left - left, right: box.right - left, x: box.left - left + box.width / 2,
          top: box.top - top, bottom: box.bottom - top, y: box.top - top + box.height / 2,
        }];
      })));
    }
    const observer = new ResizeObserver(measure);
    observer.observe(table);
    cells.forEach((cell) => observer.observe(cell));
    measure();
    return () => observer.disconnect();
  }, [board, edges, routes.length, phasesOnTop]);
  return <div ref={rail} className="flow-rail" aria-hidden="true">
    <svg className="flow-connections">
      <defs>{Object.entries(strokes).map(([kind, color]) => (
        <marker key={kind} id={prefix + kind} markerWidth="5" markerHeight="5" refX="5" refY="2.5" orient="auto">
          <path d="M0 0L5 2.5L0 5Z" fill={color} />
        </marker>
      ))}</defs>
      {edges.map((edge, i) => {
        const a = boxes.get(edge.source);
        const b = boxes.get(edge.target);
        if (!a || !b) return null;
        const offset = 5 + routes[i] * 6;
        let path;
        if (phasesOnTop) {
          path = !routes[i] ? `M${a.right} ${a.y}H${b.left}`
            : `M${a.x - 5} ${a.top}V${a.top - offset}H${b.x + 5}V${b.top}`;
        } else {
          path = !routes[i] ? `M${a.x} ${a.bottom}V${b.top}`
            : `M${a.left} ${a.y - 5}H${a.left - offset}V${b.y + 5}H${b.left}`;
        }
        const active = [edge.source, edge.target].some((id) => selected === id || roleNodes?.has(id));
        const info = edge.port === "info";
        const kind = active ? "active" : visited?.has(edge.id) ? "used" : info ? "info" :
          ["fault", "expired"].includes(edge.port) ? "alert" : "main";
        return <path key={edge.id} data-edge={edge.id} d={path} opacity={(selected || roleNodes) && !active ? .24 : 1}
          stroke={strokes[kind]} strokeWidth={active ? 2 : 1.4} fill="none"
          strokeDasharray={info ? "4 3" : undefined} markerEnd={`url(#${prefix + kind})`} />;
      })}
    </svg>
  </div>;
}

function Step({ node, edges, visits, hit, selected, onSelect }) {
  return <button type="button" className="flow-node" data-node={node.id} data-hit={hit}
    aria-pressed={selected} title={node.detail || actionNames[node.op]}
    onClick={() => onSelect({ kind: "flow", id: node.id, label: node.name })}>
    <span className="flow-index">{node.id}</span>
    <span className="flow-step-text">
      <strong>{node.name}</strong>
      {!!node.operations?.length && <span className="flow-owned">含 {node.operations.length} 项承接动作</span>}
      <span className="flow-handoffs">
        {edges.map((edge) => <span key={edge.id} data-port={edge.port}
          title={[edge.label, condition(edge)].filter(Boolean).join(" · ")}>
          {edge.label || condition(edge) || "交接"}
          <svg width="14" height="10" viewBox="0 0 14 10" aria-label="转至" role="img">
            <path d="M1 5H13" stroke="currentColor" strokeDasharray={edge.port === "info" ? "3 2" : undefined} />
            <path d="M9 1L13 5L9 9" fill="none" stroke="currentColor" />
          </svg>
          {edge.target}
        </span>)}
      </span>
      {(visits || node.minutes > 0 || node.op === "hold") && <span className="flow-foot">
        {node.minutes > 0 && <span>{node.op === "step" ? "等待" : "追加"} {node.minutes} 分</span>}
        {node.op === "hold" && <span>阻塞至超期</span>}
        {visits && <span>经过 {visits.get(node.id) ?? 0} 次</span>}
      </span>}
    </span>
  </button>;
}

function Duty({ node, phase, role, compact, selected, replay, onSelect, onPreview }) {
  const action = Object.hasOwn(node.participants, role.id) ? node.participants[role.id] : "";
  const label = `${phase.name} · ${node.id} ${node.name}`;
  const description = `${label} · ${role.name} · ${action || (replay ? "无分工" : "填写职责")}`;
  const show = compact && action ? () => onPreview({ roleId: role.id, step: node.id }) : undefined;
  const hide = show && (() => onPreview(null));
  return <button type="button" className="flow-duty" data-step={node.id} data-role={role.id}
    data-assigned={Boolean(action)} aria-pressed={selected} aria-label={description} title={show ? undefined : description}
    onMouseEnter={show} onMouseLeave={hide} onFocus={show} onBlur={hide}
    disabled={replay && !action}
    onClick={() => onSelect(replay ? { kind: "flow", id: node.id } : { kind: "flow-duty", id: node.id, roleId: role.id, label })}>
    {action && (compact ?
      <svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        <rect x="3" y="1.5" width="12" height="15" rx="2" /><path d="M6 5.5h6M6 9h6M6 12.5h4" />
      </svg> : action)}
    {!action && !replay && <svg className="flow-plus" width="16" height="16" aria-hidden="true">
      <path d="M8 2V14M2 8H14" stroke="currentColor" strokeWidth="1.5" />
    </svg>}
  </button>;
}

function RoleName({ role, compact }) {
  const split = role.name.indexOf("（");
  if (!compact || split <= 0) return <span>{role.name || role.id}</span>;
  return <span>{role.name.slice(0, split)}<span className="flow-role-note">{role.name.slice(split)}</span></span>;
}

function moveDuty(event) {
  if (!event.target.matches(".flow-duty") || event.altKey || event.metaKey || event.ctrlKey) return;
  const moves = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
  if (!Object.hasOwn(moves, event.key)) return;
  const [dy, dx] = moves[event.key];
  const row = event.target.closest("tr");
  const col = [...row.querySelectorAll(".flow-duty")].indexOf(event.target);
  const rows = [...event.currentTarget.querySelectorAll("tr[data-step-row], tr[data-role-row]")];
  const next = rows[rows.indexOf(row) + dy]?.querySelectorAll(".flow-duty")[col + dx];
  if (next) {
    event.preventDefault();
    next.focus();
  }
}

function PhaseHeading({ phase, index, selected, onSelect, replay, phasesOnTop }) {
  const label = <>
    <small>{String(index + 1).padStart(2, "0")}</small>
    {!phasesOnTop && phase.name.endsWith("阶段") ? <>{phase.name.slice(0, -2)}<span>阶段</span></> : phase.name}
  </>;
  const span = phase.steps.length || 1;
  const title = phasesOnTop ? <span className="flow-stage-title">{label}</span> : label;
  return <th className="flow-stage" {...(phasesOnTop
    ? { scope: "colgroup", colSpan: span, "data-phase": phase.id }
    : { scope: "rowgroup", rowSpan: span })}>
    <div>{replay ? title : <button type="button" aria-label={`编辑阶段 ${phase.name}`} aria-pressed={selected}
      onClick={() => onSelect({ kind: "flow-phase", id: phase.id })}>{title}</button>}</div>
  </th>;
}

export default function AirportWorkflow({
  flow, selected, selectedRole, selectedPhase, onSelect, snapshot, tasks, taskId, onTask, phasesOnTop = true, onTranspose,
}) {
  const board = useRef(null);
  const [roleId, setRole] = useState("");
  const [compact, setCompact] = useState(true);
  const [preview, setPreview] = useState(null);
  const previewRole = preview && flow.roles.find((item) => item.id === preview.roleId);
  const previewAction = previewRole && flow.nodes.find((node) => node.id === preview.step)?.participants[preview.roleId];
  const role = flow.roles.find((item) => item.id === roleId);
  const roleNodes = role && new Set(flow.nodes.filter((n) => Object.hasOwn(n.participants, roleId)).map((n) => n.id));
  const groups = stageGroups(flow);
  const edges = useMemo(() => stageEdges(flow), [flow.nodes, flow.edges]);
  const { routes, width } = edgeTracks(edges, groups.flatMap((phase) => phase.steps));
  const replay = Boolean(snapshot);
  const hasRoles = flow.roles.length > 0;
  const focusRole = selectedRole ?? role?.id;

  const columns = groups.flatMap((phase) => phase.steps.length
    ? phase.steps.map((node) => ({ phase, node }))
    : [{ phase, node: null }]);

  useLayoutEffect(() => {
    const table = board.current;
    const area = table.parentElement;
    const bounds = area.getBoundingClientRect();
    const top = table.tHead.getBoundingClientRect().bottom;
    const left = table.querySelector(".flow-step-head").getBoundingClientRect().right;
    function reveal(element, across) {
      if (!element) return;
      const box = element.getBoundingClientRect();
      const start = across ? box.left : box.top;
      const edge = across ? left : top;
      const end = across ? bounds.left + area.clientWidth : bounds.top + area.clientHeight;
      const size = across ? box.width : box.height;
      if (start < edge || start + size > end) {
        area[across ? "scrollLeft" : "scrollTop"] += start - edge - Math.max(0, (end - edge - size) / 2);
      }
    }
    if (selectedPhase) {
      const group = [...table.querySelectorAll("[data-phase]")].find((el) => el.dataset.phase === selectedPhase);
      reveal(phasesOnTop ? group : group?.rows[0], phasesOnTop);
    } else if (selected) {
      reveal([...table.querySelectorAll("[data-node]")].find((el) => el.dataset.node === selected), phasesOnTop);
    }
    if (focusRole) {
      reveal([...table.querySelectorAll("[data-role-header]")].find((el) => el.dataset.roleHeader === focusRole), !phasesOnTop);
    }
  }, [selectedPhase, selected, focusRole, flow.nodes, flow.phases, phasesOnTop, compact]);

  const connections = <Connections board={board} edges={edges} routes={routes} selected={selected}
    visited={snapshot?.visitedEdges} roleNodes={roleNodes} phasesOnTop={phasesOnTop} />;

  const corner = <th className="flow-step-head" scope="col" rowSpan={phasesOnTop ? 2 : undefined}>
    {phasesOnTop ? "流程岗位" : "小阶段"}
    <span>{phasesOnTop ? `${flow.roles.length} 个岗位 · ${flow.nodes.length} 个小阶段` : `共 ${flow.nodes.length} 步`}</span>
    {compact && hasRoles && <span className="flow-preview-hint">悬停蓝色格查看职责</span>}
    {compact && previewAction && <div className="flow-preview">
      <strong>{preview.step} · {previewRole.name}</strong>
      <span>{previewAction}</span>
    </div>}
  </th>;

  function roleHeader(item) {
    return <th scope={phasesOnTop ? "row" : "col"} key={item.id} data-role-header={item.id} data-match={item.id === focusRole}>
      <button type="button" className="flow-role" title={[item.name, item.responsibility].filter(Boolean).join(" · ")}
        aria-label={`${replay ? "追踪" : "编辑"}岗位 ${item.id} ${item.name}`}
        onClick={() => replay ? setRole(item.id === roleId ? "" : item.id)
          : onSelect({ kind: "flow-role", id: item.id, label: item.name })}>
        <small>{item.id}</small>
        <RoleName role={item} compact={compact} />
      </button>
    </th>;
  }

  function phaseHeader(phase, index) {
    return <PhaseHeading key={phase.id} phase={phase} index={index} selected={selectedPhase === phase.id}
      onSelect={onSelect} replay={replay} phasesOnTop={phasesOnTop} />;
  }

  function stepHeader(phase, node, rail) {
    return <th className={node ? "flow-step" : "flow-step flow-empty"} scope={phasesOnTop ? "col" : "row"}
      key={node ? "node-" + node.id : "empty-" + phase.id} data-step-phase={phase.id}
      data-phase-end={phasesOnTop && (!node || phase.steps.at(-1) === node)}>
      {rail}
      {node ? <Step node={node} edges={edges.filter((edge) => edge.source === node.id)}
        selected={selected === node.id} visits={snapshot?.visits} hit={roleNodes?.has(node.id)} onSelect={onSelect} />
        : replay ? "暂无小阶段" : <button type="button" aria-label={`在${phase.name}新增小阶段`}
          onClick={() => onSelect({ kind: "new-step", phase: phase.id })}>新增小阶段</button>}
    </th>;
  }

  function dutyCell(phase, node, item) {
    return <td key={phasesOnTop ? "node-" + node.id : item.id} data-match={item.id === focusRole}
      data-phase-end={phasesOnTop && phase.steps.at(-1) === node} data-active={selected === node.id}>
      <Duty node={node} phase={phase} role={item} compact={compact} replay={replay} onPreview={setPreview}
        selected={selectedRole === item.id && selected === node.id} onSelect={onSelect} />
    </td>;
  }

  return <div className="airport-flow">
    <div className="flow-tools">
      {hasRoles && <>
        <label>岗位追踪
          <select value={role?.id ?? ""} onChange={(e) => {
            setRole(e.target.value);
            if (!e.target.value) board.current.parentElement[phasesOnTop ? "scrollTop" : "scrollLeft"] = 0;
          }}>
            <option value="">全部岗位（{flow.roles.length}）</option>
            {flow.roles.map((item) => <option value={item.id} key={item.id}>{item.name || item.id}</option>)}
          </select>
        </label>
        <div className="flow-density" role="group" aria-label="职责显示">
          <button type="button" aria-pressed={compact} onClick={() => setCompact(true)}>岗位总览</button>
          <button type="button" aria-pressed={!compact} onClick={() => setCompact(false)}>职责全文</button>
        </div>
      </>}
      <button type="button" className="flow-transpose" aria-pressed={!phasesOnTop}
        title={phasesOnTop ? "将岗位放到顶部，阶段放到左侧" : "将阶段放到顶部，岗位放到左侧"}
        onClick={() => { setPreview(null); onTranspose(); }}>
        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor"
          strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M2 5h11m-3-3 3 3-3 3M5 3v11m-3-3 3 3 3-3" />
        </svg>
        行列对调
      </button>
      {snapshot && <label>任务追踪
        <select value={taskId} onChange={(e) => onTask(e.target.value)}>
          <option value="">全部任务</option>
          {tasks.map((task) => <option key={task.id}>{task.id}</option>)}
        </select>
      </label>}
      <span>{role ? [role.responsibility, `参与 ${roleNodes.size} 个小阶段`].filter(Boolean).join(" · ") :
        replay ? "绿色连线表示已经通过，点击小阶段筛选事件" :
        hasRoles ? "点名称编辑，点格子填职责" : "点击「新增流程岗位」添加首个岗位，也可告诉模型开发助手。"}</span>
    </div>
    {snapshot?.readiness.length > 0 && <div className="flow-readiness">
      <strong>已就绪 {snapshot.readiness.filter((item) => item.ready).length} / {tasks.find((t) => t.id === taskId).aircraft_count} 架</strong>
      {snapshot.readiness.map((item) => <button key={item.id} type="button" disabled={!item.step}
        className="button compact" onClick={() => onSelect({ kind: "flow", id: item.step })}>
        {item.id} · {item.status}
      </button>)}
    </div>}
    <div key={String(phasesOnTop)} className="flow-scroll" role="region" aria-label={flow.name} tabIndex={0}
      data-phases-top={phasesOnTop} data-compact={compact && hasRoles}
      style={{ "--role-count": flow.roles.length, "--step-count": columns.length, "--rail": `${width}px`,
        "--single-count": groups.filter((phase) => phase.steps.length < 2).length }}>
      {!phasesOnTop && connections}
      <table className="flow-board" ref={board} aria-label={flow.name} onKeyDown={!replay ? moveDuty : undefined}>
        {phasesOnTop ? <>
          <colgroup><col className="flow-role-column" /></colgroup>
          {groups.map((phase) => <colgroup key={phase.id} span={phase.steps.length || 1} />)}
          <thead>
            <tr>{corner}{groups.map(phaseHeader)}</tr>
            <tr>{columns.map(({ phase, node }, i) => stepHeader(phase, node, i === 0 && connections))}</tr>
          </thead>
          <tbody>
            {flow.roles.map((item) => (
              <tr key={item.id} data-role-row={item.id}>
                {roleHeader(item)}
                {columns.map(({ phase, node }) => node ? dutyCell(phase, node, item)
                  : <td key={"empty-" + phase.id} className="flow-blank" data-phase-end />)}
              </tr>
            ))}
          </tbody>
        </> : <>
          <thead><tr>
            <th className="flow-stage-head" scope="col">阶段</th>
            {corner}
            {flow.roles.map(roleHeader)}
          </tr></thead>
          {groups.map((phase, p) => (
            <tbody key={phase.id} data-phase={phase.id}>
              {phase.steps.length === 0 && <tr>
                {phaseHeader(phase, p)}
                {stepHeader(phase, null)}
                {hasRoles && <td colSpan={flow.roles.length} />}
              </tr>}
              {phase.steps.map((node, i) => (
                <tr key={node.id} data-step-row={node.id}>
                  {i === 0 && phaseHeader(phase, p)}
                  {stepHeader(phase, node)}
                  {flow.roles.map((item) => dutyCell(phase, node, item))}
                </tr>
              ))}
            </tbody>
          ))}
        </>}
      </table>
    </div>
  </div>;
}
