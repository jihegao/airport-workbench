import { useEffect, useRef, useState } from "react";

import { api } from "../api";

const EXPLAIN = "请解释五条泳道、两个控制员如何协作，以及故障后何时换机和恢复可用。";

export default function AirportAgent({ scenario, hasTrace }) {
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
    const { session_id: id } = await api.createAgentSession();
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
    if (!message || !scenario || sending.current) return;
    sending.current = true;
    setBusy(true);
    setError("");
    setMessages((previous) => [...previous, { id: `user:${previous.length}`, role: "user", text: message }]);
    try {
      const id = session.current ?? await connect();
      try {
        await api.explainAirport(id, message, scenario, hasTrace);
      } catch (failure) {
        if (failure.status !== 404) throw failure;
        await api.explainAirport(await connect(), message, scenario, hasTrace);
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
    <aside className="agent-panel airport-agent" aria-labelledby="airport-agent-title">
      <header className="agent-header">
        <h2 id="airport-agent-title">Pi Agent</h2>
        <button className="button compact" type="button" disabled={!scenario || busy} onClick={() => ask(EXPLAIN)}>
          解释模型
        </button>
      </header>
      <div className="chat-scroll" role="log" aria-label="机场模型解释对话" ref={chat}>
        {messages.map(({ id, role, text }) => (
          <div key={id} className={`chat-message ${role}`}>
            <div className="chat-role">{role === "user" ? "你" : "Pi Agent"}</div>
            <div className="chat-bubble">{text}</div>
          </div>
        ))}
        {error && <p className="airport-agent-error" role="alert">{error}</p>}
        {busy && <p className="airport-agent-status" role="status">正在解释…</p>}
      </div>
      <form className="composer" onSubmit={submit}>
        <label className="airport-field">向 Pi Agent 提问
          <textarea rows="2" value={question} onChange={(event) => setQuestion(event.target.value)}
            placeholder="例如：换机后为什么还要等待班组？" />
        </label>
        <button className="button primary compact" type="submit" disabled={!scenario || busy || !question.trim()}>
          发送
        </button>
      </form>
    </aside>
  );
}
