"""FastAPI entry point, served by one Uvicorn worker."""

import re
from asyncio import Lock
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .. import __version__
from ..config import Settings
from . import releases
from ..db.connection import connect
from ..db.migrator import migrate
from . import annotations, assets, auth, diffs, fft_routes, hierarchy, images, imports, inbox, packets, requests, resolve, runs
from .auth import ActorKind, require_actor
from .common import APIError, database
from .scheduler import Scheduler


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings.from_env()
    scheduler = Scheduler(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.fft_worker = Lock()
        for name in ("db", "objects", "thumbs", "staging"):
            (settings.data_dir / name).mkdir(parents=True, exist_ok=True)
        schema_version = migrate(settings.db_path)
        await run_in_threadpool(assets.normalize_existing_dimensions, settings)
        recovered = 0
        if not settings.disable_scheduler:
            with database(settings, write=True) as connection:
                recovered = connection.execute("""
                    UPDATE runs
                    SET status = 'unknown', stop_reason = 'server_restarted_while_sent',
                        next_attempt_at = NULL,
                        finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE status = 'sent'
                """).rowcount
                connection.execute("""
                    UPDATE attempts SET classification = 'server_restarted_while_sent',
                        ended_at = (SELECT finished_at FROM runs WHERE runs.id = attempts.run_id)
                    WHERE ended_at IS NULL AND run_id IN
                        (SELECT id FROM runs WHERE stop_reason = 'server_restarted_while_sent')
                """)
        app.state.startup = {"schema_version": schema_version, "recovered_sent_runs": recovered,
                             "scheduler_enabled": bool(settings.cpa_origin and not settings.disable_scheduler)}
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            app.state.startup = None

    app = FastAPI(lifespan=lifespan, version=__version__, openapi_url=None, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.startup = None
    app.state.scheduler = scheduler

    @app.exception_handler(APIError)
    async def api_error(_request: Request, error: APIError):
        return JSONResponse(error.body, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        fields = [{"field": list(item["loc"]), "message": item["msg"]} for item in error.errors()]
        return JSONResponse({"error": {"code": "invalid_input", "message": "请求参数无效", "details": fields}},
                            status_code=422)

    @app.get("/api/v1/health")
    def health(request: Request) -> dict:
        if request.app.state.startup is None:
            raise HTTPException(503, "工作台尚未就绪")
        with closing(connect(settings.db_path)) as connection:
            return {
                "ok": True,
                "version": __version__,
                **request.app.state.startup,
                "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
                "foreign_keys": connection.execute("PRAGMA foreign_keys").fetchone()[0],
            }

    @app.get("/api/v1/session")
    def session(actor: Annotated[ActorKind, Depends(require_actor)]) -> dict:
        return {"ok": True, "actor_kind": actor}

    for router in (auth.router, releases.router, assets.router, hierarchy.router, runs.router, inbox.router, requests.router,
                   annotations.router, images.router, imports.router, packets.router, diffs.router, fft_routes.router,
                   resolve.router):
        app.include_router(router, prefix="/api/v1")

    if settings.frontend_dist_dir is not None:
        dist = settings.frontend_dist_dir.resolve()
    else:
        repo_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
        dist = repo_dist if repo_dist.is_dir() else (Path.cwd() / "frontend" / "dist")

    @app.get("/{spa_path:path}", include_in_schema=False)
    def frontend(spa_path: str):
        if spa_path.split("/", 1)[0] in {"api", "docs", "redoc", "openapi.json"}:
            raise HTTPException(404)
        path = (dist / spa_path).resolve()
        if not path.is_relative_to(dist):
            raise HTTPException(404)
        if spa_path.startswith("assets/"):
            if path.is_file():
                return FileResponse(path)
            if not re.fullmatch(r"assets/[0-9a-f]{64}", spa_path):
                raise HTTPException(404)
        index = dist / "index.html"
        if not index.is_file():
            raise HTTPException(404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
