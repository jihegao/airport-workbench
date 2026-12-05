"""FastAPI application entry point."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent.session import AgentSessionManager
from app.airport.store import AirportStore
from app.api.agent_routes import router as agent_router
from app.api.airport_routes import router as airport_router
from app.config import Settings, get_settings


def create_app(
    *,
    settings: Settings | None = None,
    agent_manager: AgentSessionManager | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    manager = agent_manager or AgentSessionManager(app_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await manager.start()
        try:
            yield
        finally:
            await manager.shutdown()

    app = FastAPI(
        lifespan=lifespan,
        title=app_settings.app_name,
        version=app_settings.version,
        description="机场运营建模、批量仿真和样本回放。",
    )
    app.state.settings = app_settings
    app.state.agent_manager = manager
    app.state.airport_store = AirportStore(app_settings.data_dir / "airport" / "workspaces.sqlite3")

    app.include_router(agent_router)
    app.include_router(airport_router)

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "service": app_settings.app_name,
            "version": app_settings.version,
            "phase": app_settings.phase,
        }

    @app.get("/api/meta")
    def meta() -> dict:
        return {
            "service": app_settings.app_name,
            "version": app_settings.version,
            "phase": app_settings.phase,
            "offline_capable": True,
            "llm": {
                "enabled": app_settings.llm_enabled,
                "provider": app_settings.llm_provider,
                "model": app_settings.llm_model,
                "base_url": app_settings.llm_base_url,
                "auth_mode": app_settings.llm_auth_mode,
                "required_for_simulation": False,
            },
        }

    @app.exception_handler(RequestValidationError)
    async def schema_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        issues = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", []))
            issues.append(
                {
                    "severity": "error",
                    "code": "schema_invalid",
                    "message": f"{location}: {error.get('msg', '数据不合法')}",
                    "node_id": None,
                    "edge_id": None,
                    "field": location or None,
                }
            )
        return JSONResponse(
            status_code=422,
            content={
                "detail": "请求数据不符合 Schema",
                "valid": False,
                "issues": issues,
            },
        )

    web_index = app_settings.web_dir / "index.html"
    if app_settings.web_dir.is_dir() and web_index.is_file():
        app.mount(
            "/",
            StaticFiles(directory=Path(app_settings.web_dir), html=True),
            name="web",
        )
    else:

        @app.get("/")
        def root() -> dict:
            return {
                "service": app_settings.app_name,
                "version": app_settings.version,
                "phase": app_settings.phase,
                "frontend_built": False,
                "message": "前端尚未构建。请执行 cd frontend && npm install && npm run build。",
            }

    return app


app = create_app()
