from fastapi import Request

from app.agent.session import AgentSessionManager


def get_agent_manager(request: Request) -> AgentSessionManager:
    return request.app.state.agent_manager
