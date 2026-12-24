import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import AirportPanel from "./AirportPanel";
import "./airportProjects.css";

// The server scopes data by the two workspace capabilities. Only index projects
// this browser created, never enumerate other users' workspaces on the server.
const projectPrefix = "airport-project:";
const selectedKey = "airport-selected-project";
const originalKey = "airport-workspace-credentials";

function listProjects() {
  return Object.keys(localStorage).filter((key) => key.startsWith(projectPrefix))
    .map((key) => JSON.parse(localStorage.getItem(key))).sort((a, b) => a.created - b.created);
}

function remember(project) {
  localStorage.setItem(projectPrefix + project.id, JSON.stringify(project));
  localStorage.setItem(selectedKey, project.id);
  return { projects: listProjects(), active: project.id };
}

async function createProject(template = "training") {
  const { tokens } = await api.createAirportWorkspace(template);
  return remember({ id: crypto.randomUUID(), name: "训练飞行机务保障", created: Date.now(), tokens });
}

async function initialize() {
  const projects = listProjects();
  if (projects.length) {
    const saved = localStorage.getItem(selectedKey);
    return { projects, active: projects.find((item) => item.id === saved)?.id ?? projects[0].id };
  }
  const original = localStorage.getItem(originalKey);
  if (original) {
    const tokens = JSON.parse(original);
    return remember({ id: crypto.randomUUID(), name: "训练飞行机务保障", created: Date.now(), tokens });
  }
  return createProject();
}

export default function AirportProjects(props) {
  const request = useRef(null);
  const [directory, setDirectory] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    request.current ??= initialize();
    request.current.then(setDirectory).catch((failure) => setError(failure.message));
  }, []);
  if (!directory) return <p role="status">{error ? `项目加载失败：${error}` : "正在载入项目…"}</p>;
  const project = directory.projects.find((item) => item.id === directory.active);
  function recoverProject(projectId) {
    localStorage.removeItem(projectPrefix + projectId);
    localStorage.removeItem(originalKey);
    return createProject().then(setDirectory);
  }
  return <AirportPanel key={project.id} {...props} project={project} onStaleWorkspace={() => recoverProject(project.id)}
    projectControls={(disabled) => <ProjectControls project={project} projects={directory.projects}
      disabled={disabled} onChange={setDirectory} />} />;
}

function ProjectControls({ project, projects, disabled, onChange }) {
  const dialog = useRef(null);
  const [mode, setMode] = useState("");
  const [name, setName] = useState("");
  const [template, setTemplate] = useState("training");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  function open(action) {
    setError("");
    setMode(action);
    setName(action === "重命名" ? project.name : action === "复制" ? project.name + " 副本" : "");
    setTemplate("training");
    dialog.current.showModal();
  }
  async function save(event) {
    event.preventDefault();
    const title = name.trim();
    if (!title || pending) return;
    if (listProjects().some((p) => p.name === title && (mode !== "重命名" || p.id !== project.id))) {
      setError("项目名称已存在。");
      return;
    }
    setPending(true);
    try {
      let next = { ...project, name: title };
      if (mode !== "重命名") {
        const { tokens } = mode === "复制"
          ? await api.copyAirportWorkspace(project.tokens.model_development)
          : await api.createAirportWorkspace(template);
        next = { id: crypto.randomUUID(), created: Date.now(), name: title, tokens };
      }
      const updated = remember(next);
      dialog.current.close();
      onChange(updated);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(false);
    }
  }
  return <div className="airport-projects">
    <label>项目
      <select aria-label="切换项目" disabled={disabled || pending} value={project.id} onChange={(e) => {
        const active = e.target.value;
        localStorage.setItem(selectedKey, active);
        onChange({ projects: listProjects(), active });
      }}>
        {projects.map((p) => <option value={p.id} key={p.id}>{p.name}</option>)}
      </select>
    </label>
    {["新建", "复制", "重命名"].map((action) => <button key={action} type="button"
      className="button compact" disabled={disabled || pending} onClick={() => open(action)}>{action}</button>)}
    <dialog ref={dialog} aria-labelledby="project-action" onCancel={(e) => { if (pending) e.preventDefault(); }}>
      <form onSubmit={save}>
        <h2 id="project-action">{mode}项目</h2>
        <label>项目名称<input autoFocus value={name} onChange={(e) => setName(e.target.value)} /></label>
        {mode === "新建" && <label>起始流程
          <select value={template} onChange={(e) => setTemplate(e.target.value)}>
            <option value="training">训练飞行机务保障 · 18 个岗位</option>
            <option value="basic">基础任务保障 · 不预设岗位</option>
          </select>
        </label>}
        {mode === "复制" && <p>复制已应用的模型和流程图。新项目的实验历史和助手对话为空。</p>}
        {error && <p role="alert" className="airport-error">{error}</p>}
        <footer>
          <button type="button" className="button" disabled={pending} onClick={() => dialog.current.close()}>取消</button>
          <button className="button primary" disabled={pending || !name.trim()}>{pending ? "保存中…" : "确定"}</button>
        </footer>
      </form>
    </dialog>
  </div>;
}
