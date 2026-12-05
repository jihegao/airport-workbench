import { useEffect, useRef, useState } from "react";

import { api } from "../api";

const assistantProfiles = {
  model_development: {
    title: "模型开发助手",
    action: "解释模型",
    prompt: "请检查机场运行模型，解释泳道协作与参数关系，并给出可由建模人员确认的模型修改建议。",
    placeholder: "例如：如何调整任务优先级和班组保障时长？",
    roleLabel: "模型开发助手",
  },
  experiment_analysis: {
    title: "实验分析助手",
    action: "解读实验",
    prompt: "请基于当前机场模型和仿真轨迹分析实验结果，说明任务完成、机群状态及保障排程的原因。",
    placeholder: "例如：哪次保障排队影响了任务派飞？",
    roleLabel: "实验分析助手",
  },
};

export default function AirportAgent({ role, token, hasTrace }) {
  const profile = assistantProfiles[role];
  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const session = useRef(null);
  const stream = useRef(null);
  const chat = useRef(null);
  const sending = useRef(false);

  useEffect(() => () => stream.current?.close(), []);
  useEffect(() => {
    if (chat.current) chat.current.scrollTop = chat.current.scrollHeight;
  }, [messages, error]);

  function finish() {
    sending.current = false;
    setBusy(false);
  }

  async function connect() {
    const { session_id: id } = await api.createAgentSession(token);
    session.current = id;
    stream.current?.close();
    const source = new EventSource(api.agentEventsUrl(id));
    stream.current = source;
    function updateAnswer(event) {
      const { seq, data } = JSON.parse(event.data);
      const messageId = `${id}:${data.message_id || seq}`;
      setMessages((previous) => {
        const known = previous.find((item) => item.id === messageId);
        const text = data.text ?? ((known?.text || "") + data.delta);
        return known
          ? previous.map((item) => item.id === messageId ? { ...item, text } : item)
          : [...previous, { id: messageId, role: "assistant", text }];
      });
    }
    source.addEventListener("assistant_delta", updateAnswer);
    source.addEventListener("assistant_message", updateAnswer);
    source.addEventListener("done", (event) => {
      const { data } = JSON.parse(event.data);
      if (data.error) setError(data.error);
      finish();
    });
    source.addEventListener("error", (event) => {
      if (event.data) {
        const { data } = JSON.parse(event.data);
        setError(data.message);
      } else if (source.readyState === EventSource.CLOSED) {
        session.current = null;
        setError("Pi Agent 连接已断开。");
        finish();
      }
    });
    return id;
  }

  async function ask(text) {
    const message = text.trim();
    if (!message || !token || sending.current) return;
    sending.current = true;
    setBusy(true);
    setError("");
    setMessages((previous) => [...previous, { id: `user:${previous.length}`, role: "user", text: message }]);
    try {
      const id = session.current ?? await connect();
      try {
        await api.explainAirport(id, token, message);
      } catch (failure) {
        if (failure.status !== 404) throw failure;
        await api.explainAirport(await connect(), token, message);
      }
    } catch (failure) {
      setError(failure.message);
      finish();
    }
  }

  function submit(event) {
    event.preventDefault();
    if (question.trim()) {
      ask(question);
      setQuestion("");
    }
  }

  return (
    <aside className="agent-panel airport-agent" aria-labelledby={`airport-agent-title-${role}`}>
      <header className="agent-header">
        <h2 id={`airport-agent-title-${role}`}>{profile.title}</h2>
        <button className="button compact" type="button" disabled={!token || busy || (role === "experiment_analysis" && !hasTrace)} onClick={() => ask(profile.prompt)}>
          {profile.action}
        </button>
      </header>
      <div className="chat-scroll" role="log" aria-label="机场模型解释对话" ref={chat}>
        {messages.map(({ id, role, text }) => (
          <div key={id} className={`chat-message ${role}`}>
            <div className="chat-role">{role === "user" ? "你" : profile.roleLabel}</div>
            <div className="chat-bubble">{text}</div>
          </div>
        ))}
        {error && <p className="airport-agent-error" role="alert">{error}</p>}
        {busy && <p className="airport-agent-status" role="status">正在解释…</p>}
      </div>
      <form className="composer" onSubmit={submit}>
        <label className="airport-field">向{profile.title}提问
          <textarea rows="2" value={question} onChange={(event) => setQuestion(event.target.value)}
            placeholder={profile.placeholder} />
        </label>
        <button className="button primary compact" type="submit" disabled={!token || busy || !question.trim()}>
          发送
        </button>
      </form>
    </aside>
  );
}
