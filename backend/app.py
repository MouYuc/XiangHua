"""FastAPI application factory — the composition root.

Route handlers live in :mod:`backend.api.routers`, one module per product area.
This module owns only what must happen exactly once per process:

* middleware order (request guard outermost, then CORS);
* lifespan work (job-snapshot persistence + background model warm-up);
* exception handlers that give every error a stable machine-readable ``code``;
* the double ``/api`` + ``/v1`` mount;
* the SPA fallback for the bundled WebUI.

Before this split the whole application was one 1085-line ``create_app()``
closure holding 76 routes and every shared helper; nothing could be imported,
tested or reviewed in isolation.
"""

from __future__ import annotations

import hmac
import importlib
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.api import deps
from backend.api.routers import (
    dialogue,
    media,
    platform,
    synthesis,
    system,
    timbre,
    training,
    voices,
)
from backend.infra.gpu import GpuBusyTimeout
from backend.infra.logging import configure_logging, get_logger
from backend.infra.version import APP_VERSION
from backend.services import core, media_ingest
from backend.services.job_store import JobStore
from backend.services.request_guard import RequestGuardMiddleware
from backend.services.synthesis_jobs import SYNTHESIS_JOBS

logger = get_logger("xianghua.app")

#: Product routers, in mount order. Each is mounted under both ``/api`` and ``/v1``.
ROUTERS = (system, synthesis, voices, timbre, dialogue, training, media, platform)

__all__ = ["SYNTHESIS_JOBS", "app", "create_app"]


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Start-up work that must not delay the first request.

    Both steps are best-effort by design: a broken job store or a GPU that is
    busy with a training run must not stop the API from serving ``/api/health``
    and the WebUI shell.
    """
    configure_logging()
    store = JobStore(core.CONFIG_DIR)
    try:
        SYNTHESIS_JOBS.enable_persistence(store)
    except Exception as exc:  # pragma: no cover - disk-dependent
        logger.warning("任务快照持久化启用失败，重启后历史任务不可见：%s", exc)
    # Bound the on-disk job history at start-up. Before this, snapshots were
    # never removed and the directory grew for the life of the install.
    try:
        purged = store.purge(keep=200)
        if purged:
            logger.info("启动清理：删除 %s 个过期任务快照。", purged)
    except Exception as exc:  # pragma: no cover - disk-dependent
        logger.warning("任务快照清理失败：%s", exc)
    _recover_interrupted_work()
    core.SYNTHESIS_BACKEND.start_warmup(core.load_config())
    logger.info("像话 API 已启动。")
    yield
    logger.info("像话 API 已停止。")


#: Services that persist "task is running" markers and therefore need a
#: start-up recovery pass: a process killed mid-run leaves those markers behind
#: and the UI would otherwise show a job as running forever.
_RECOVERY_HOOKS = (
    ("backend.services.training", "recover_interrupted_steps"),
    ("backend.services.media_sessions", "recover_interrupted"),
)


def _recover_interrupted_work() -> None:
    """Run every known interruption-recovery hook; a missing/broken one is not fatal.

    The hooks are imported lazily and looked up with ``getattr`` on purpose: the
    services that own the persisted state implement them, and this composition
    root must keep starting even if one of them has not landed yet or crashes
    on a damaged state file.
    """
    for module_name, func_name in _RECOVERY_HOOKS:
        try:
            module = importlib.import_module(module_name)
            recover = getattr(module, func_name, None)
            if not callable(recover):
                continue
            summary = recover()
            logger.info(
                "启动恢复 %s.%s 完成：%s", module_name.rsplit(".", 1)[-1], func_name, summary
            )
        except Exception as exc:  # pragma: no cover - damaged state must not block boot
            logger.warning(
                "启动恢复 %s.%s 失败（不影响启动）：%s",
                module_name.rsplit(".", 1)[-1],
                func_name,
                exc,
            )


def _install_exception_handlers(app: FastAPI) -> None:
    """One error shape for the whole API: ``{"detail": <中文>, "code": <STABLE>}``."""
    # Imported lazily so the composition root does not drag the retention /
    # config modules in at import time (they are also imported by routers).
    from backend.services import config_store, retention

    @app.exception_handler(config_store.ConfigUnavailableError)
    async def config_unavailable(_request: Any, exc: Exception) -> JSONResponse:
        """503 + refusal to save: never overwrite a config file we could not read.

        503 (not 409) because the caller may simply retry — the file is locked by
        another program for a moment, not permanently gone.
        """
        logger.warning("拒绝保存配置：%s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "detail": str(exc)
                or "配置文件暂时读不到，已拒绝保存以免覆盖用户配置。",
                "code": "CONFIG_UNAVAILABLE",
            },
        )

    @app.exception_handler(retention.RetentionUnavailableError)
    async def retention_unavailable(_request: Any, exc: Exception) -> JSONResponse:
        """409: the prune would delete based on a reference list we could not read."""
        logger.warning("中止清理：%s", exc)
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc) or "引用清单读不到，已中止清理。", "code": "RETENTION_REFERENCE_UNAVAILABLE"},
        )

    @app.exception_handler(media_ingest.MediaIngestError)
    async def media_ingest_error(_request: Any, exc: media_ingest.MediaIngestError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"detail": str(exc), "code": "MEDIA_INGEST_FAILED"},
        )

    @app.exception_handler(GpuBusyTimeout)
    async def gpu_busy_error(_request: Any, exc: GpuBusyTimeout) -> JSONResponse:
        """Another job owns the card: 409 with the holder named, not a 500."""
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "code": "GPU_BUSY", "holder": exc.holder},
        )

    @app.exception_handler(StarletteHTTPException)
    async def api_error(_request: Any, exc: StarletteHTTPException) -> JSONResponse:
        """Give every error a stable ``code`` next to the human ``detail``.

        The WebUI reads ``detail`` and keeps working; API clients can branch on
        ``code`` without parsing Chinese prose.
        """
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail:
            return JSONResponse(status_code=exc.status_code, content=detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": detail if isinstance(detail, str) else str(detail),
                "code": deps._error_code(exc.status_code),
            },
        )


def _api_token() -> str:
    """The per-launch API token, or "" when the API is unauthenticated (dev/browser)."""
    return (os.environ.get("XIANGHUA_API_TOKEN") or "").strip()


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built SPA, if a build exists.

    Mounted last so a real API route always wins. The catch-all refuses to
    answer for ``api/``/``v1/`` paths (a mistyped API URL must be a JSON 404, not
    the HTML shell) and refuses to resolve outside ``dist``.
    """
    frontend_dist = Path(os.environ.get("XIANGHUA_FRONTEND_DIST", core.REPO_ROOT / "frontend" / "dist"))
    if not frontend_dist.is_dir():
        return
    assets = frontend_dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def frontend_root(t: str = "") -> FileResponse:
        """Entry page; ``?t=<token>`` plants the auth cookie for the desktop shell.

        The shell opens ``http://127.0.0.1:<port>/?t=<token>`` and every later
        same-origin request carries the cookie, so destructive ``/api`` calls do
        not need a custom header. A wrong/absent token must not 403 here: the
        page is exactly where the user lands, and the API guard gives the real
        error message if the cookie is missing.
        """
        response = FileResponse(frontend_dist / "index.html")
        expected = _api_token()
        if expected and t and hmac.compare_digest(str(t), expected):
            # HttpOnly: page scripts cannot read the token back out (XSS blast
            # radius stays "call the local API", not "steal the launch token").
            response.set_cookie("t", expected, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/{frontend_path:path}", include_in_schema=False)
    def frontend(frontend_path: str) -> FileResponse:
        if frontend_path.startswith(("api/", "v1/")):
            raise HTTPException(status_code=404, detail="接口不存在。")
        # 路径解析后必须仍落在 dist 内：百分号编码的 ../ 或绝对盘符
        # （例如 /%2e%2e/%2e%2e/backend/app.py）不允许读到 dist 外的文件。
        dist_root = frontend_dist.resolve()
        candidate = (frontend_dist / frontend_path).resolve()
        if frontend_path and candidate.is_relative_to(dist_root) and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(frontend_dist / "index.html")


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="XiangHua API", version=APP_VERSION, lifespan=_lifespan)
    # Order matters: middleware added later sits *outside*, so the guard — which
    # validates Host/Origin and rejects /v1 calls without a key before the body is
    # read — is registered after CORS on purpose.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestGuardMiddleware)

    _install_exception_handlers(app)

    # One handler set, two prefixes: ``/api`` for the bundled WebUI, ``/v1`` as the
    # public contract, so an internal UI change can never silently shift the API.
    for prefix in ("/api", "/v1"):
        for module in ROUTERS:
            app.include_router(module.router, prefix=prefix)

    _mount_frontend(app)
    return app


app = create_app()
