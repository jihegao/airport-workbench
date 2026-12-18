import { useEffect, useImperativeHandle, useRef, useState } from "react";

import { api } from "../api";
import ChatMarkdown from "./ChatMarkdown";

const assistantProfiles = {
  model_development: {
    title: "模型开发助手",
    action: "解释模型",
    prompt: "请检查机场运行模型，解释泳道协作与参数关系，并给出可由建模人员确认的模型修改建议。",
    placeholder: "例如，在 05 和 06 之间新增小阶段「单机复核」，由专业师负责并应用",
  },
  experiment_analysis: {
    title: "实验分析助手",
    action: "解读实验",
    prompt: "请基于当前机场模型和仿真轨迹分析实验结果，说明任务完成、机群状态及保障排程的原因。",
    placeholder: "例如：记录回放，运行 100 个样本并解读结果",
  },
};

const conversationCommands = new Set(["/new", "/sessions", "/archive"]);

function ConversationList({ id, sessions, current, disabled, onSelect, onNew, onArchive, onClose }) {
  const list = useRef(null);
  useEffect(() => { list.current?.focus(); }, []);
  return (
    <section id={id} ref={list} className="airport-conversation-list" aria-label="助手会话" tabIndex={-1}
      onKeyDown={(event) => { if (event.key === "Escape") onClose(); }}>
      <div className="airport-conversation-actions">
        <button className="button compact" type="button" disabled={disabled} onClick={onNew}>新建会话</button>
        <button className="button compact" type="button" disabled={disabled || current.archived_at}
          onClick={onArchive}>归档当前会话</button>
      </div>
      <ul>
        {sessions.map(({ id: sessionId, title, archived_at }) => (
          <li key={sessionId}>
            <button type="button" aria-current={sessionId === current.id ? "true" : undefined}
              onClick={() => onSelect(sessionId)} disabled={disabled}>
              <span>{title}</span>
              {archived_at && <small>已归档</small>}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function AirportAgent({ role, token, runId, sampleIndex, hasReplay, phasesOnTop, onWorkspaceChange, ref }) {
  const profile = assistantProfiles[role];
  const prompt = role === "experiment_analysis" && !hasReplay
    ? "请结合当前推演的结果指标和实验设置分析结果，说明使用可用度、出动表现和保障资源占用。"
    : profile.prompt;
  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState([]);
  const [conversation, setConversation] = useState(null);
  const [sessions, setSessions] = useState(null);
  const [managing, setManaging] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const session = useRef(null);
  const stream = useRef(null);
  const chat = useRef(null);
  const sending = useRef(false);
  const changingConversation = useRef(false);
  const proposal = useRef(null);
  const workspaceChange = useRef(onWorkspaceChange);
  const archived = Boolean(conversation?.archived_at);
  const command = question.trim();
  const canManage = ready && !busy && !managing;
  const title = conversation?.title === "新对话"
    ? messages.find((message) => message.role === "user")?.text.trim().replace(/\s+/g, " ").slice(0, 48) || "新对话"
    : conversation?.title;

  useEffect(() => { workspaceChange.current = onWorkspaceChange; }, [onWorkspaceChange]);

  useImperativeHandle(ref, () => ({
    requestFill(message, displayMessage) {
      if (archived) throw new Error("已归档的会话只能查看，请新建或切换会话后再填参。");
      if (!ready || sending.current || changingConversation.current) {
        throw new Error("助手尚未就绪或正在处理另一条消息。");
      }
      return new Promise((resolve, reject) => {
        void ask(message, { resolve, reject, text: "", displayMessage });
      });
    },
  }));

  useEffect(() => {
    if (!token) return;
    let active = true;
    api.getAirportConversation(token).then((conversation) => {
      if (!active) return;
      showConversation(conversation);
      setReady(true);
    }).catch((failure) => {
      if (active) setError(`对话恢复失败：${failure.message}`);
    });
    return () => {
      active = false;
      stream.current?.close();
    };
  }, [token]);
  useEffect(() => {
    if (chat.current) chat.current.scrollTop = chat.current.scrollHeight;
  }, [messages, error]);

  function showConversation(snapshot) {
    stream.current?.close();
    stream.current = null;
    session.current = null;
    setConversation(snapshot.conversation);
    setMessages(snapshot.messages.map((message) => ({ ...message, complete: true })));
    sending.current = snapshot.busy;
    setBusy(snapshot.busy);
    if (snapshot.session_id) openStream(snapshot.session_id, snapshot.after_event);
  }

  async function manageConversation(action, conversationId) {
    if (!ready || sending.current || changingConversation.current) return;
    changingConversation.current = true;
    setManaging(true);
    setError("");
    setNotice("");
    try {
      if (action === "list") {
        setSessions(await api.listAirportConversations(token));
        return;
      }
      const snapshot = action === "new" ? await api.newAirportConversation(token)
        : action === "archive" ? await api.archiveAirportConversation(token, conversation.id)
        : await api.selectAirportConversation(token, conversationId);
      showConversation(snapshot);
      setSessions(null);
      setQuestion("");
      if (action === "archive") setNotice("原会话已归档");
    } catch (failure) {
      setError(failure.message);
    } finally {
      changingConversation.current = false;
      setManaging(false);
    }
  }

  function finish(errorMessage) {
    const pending = proposal.current;
    proposal.current = null;
    sending.current = false;
    setBusy(false);
    if (pending) {
      if (errorMessage) pending.reject(new Error(errorMessage));
      else pending.resolve(pending.text);
    }
  }

  function openStream(id, afterEvent) {
    session.current = id;
    stream.current?.close();
    const source = new EventSource(api.agentEventsUrl(id, afterEvent));
    stream.current = source;
    let cursor = afterEvent;

    function readEvent(event) {
      if (stream.current !== source) return null;
      const { seq, data } = JSON.parse(event.data);
      if (seq <= cursor) return null;
      cursor = seq;
      return data;
    }

    function updateAnswer(event) {
      const data = readEvent(event);
      if (!data) return;
      const messageId = data.message_id;
      const complete = event.type === "assistant_message";
      if (complete && proposal.current) proposal.current.text = data.text;
      setMessages((previous) => {
        const known = previous.find(({ id: key }) => key === messageId);
        if (known?.complete && !complete) return previous;
        const text = data.text ?? ((known?.text || "") + data.delta);
        return known
          ? previous.map((item) => item.id === messageId ? { ...item, text, complete } : item)
          : [...previous, { id: messageId, role: "assistant", text, complete }];
      });
    }

    source.addEventListener("airport_user_message", (event) => {
      const data = readEvent(event);
      if (!data) return;
      sending.current = true;
      setBusy(true);
      setMessages((previous) => previous.some(({ id: key }) => key === data.id)
        ? previous : [...previous, { ...data, complete: true }]);
    });
    for (const kind of ["airport_model_applied", "airport_experiment_configured", "airport_batch_completed", "airport_run_deleted"]) {
      source.addEventListener(kind, (event) => {
        const data = readEvent(event);
        if (data) workspaceChange.current(kind, data);
      });
    }
    source.addEventListener("assistant_delta", updateAnswer);
    source.addEventListener("assistant_message", updateAnswer);
    source.addEventListener("done", (event) => {
      const data = readEvent(event);
      if (!data) return;
      if (data.error) setError(data.error);
      finish(data.error);
    });
    source.addEventListener("error", (event) => {
      if (stream.current !== source) return;
      if (event.data) {
        const data = readEvent(event);
        if (data) setError(data.message);
      } else if (source.readyState === EventSource.CLOSED) {
        session.current = null;
        if (sending.current) {
          setError("Pi Agent 连接已断开。");
          finish("助手连接已断开。");
        }
      }
    });
  }

  async function connect() {
    const { session_id: id, after_event: afterEvent } = await api.createAgentSession(token, conversation.id);
    openStream(id, afterEvent);
    return id;
  }

  async function ask(text, pending = null) {
    const message = text.trim();
    if (!message || !ready || archived || sending.current || changingConversation.current) return;
    sending.current = true;
    proposal.current = pending;
    setBusy(true);
    setError("");
    setNotice("");

    function send(id) {
      return api.sendAirportMessage(id, token, message, runId, pending?.displayMessage, sampleIndex, phasesOnTop);
    }

    try {
      const id = session.current ?? await connect();
      try {
        await send(id);
      } catch (failure) {
        if (failure.status !== 404 || !failure.message.startsWith("Agent 会话不存在")) throw failure;
        await send(await connect());
      }
    } catch (failure) {
      setError(failure.message);
      finish(failure.message);
    }
  }

  function submit(event) {
    event.preventDefault();
    switch (command) {
      case "/new": void manageConversation("new"); break;
      case "/sessions": void manageConversation("list"); break;
      case "/archive": void manageConversation("archive"); break;
      default: void ask(command);
    }
    setQuestion("");
  }

  return (
    <aside className="agent-panel airport-agent" aria-labelledby={`airport-agent-title-${role}`}>
      <header className="agent-header">
        <h2 id={`airport-agent-title-${role}`}>{profile.title}</h2>
        <button className="button compact" type="button" disabled={!canManage || archived || (role === "experiment_analysis" && !runId)} onClick={() => ask(prompt)}>
          {profile.action}
        </button>
      </header>
      <div className="airport-conversation-bar">
        <span title={title}>{archived && "已归档 · "}{title}</span>
        <button className="button compact" type="button" aria-expanded={sessions !== null}
          aria-controls={`airport-conversations-${role}`} disabled={!canManage}
          onClick={() => sessions === null ? manageConversation("list") : setSessions(null)}>会话</button>
      </div>
      {sessions && <ConversationList id={`airport-conversations-${role}`} current={conversation}
        sessions={sessions} disabled={!canManage} onSelect={(id) => manageConversation("select", id)}
        onNew={() => manageConversation("new")} onArchive={() => manageConversation("archive")}
        onClose={() => setSessions(null)} />}
      <div className="chat-scroll" role="log" aria-label="机场模型解释对话" ref={chat}>
        {messages.map(({ id, role, text, complete }) => (
          <div key={id} className={`chat-message ${role}`}>
            <div className="chat-role">{role === "user" ? "你" : profile.title}</div>
            <div className="chat-bubble"><ChatMarkdown text={text} complete={complete} /></div>
          </div>
        ))}
        {error && <p className="airport-agent-error" role="alert">{error}</p>}
        {notice && <p className="airport-agent-status" role="status">{notice}</p>}
        {busy && <p className="airport-agent-status" role="status">正在处理…</p>}
      </div>
      <form className="composer" onSubmit={submit}>
        <label className="airport-field">{archived ? "输入会话命令" : `向${profile.title}提问`}
          <textarea rows="2" value={question} onChange={(event) => setQuestion(event.target.value)}
            placeholder={archived ? "/new 新建，/sessions 切换" : profile.placeholder}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing
                && conversationCommands.has(command)) {
                event.preventDefault();
                if (canManage && (!archived || command !== "/archive")) event.currentTarget.form.requestSubmit();
              }
            }} />
        </label>
        <button className="button primary compact" type="submit" disabled={!canManage || !command || (archived && command !== "/new" && command !== "/sessions")}>
          发送
        </button>
      </form>
    </aside>
  );
}
