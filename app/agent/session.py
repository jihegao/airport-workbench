"""Agent session, task and event management.

A session owns exactly one Pi RPC child process. Tasks are business-level
requests inside that session and never share another session's process or
conversation state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from secrets import token_urlsafe
from typing import Any, Callable

from starlette.concurrency import run_in_threadpool

from app.agent.airport_tools import TOOLS_BY_ROLE
from app.agent.rpc_client import PiRpcClient, PiRpcUnavailable, project_extension, resolve_pi_launch
from app.airport.store import AirportMessage, AirportRole
from app.config import Settings

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class AgentError(RuntimeError):
    """Base error for the web Agent layer."""


class AgentSessionNotFound(AgentError):
    pass


class AgentSessionBusy(AgentError):
    pass


class AgentUnavailable(AgentError):
    pass


@dataclass
class AgentTask:
    task_id: str
    prompt: str
    created_at: datetime = field(default_factory=_utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: str = "queued"
    error: str | None = None
    events_after: int = 0
    message_index: int = 0
    current_message_id: str | None = None
    draft_only: bool = False
    selected_run: str | None = None
    selected_sample: int | None = None


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def build_agent_prompt(message: str, role: AirportRole, task: AgentTask, *, phases_on_top: bool = True) -> str:
    if role == "model_development":
        guidance = (
            "模型开发助手。可以按明确的建模要求调用 get_airport_model 读取版本，再用 update_airport_model 编辑并应用，"
            "由后端编译校验。实验由实验分析助手负责。"
            "当前项目的 workflow 驱动泳道图和仿真。先读 workflow_contract 和 schema。"
            "局部编辑用 update_airport_model 的 workflow_changes，按 nodes/edges/roles/lanes/phases 下的编号指定字段，"
            "新编号创建，null 删除。一个节点是一个小阶段，lane 表示业务对象。"
            "增删、改名或排序阶段和小阶段，优先用顶层 stage_edits，按 workflow_contract.stages 提交。"
            '例如 {"stage_edits":[{"action":"add_phase","id":"P5","name":"复盘","position":4},'
            '{"action":"move_step","id":"13","phase":"P5","position":1}]}。'
            "排序调整显示位置并保留执行连线。新增小阶段用 add_step 指定 edge_id。"
            "删除前核对分工与执行动作。需要承接却没有明确目标时先询问，不能擅自删除连线或跳过内置动作。"
            "修改岗位名和总体职责用 workflow_changes.roles 的 name、responsibility。保留已有岗位编号。"
            '流程块在岗位与小阶段交叉格内。指定显示位置用 workflow_changes，例如 {"nodes":{"02":{"block_role":"R03"}}}。'
            "block_role 是已有岗位编号，null 表示按岗位顺序自动定位到首个有职责的岗位。只移动块时不改职责、row、lane 或连线。"
            "修改小阶段职责用顶层 duty_changes，按节点编号和岗位编号填写，null 清空单格，删除岗位时同步清空对应分工。"
            '例如 {"duty_changes":{"05":{"R08":"汇总单机状态"}}}。仅整组替换节点分工时写 participants。'
            '示例 {"workflow_changes":{"nodes":{"05":{"minutes":2}}}}。'
            "用 workflow_changes 手动创建分支时要同次接好进出连线。when 在连线上，缺失信号不命中。"
            "step 耗时不占班组，support、repair 的 minutes 增加班组时间。跨节点编辑要一次提交，"
            "全量替换才用 changes.workflow，保留图数据。不得把流程岗位误建成排序岗位。"
            "可按职责和输入输出关系新建管理岗位，用 add_management_roles 追加，按编号修改用 management_role_changes。"
            "为新岗位取唯一 id，填写 name、responsibility 和 rules。每条规则把输入 input 连到输出 output，"
            "正权重 weight 默认 1，同一输出按各岗位得分之和降序排列。"
            "例如窗口紧的任务优先用 window_remaining → task_order，准备快的飞机优先用 preparation_minutes → aircraft_selection，"
            "优先维修用 job_kind → support_order 并指定 job_kind=maintenance。保障只重排未开工作业。"
            "只按 Schema 支持的机制建模，职责文字本身不执行。缺少关键决策依据时先询问。"
            "飞行后检查、预防性维修、再次出动准备和飞行后保障的工序在 postflight_jobs 配置。"
            "飞机参数仍负责预防性维修间隔、故障发现时机和递延许可。"
        )
        if task.draft_only:
            guidance += "本任务只生成指定对象的 JSON 填参草稿，不保存。"
    else:
        guidance = (
            "实验分析助手。模型只读。可配置随机种子、样本数量、是否记录回放，然后按用户要求运行。"
            "解读时先查询真实结果。空指标表示无观测，比例以百分比解读。时间单位为分钟。"
            "按实验快照 workflow 中的 node_id 对应节点和 workflow_transition 的 edge_id 解释实际路径；分工不等于真实签字。依据实验保存的 management_roles 和回放的 management_decision 解读岗位排序，再核对实际分配和开工事件。"
            "只在本轮用户明确要求删除特定实验时调用 delete_airport_run。删除也会移除样本回放。"
            "用户按页面名称指定实验时，先列出实验历史，通过 label 确认真正的 id。目标不明确时先询问。"
        )
        if task.selected_run:
            guidance += f"页面选中的推演编号为 {json.dumps(task.selected_run, ensure_ascii=False)}。"
            if task.selected_sample is not None:
                guidance += f"样本序号为 {task.selected_sample}。"
    layout = (
        "当前泳道图顶部按阶段分组，每列一个小阶段，左侧每行一个岗位。阶段和小阶段从左到右排列。"
        if phases_on_top else
        "当前泳道图顶部每列一个岗位，左侧按阶段分组，每行一个小阶段。阶段和小阶段从上到下排列。"
    )
    layout += "用户只想对调行列时，说明当前方向并指引点击泳道图工具栏的「行列对调」。此操作只改变视图，无需修改模型。"
    return f"[机场助手任务]\n{guidance}\n{layout}\n[用户请求]\n{message}"


class AgentSession:
    def __init__(
        self,
        *,
        settings: Settings,
        session_id: str,
        conversation_id: str,
        client: Any,
        role: AirportRole,
        access_token: str,
        tool_token: str,
        message_sink: Callable[[AirportMessage], None],
    ) -> None:
        self.settings = settings
        self.session_id = session_id
        self.conversation_id = conversation_id
        self.client = client
        self.role = role
        self.access_token = access_token
        self.tool_token = tool_token
        self.message_sink = message_sink
        self.process_exited = False
        self.created_at = _utc_now()
        self.last_activity = self.created_at
        self.status = "starting"
        self.current_task_id: str | None = None
        self.current_tool: str | None = None
        self.tasks: dict[str, AgentTask] = {}
        self.events: deque[dict[str, Any]] = deque(maxlen=2000)
        self._seq = 0
        self._subscribers: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._lock = asyncio.Lock()
        self._watchdog: asyncio.Task[None] | None = None
        self._closed = False

    # ------------------------------------------------------------------
    # Event bus
    # ------------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue[dict[str, Any] | None]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._subscribers.discard(queue)

    def events_since(self, last_event_id: int | None) -> list[dict[str, Any]]:
        if last_event_id is None:
            return list(self.events)
        return [event for event in self.events if event["seq"] > last_event_id]

    @property
    def last_event_seq(self) -> int:
        return self._seq

    def emit(
        self,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        event = {
            "seq": self._seq,
            "session_id": self.session_id,
            "task_id": task_id or self.current_task_id,
            "type": event_type,
            "timestamp": _iso(_utc_now()),
            "data": data or {},
        }
        self.events.append(event)
        self.last_activity = _utc_now()
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - unbounded queues
                pass
        return event

    # ------------------------------------------------------------------
    # Task lifecycle
    # ------------------------------------------------------------------
    def current_task(self) -> AgentTask | None:
        if self.current_task_id is None:
            return None
        return self.tasks.get(self.current_task_id)

    def start_task(
        self,
        *,
        message: str,
        draft_only: bool,
        selected_run: str | None,
        selected_sample: int | None,
    ) -> AgentTask:
        if self.current_task() is not None:
            raise AgentSessionBusy("当前会话已有正在执行的 Agent 任务。")
        task = AgentTask(
            task_id=_new_id("task"),
            prompt=message,
            events_after=self._seq,
            draft_only=draft_only,
            selected_run=selected_run,
            selected_sample=selected_sample,
        )
        task.status = "running"
        task.started_at = _utc_now()
        self.tasks[task.task_id] = task
        self.current_task_id = task.task_id
        self.status = "running"
        self.emit(
            "task_status",
            {"status": "running", "message": "Agent 已开始处理"},
            task_id=task.task_id,
        )
        return task

    def finish_task(
        self,
        task: AgentTask,
        *,
        status: str,
        error: str | None = None,
    ) -> None:
        if task.status in {"completed", "cancelled", "error"}:
            return
        task.status = status
        task.error = error
        task.finished_at = _utc_now()
        self.status = "idle" if status == "completed" else status
        self.current_tool = None
        if self.current_task_id == task.task_id:
            self.current_task_id = None
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None
        self.emit(
            "done",
            {
                "status": status,
                "error": error,
            },
            task_id=task.task_id,
        )

    async def cancel_current(self) -> dict[str, Any]:
        task = self.current_task()
        if task is None:
            return {"cancelled": False, "message": "没有正在执行的任务。"}
        try:
            await self.client.abort()
        except Exception:
            pass
        self.finish_task(task, status="cancelled")
        return {"cancelled": True, "task_id": task.task_id}

    async def watchdog(self, task: AgentTask, timeout: float) -> None:
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            return
        if task.status != "running":
            return
        task.error = f"Agent 执行超时（{timeout:.0f} 秒）。"
        try:
            await self.client.abort()
        except Exception:
            pass
        self.emit(
            "error",
            {"message": task.error, "code": "agent_timeout"},
            task_id=task.task_id,
        )
        self.finish_task(task, status="error", error=task.error)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        task = self.current_task()
        if task is not None:
            self.finish_task(task, status="cancelled", error="会话已关闭。")
        try:
            await self.client.close()
        finally:
            for queue in list(self._subscribers):
                try:
                    queue.put_nowait(None)
                except Exception:
                    pass
            self._subscribers.clear()

    # ------------------------------------------------------------------
    # Pi RPC event mapping
    # ------------------------------------------------------------------
    async def handle_process_exit(self, code: int | None, stderr: str) -> None:
        self.process_exited = True
        message = f"Pi RPC 进程已退出（code={code}）。"
        if stderr.strip():
            message += " 请检查后端日志和 Pi Provider 配置。"
        self.emit("error", {"message": message, "code": "pi_process_exit"})
        task = self.current_task()
        if task is not None:
            self.finish_task(task, status="error", error=message)

    async def handle_rpc_event(self, event: dict[str, Any]) -> None:
        async with self._lock:
            event_type = event.get("type")
            task = self.current_task()

            if event_type == "agent_start" and task is not None:
                self.status = "running"
                self.emit(
                    "task_status",
                    {"status": "running", "message": "Agent 正在生成"},
                    task_id=task.task_id,
                )
                return

            if event_type == "message_start" and task is not None:
                message = event.get("message") or {}
                if isinstance(message, dict) and message.get("role") == "assistant":
                    task.message_index += 1
                    task.current_message_id = (
                        f"{task.task_id}:m{task.message_index}"
                    )
                return

            if event_type == "message_update" and task is not None:
                assistant_event = event.get("assistantMessageEvent") or event.get(
                    "assistant_message_event"
                )
                if isinstance(assistant_event, dict) and (
                    assistant_event.get("type") == "text_delta"
                ):
                    delta = assistant_event.get("delta")
                    if isinstance(delta, str) and delta:
                        if task.current_message_id is None:
                            task.message_index += 1
                            task.current_message_id = (
                                f"{task.task_id}:m{task.message_index}"
                            )
                        self.emit(
                            "assistant_delta",
                            {
                                "message_id": task.current_message_id,
                                "delta": delta,
                            },
                            task_id=task.task_id,
                        )
                return

            if event_type == "message_end" and task is not None:
                message = event.get("message") or {}
                if isinstance(message, dict) and message.get("role") == "assistant":
                    stop_reason = message.get("stopReason")
                    error_message = message.get("errorMessage")
                    if stop_reason == "error" or error_message:
                        self.emit(
                            "error",
                            {
                                "message": str(
                                    error_message
                                    or "Pi Provider 调用失败，未生成有效回复。"
                                ),
                                "code": "provider_error",
                            },
                            task_id=task.task_id,
                        )
                    text = _message_text(message)
                    if text:
                        message_id = task.current_message_id or (
                            f"{task.task_id}:m{task.message_index or 1}"
                        )
                        try:
                            await run_in_threadpool(self.message_sink, AirportMessage(
                                id=message_id, role="assistant", text=text,
                            ))
                        except (OSError, sqlite3.Error):
                            logger.exception("Failed to store airport assistant reply")
                            self.finish_task(task, status="error", error="助手回复保存失败。")
                            return
                        self.emit(
                            "assistant_message",
                            {"message_id": message_id, "text": text},
                            task_id=task.task_id,
                        )
                    task.current_message_id = None
                return

            if event_type in {"tool_execution_start", "tool_execution_end"} and task is not None:
                tool_name = str(event.get("toolName") or "unknown")
                starting = event_type == "tool_execution_start"
                self.current_tool = tool_name if starting else None
                self.emit(
                    "tool_start" if starting else "tool_end",
                    {"tool_name": tool_name, "is_error": bool(event.get("isError"))},
                    task_id=task.task_id,
                )
                return

            if event_type == "agent_settled":
                if task is not None:
                    if event.get("aborted") and task.status == "running":
                        self.finish_task(task, status="cancelled")
                    else:
                        self.finish_task(task, status="completed")
                return

            if event_type in {"auto_retry_start", "auto_retry_end"}:
                self.emit(
                    "task_status",
                    {
                        "status": "retrying",
                        "message": "Provider 调用失败，Agent 正在重试",
                        "detail": event,
                    },
                    task_id=task.task_id if task else None,
                )
                return

            if event_type in {"extension_error", "protocol_error"}:
                message = (
                    event.get("error")
                    or event.get("message")
                    or "Pi 扩展或协议发生错误。"
                )
                self.emit(
                    "error",
                    {
                        "message": str(message),
                        "code": str(event.get("code") or event_type),
                        "tool": event.get("event"),
                    },
                    task_id=task.task_id if task else None,
                )
                return

            if event_type == "process_exit":
                await self.handle_process_exit(
                    event.get("code"), str(event.get("stderr") or "")
                )
                return

    # ------------------------------------------------------------------
    # Snapshot
    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "current_task_id": self.current_task_id,
            "current_tool": self.current_tool,
            "created_at": _iso(self.created_at),
            "last_activity": _iso(self.last_activity),
            "provider": self.settings.llm_provider,
            "model": self.settings.llm_model,
            "role": self.role,
        }


ClientFactory = Callable[..., Any]


class AgentSessionManager:
    def __init__(
        self,
        settings: Settings,
        *,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self.settings = settings
        self.sessions: dict[str, AgentSession] = {}
        self._client_factory = client_factory
        self._lock = asyncio.Lock()
        self._janitor: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._janitor is None:
            self._janitor = asyncio.create_task(
                self._janitor_loop(), name="agent-session-janitor"
            )

    async def shutdown(self) -> None:
        if self._janitor is not None:
            self._janitor.cancel()
            self._janitor = None
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()

    async def _janitor_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(60)
                await self.prune_idle()
        except asyncio.CancelledError:
            return

    async def prune_idle(self) -> None:
        now = _utc_now()
        for session_id, session in list(self.sessions.items()):
            if session.current_task() is not None:
                continue
            idle = (now - session.last_activity).total_seconds()
            if idle > self.settings.agent_idle_timeout_seconds:
                await self.delete_session(session_id)

    def health(self) -> dict[str, Any]:
        try:
            resolve_pi_launch(self.settings)
            project_extension(self.settings)
            available = True
            reason = None
        except PiRpcUnavailable as exc:
            available = False
            reason = str(exc)
        return {
            "available": available,
            "reason": reason,
            "provider": self.settings.llm_provider,
            "model": self.settings.llm_model,
            "tool_policy": "extension-allowlist",
            "allowed_tools": TOOLS_BY_ROLE,
            "session_count": len(self.sessions),
            "max_sessions": self.settings.agent_max_sessions,
        }

    def airport_session(self, token: str) -> AgentSession | None:
        return next(
            (session for session in self.sessions.values()
             if session.access_token == token and not session.process_exited),
            None,
        )

    async def create_session(
        self, *, access_token: str, conversation_id: str, role: AirportRole,
        message_sink: Callable[[AirportMessage], None],
    ) -> AgentSession:
        async with self._lock:
            existing = self.airport_session(access_token)
            if existing is not None and existing.conversation_id == conversation_id:
                return existing
            await self._close_idle_for_token(access_token)
            if len(self.sessions) >= self.settings.agent_max_sessions:
                raise AgentUnavailable("Agent 会话数量已达到上限，请先关闭其他会话。")

            # The SSE identifier is an unlisted read capability. Tool calls use a separate secret.
            session_id = f"ags_{token_urlsafe(32)}"
            tool_token = token_urlsafe(32)

            async def on_event(event: dict[str, Any]) -> None:
                await session.handle_rpc_event(event)

            async def on_exit(code: int | None, stderr: str) -> None:
                await session.handle_process_exit(code, stderr)

            factory = self._client_factory or PiRpcClient
            client = factory(
                settings=self.settings, session_id=conversation_id, role=role,
                tool_session_id=session_id, tool_token=tool_token, on_event=on_event, on_exit=on_exit,
            )
            session = AgentSession(
                settings=self.settings, session_id=session_id, client=client, role=role,
                conversation_id=conversation_id,
                access_token=access_token, tool_token=tool_token, message_sink=message_sink,
            )
            try:
                await client.start()
            except Exception:
                await session.close()
                raise
            session.status = "idle"
            self.sessions[session_id] = session
            return session

    async def close_idle_conversation(self, token: str) -> None:
        async with self._lock:
            await self._close_idle_for_token(token)

    async def _close_idle_for_token(self, token: str) -> None:
        for session in list(self.sessions.values()):
            if session.access_token != token:
                continue
            if session.current_task() is not None:
                raise AgentSessionBusy("请等待当前回复完成后再切换会话。")
            self.sessions.pop(session.session_id)
            await session.close()

    def get_session(self, session_id: str) -> AgentSession:
        session = self.sessions.get(session_id)
        if session is None:
            raise AgentSessionNotFound(f"Agent 会话不存在: {session_id}")
        return session

    async def send_message(
        self,
        session_id: str,
        message: str,
        *,
        display_message: str | None = None,
        selected_run: str | None = None,
        selected_sample: int | None = None,
        phases_on_top: bool = True,
    ) -> AgentTask:
        session = self.get_session(session_id)
        async with session._lock:
            if session.process_exited:
                raise AgentSessionNotFound(f"Agent 会话不存在: {session_id}")
            task = session.start_task(
                message=message, draft_only=display_message is not None,
                selected_run=selected_run, selected_sample=selected_sample,
            )
            user_message = AirportMessage(id=f"{task.task_id}:user", role="user", text=display_message or message)
            try:
                await run_in_threadpool(session.message_sink, user_message)
            except (OSError, sqlite3.Error) as exc:
                logger.exception("Failed to store airport user message")
                session.finish_task(task, status="error", error="用户消息保存失败。")
                raise AgentError("用户消息保存失败。") from exc
            session.emit("airport_user_message", user_message.model_dump(), task_id=task.task_id)
            session._watchdog = asyncio.create_task(
                session.watchdog(task, self.settings.agent_timeout_seconds), name=f"agent-watchdog-{task.task_id}",
            )
        prompt = build_agent_prompt(message, session.role, task, phases_on_top=phases_on_top)
        try:
            await session.client.prompt(prompt)
        except Exception as exc:
            session.emit(
                "error",
                {
                    "message": f"发送消息给 Pi Agent 失败: {exc}",
                    "code": "prompt_failed",
                },
                task_id=task.task_id,
            )
            session.finish_task(task, status="error", error=str(exc))
            raise AgentError(f"发送消息给 Pi Agent 失败: {exc}") from exc
        return task

    async def cancel(self, session_id: str) -> dict[str, Any]:
        return await self.get_session(session_id).cancel_current()

    async def delete_session(self, session_id: str) -> None:
        async with self._lock:
            session = self.sessions.pop(session_id, None)
        if session is not None:
            await session.close()
