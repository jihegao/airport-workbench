"""Web Agent HTTP API and Server-Sent Events bridge."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from secrets import compare_digest
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.agent.airport_tools import AirportTools, ToolRequest
from app.agent.rpc_client import PiRpcError, PiRpcUnavailable
from app.agent.session import AgentError, AgentSessionBusy, AgentSessionNotFound, AgentUnavailable
from app.airport.service import AirportWorkspace
from app.airport.store import AirportConversation, ModelConflict
from app.api.airport_routes import (
    AirportAccess, AuthorizedAirport, _request_validation_error, _simulation_error, bearer,
)
from app.api.deps import get_agent_manager
from app.model import StrictModel
from app.simulation.errors import SimulationRuntimeError

router = APIRouter(prefix="/api/agent", tags=["agent"])


class AgentMessageRequest(StrictModel):
    message: str = Field(min_length=1, max_length=100000)
    airport_run_id: str | None = Field(default=None, min_length=1, max_length=64)
    airport_sample_index: int | None = Field(default=None, strict=True, ge=1, le=1000)
    airport_display_message: str | None = Field(default=None, min_length=1, max_length=100000)
    airport_phases_on_top: bool = Field(default=True, strict=True)


def _sse(event: dict[str, Any]) -> str:
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return (
        f"id: {event.get('seq', 0)}\n"
        f"event: {event.get('type', 'message')}\n"
        f"data: {payload}\n\n"
    )


def _agent_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, AgentSessionNotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, AgentSessionBusy):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (PiRpcUnavailable, AgentUnavailable)):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, (PiRpcError, AgentError)):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail="Agent 服务内部错误。")


def require_agent_access(session, access: AirportAccess) -> None:
    if session.access_token != access.token:
        raise HTTPException(status_code=403, detail="当前凭据不能操作此 Agent 会话。")


@router.get("/health")
def agent_health(manager=Depends(get_agent_manager)) -> dict[str, Any]:
    return manager.health()


async def _current_conversation(access: AirportAccess) -> AirportConversation:
    return await run_in_threadpool(access.store.current_conversation, access.workspace_id, access.role)


async def _conversation_snapshot(access: AirportAccess, conversation: AirportConversation, manager) -> dict[str, Any]:
    session = manager.airport_session(access.token)
    scope = (access.workspace_id, access.role, conversation.id)
    if session is None or session.conversation_id != conversation.id:
        messages = await run_in_threadpool(access.store.messages, *scope)
        return {"conversation": conversation, "messages": messages, "session_id": None, "busy": False, "after_event": 0}
    async with session._lock:
        messages = await run_in_threadpool(access.store.messages, *scope)
        task = session.current_task()
        return {
            "conversation": conversation, "messages": messages, "session_id": session.session_id,
            "busy": task is not None, "after_event": task.events_after if task else session.last_event_seq,
        }


@router.post("/sessions")
async def create_agent_session(
    access: AuthorizedAirport, conversation_id: str | None = None, manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    async with access.assistant_lock:
        conversation = await _current_conversation(access)
        if conversation_id is not None and conversation.id != conversation_id:
            raise HTTPException(status_code=409, detail="当前会话已切换，请重新打开会话后发送。")
        if conversation.archived_at is not None:
            raise HTTPException(status_code=409, detail="已归档的会话只能查看。")
        try:
            session = await manager.create_session(
                access_token=access.token, conversation_id=conversation.id, role=access.role,
                message_sink=partial(access.store.append_message, access.workspace_id, access.role, conversation.id),
            )
        except Exception as exc:
            raise _agent_error(exc) from exc
        return {**session.snapshot(), "after_event": session.last_event_seq}


@router.get("/airport-conversation")
async def get_airport_conversation(
    access: AuthorizedAirport, manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    async with access.assistant_lock:
        return await _conversation_snapshot(access, await _current_conversation(access), manager)


@router.get("/airport-conversations")
async def list_airport_conversations(access: AuthorizedAirport) -> list[AirportConversation]:
    async with access.assistant_lock:
        await _current_conversation(access)
        return await run_in_threadpool(access.store.list_conversations, access.workspace_id, access.role)


@router.post("/airport-conversations", status_code=201)
async def new_airport_conversation(access: AuthorizedAirport, manager=Depends(get_agent_manager)) -> dict[str, Any]:
    async with access.assistant_lock:
        try:
            await manager.close_idle_conversation(access.token)
        except AgentSessionBusy as exc:
            raise _agent_error(exc) from exc
        conversation = await run_in_threadpool(access.store.new_conversation, access.workspace_id, access.role)
        return await _conversation_snapshot(access, conversation, manager)


@router.post("/airport-conversations/{conversation_id}/select")
async def select_airport_conversation(
    conversation_id: str, access: AuthorizedAirport, manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    async with access.assistant_lock:
        conversation = await _current_conversation(access)
        if conversation.id != conversation_id:
            if not await run_in_threadpool(
                access.store.has_conversation, access.workspace_id, access.role, conversation_id,
            ):
                raise HTTPException(status_code=404, detail="当前助手没有这条会话。")
            try:
                await manager.close_idle_conversation(access.token)
                conversation = await run_in_threadpool(
                    access.store.select_conversation, access.workspace_id, access.role, conversation_id,
                )
            except AgentSessionBusy as exc:
                raise _agent_error(exc) from exc
            except LookupError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        return await _conversation_snapshot(access, conversation, manager)


@router.post("/airport-conversations/{conversation_id}/archive")
async def archive_airport_conversation(
    conversation_id: str, access: AuthorizedAirport, manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    async with access.assistant_lock:
        conversation = await _current_conversation(access)
        if conversation.id != conversation_id or conversation.archived_at is not None:
            raise HTTPException(status_code=409, detail="只能归档当前未归档的会话。")
        try:
            await manager.close_idle_conversation(access.token)
            next_conversation = await run_in_threadpool(
                access.store.archive_conversation, access.workspace_id, access.role, conversation.id,
            )
        except AgentSessionBusy as exc:
            raise _agent_error(exc) from exc
        return await _conversation_snapshot(access, next_conversation, manager)


@router.get("/sessions/{session_id}")
def get_agent_session(
    session_id: str,
    access: AuthorizedAirport,
    manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    try:
        session = manager.get_session(session_id)
        require_agent_access(session, access)
        return session.snapshot()
    except Exception as exc:
        raise _agent_error(exc) from exc


@router.post("/sessions/{session_id}/messages", status_code=202)
async def send_agent_message(
    session_id: str,
    body: AgentMessageRequest,
    access: AuthorizedAirport,
    manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    async with access.assistant_lock:
        try:
            session = manager.get_session(session_id)
            require_agent_access(session, access)
            if access.role != "experiment_analysis" and (body.airport_run_id or body.airport_sample_index):
                raise HTTPException(status_code=403, detail="只有实验分析助手可读取推演记录。")
            if body.airport_sample_index is not None and body.airport_run_id is None:
                raise HTTPException(status_code=422, detail="选择推演批次后才可指定样本序号。")
            if body.airport_display_message is not None and access.role != "model_development":
                raise HTTPException(status_code=403, detail="只有模型开发助手可提交填参说明。")
            task = await manager.send_message(
                session_id, body.message, display_message=body.airport_display_message,
                selected_run=body.airport_run_id, selected_sample=body.airport_sample_index,
                phases_on_top=body.airport_phases_on_top,
            )
        except Exception as exc:
            raise _agent_error(exc) from exc
    return {
        "session_id": session_id,
        "task_id": task.task_id,
        "status": task.status,
    }


@router.post("/sessions/{session_id}/tools", include_in_schema=False)
async def call_airport_tool(
    session_id: str,
    body: ToolRequest,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    manager=Depends(get_agent_manager),
):
    try:
        session = manager.get_session(session_id)
    except AgentSessionNotFound as exc:
        raise HTTPException(status_code=401, detail="机场工具会话无效。") from exc
    if credentials is None or not compare_digest(credentials.credentials.encode(), session.tool_token.encode()):
        raise HTTPException(status_code=401, detail="机场工具凭据无效。")
    task = session.current_task()
    if task is None or session.process_exited:
        raise HTTPException(status_code=409, detail="机场工具仅在当前助手处理请求时可调用。")

    store = request.app.state.airport_store
    identity = await run_in_threadpool(store.lookup, session.access_token)
    if identity is None or identity[1] != session.role:
        raise HTTPException(status_code=403, detail="机场工具会话已失效。")
    tools = AirportTools(AirportWorkspace(store, identity[0]), session.role)
    try:
        result = await tools.invoke(
            body, draft_only=task.draft_only, selected_run=task.selected_run, selected_sample=task.selected_sample,
        )
    except ModelConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        raise _request_validation_error(exc) from exc
    except SimulationRuntimeError as exc:
        raise _simulation_error(exc) from exc

    if body.tool == "update_airport_model":
        session.emit("airport_model_applied", {"revision": result["revision"]}, task_id=task.task_id)
    if body.tool == "configure_airport_experiment":
        session.emit("airport_experiment_configured", result.model_dump(), task_id=task.task_id)
    if body.tool == "run_airport_simulation":
        task.selected_run, task.selected_sample = result["id"], None
        session.emit("airport_batch_completed", {"id": result["id"]}, task_id=task.task_id)
    if body.tool == "delete_airport_run":
        if task.selected_run == result["id"]:
            task.selected_run, task.selected_sample = None, None
        session.emit("airport_run_deleted", {"id": result["id"]}, task_id=task.task_id)
    return result


@router.post("/sessions/{session_id}/cancel")
async def cancel_agent_task(
    session_id: str,
    access: AuthorizedAirport,
    manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    try:
        require_agent_access(manager.get_session(session_id), access)
        return await manager.cancel(session_id)
    except Exception as exc:
        raise _agent_error(exc) from exc


@router.delete("/sessions/{session_id}")
async def delete_agent_session(
    session_id: str,
    access: AuthorizedAirport,
    manager=Depends(get_agent_manager),
) -> dict[str, Any]:
    try:
        require_agent_access(manager.get_session(session_id), access)
        await manager.delete_session(session_id)
    except Exception as exc:
        raise _agent_error(exc) from exc
    return {"closed": True, "session_id": session_id}


@router.get("/sessions/{session_id}/events")
async def agent_events(
    session_id: str,
    request: Request,
    last_event_id: int | None = Query(default=None, ge=0),
    manager=Depends(get_agent_manager),
) -> StreamingResponse:
    try:
        session = manager.get_session(session_id)
    except Exception as exc:
        raise _agent_error(exc) from exc

    raw_last_id = request.headers.get("last-event-id")
    if raw_last_id:
        try:
            last_event_id = int(raw_last_id)
        except ValueError:
            pass

    async def event_stream():
        queue = session.subscribe()
        try:
            yield "retry: 2000\n\n"
            for event in session.events_since(last_event_id):
                yield _sse(event)

            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if event is None:
                    break
                yield _sse(event)
        finally:
            session.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


__all__ = ["router"]
