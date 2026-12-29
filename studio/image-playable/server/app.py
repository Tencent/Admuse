"""AdCreativeBuddy FastAPI entrypoint.

Mounts:
  GET  /  and /chat     -> static/index.html
  GET  /share/{token}   -> read-only share view (public via token)
  GET  /static/*        -> frontend static assets
  GET  /healthz         -> health check & capability probe
  /api/chat/*           -> chat sessions, artifacts, sharing
  /api/auth/*           -> local cookie login / logout / me
  /api/admin/*          -> user management & activity analytics (admin only)

Authentication:
  - Defaults to single-user local mode (`AUTH_DISABLED=1`).
  - Set `AUTH_DISABLED=0` to require local username/password login backed by
    `$ADCREATIVEBUDDY_DATA_ROOT/state/users.db` (overridable via `AUTH_USERS_DB`).
"""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from urllib.parse import quote


def _maybe_bootstrap_demo_data() -> None:
    """Idempotently seed demo data before DB/session singletons initialize."""
    raw = (os.environ.get("ADCREATIVEBUDDY_INIT_DEMO") or "").strip().lower()
    if raw not in ("1", "true", "yes", "on"):
        return
    # The optional demo database includes a shared demonstration account.
    if os.environ.get("AUTH_DISABLED", "1").strip().lower() in ("0", "false", "no", "off"):
        logging.getLogger("adcreativebuddy.app").warning("Skipping local demo seed with authentication enabled")
        return
    repo_root = Path(__file__).resolve().parents[1]
    data_root_raw = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    if not data_root_raw:
        data_root = (repo_root / "var").resolve()
        os.environ["ADCREATIVEBUDDY_DATA_ROOT"] = str(data_root)
    else:
        data_root = Path(data_root_raw).expanduser().resolve()
    session_index_db = data_root / "state" / "session_index.db"
    if session_index_db.is_file() and session_index_db.stat().st_size > 0:
        return
    try:
        from scripts.init_demo_data import maybe_init_demo_data
        res = maybe_init_demo_data(data_root)
        logging.getLogger("adcreativebuddy.app").info("demo_seed.bootstrap · %s", res.get("status"))
    except Exception:
        logging.getLogger("adcreativebuddy.app").exception("demo_seed.bootstrap_fail")


_maybe_bootstrap_demo_data()

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from server.auth import (
    admin_router,
    auth_disabled,
    auth_router,
    events_router,
    init_users_db,
    record_event,
    resolve_user_from_request,
)
from server.config import (
    STATIC_DIR,
    USERS_DB_PATH,
    env,
    is_ags_mode,
    sandbox_mode,
)
from server.logging_setup import setup_logging
from server.routes import (
    ags_mcp,
    assets,
    catalog,
    chat,
    creative_assets,
    data_api,
    health,
    hotspot,
    memory,
    uploads,
)
from server.routes import (
    trace as trace_routes,
)

setup_logging()
logger = logging.getLogger("adcreativebuddy.app")

BOOTSTRAP_ADMIN_USER = env("AUTH_BOOTSTRAP_ADMIN_USER", "admin")

if not auth_disabled():
    init_users_db(USERS_DB_PATH)
    _explicit_pw = env("AUTH_BOOTSTRAP_PASSWORD")
    _bootstrap_pw = _explicit_pw or secrets.token_urlsafe(16)
    try:
        from server.auth import bootstrap_admin as _bootstrap_admin
        _bs = _bootstrap_admin(USERS_DB_PATH, BOOTSTRAP_ADMIN_USER, _bootstrap_pw)
        if _bs == "created":
            if _explicit_pw:
                logger.info("[auth] bootstrap_admin: created admin user=%s", BOOTSTRAP_ADMIN_USER)
            else:
                logger.warning(
                    "[auth] bootstrap_admin: created admin user=%s with a random password "
                    "(not logged for security). Set AUTH_BOOTSTRAP_PASSWORD before first boot "
                    "or reset the password in users.db.",
                    BOOTSTRAP_ADMIN_USER,
                )
        else:
            logger.info("[auth] bootstrap_admin: %s (user=%s)", _bs, BOOTSTRAP_ADMIN_USER)
    except Exception:
        logger.exception("auth.bootstrap_fail")
else:
    logger.info(
        "[auth] AUTH_DISABLED=1 · single-user local mode (user=%s)",
        env("AUTH_DISABLED_USERNAME", "default"),
    )


def _cors_origins() -> list[str]:
    raw = env("CORS_ALLOW_ORIGINS")
    if raw:
        return [o.strip() for o in raw.split(",") if o.strip()]
    return [
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://localhost:9092",
        "http://127.0.0.1:9092",
    ]


app = FastAPI(title="AdCreativeBuddy", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(ags_mcp.router)
app.include_router(data_api.router, prefix="/api/data")
app.include_router(chat.router, prefix="/api/chat")
app.include_router(catalog.router, prefix="/api")
app.include_router(hotspot.router, prefix="/api")
app.include_router(assets.router, prefix="/api")
app.include_router(creative_assets.router, prefix="/api")
app.include_router(memory.router, prefix="/api")
app.include_router(uploads.router, prefix="/api")
app.include_router(auth_router)
app.include_router(events_router)
app.include_router(admin_router)
app.include_router(chat.admin_sessions_router)
app.include_router(trace_routes.router)


PUBLIC_PATHS = {"/login.html", "/favicon.ico"}
PUBLIC_PREFIXES = ("/static/", "/share/", "/healthz")
_PUBLIC_API_PREFIXES = (
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/version",
)
_APP_PAGES = {"/", "/chat", "/chat/"}


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS or any(path.startswith(p) for p in PUBLIC_PREFIXES):
        return await call_next(request)

    if any(path.startswith(p) for p in _PUBLIC_API_PREFIXES):
        return await call_next(request)

    if path.startswith("/api/chat/share/"):
        return await call_next(request)

    # Host MCP & LLM proxy callbacks authenticate per-turn via ephemeral webhook_token
    if path.startswith(("/api/ags-mcp/", "/api/ags-llm/")):
        return await call_next(request)

    # Read-only data API authenticates via DATA_API_TOKEN / loopback check
    if path == "/api/data" or path.startswith("/api/data/"):
        return await call_next(request)

    user = None
    try:
        user = resolve_user_from_request(request)
    except Exception:
        logger.exception("auth.resolve_fail · path=%s", path)

    if user is None:
        wants_html = (
            path in _APP_PAGES
            or path.endswith(".html")
            or path.endswith("/")
            or path == ""
            or "/" not in path.rstrip("/")
        )
        if path.startswith("/api/"):
            return JSONResponse(
                {"detail": "未登录或会话已过期"},
                status_code=401,
                headers={"X-Auth-Hint": "cookie"},
            )
        if not wants_html:
            return PlainTextResponse(
                "401 Unauthorized",
                status_code=401,
                headers={"X-Auth-Hint": "cookie"},
            )
        next_url = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(
            url=f"/login.html?next={quote(next_url, safe='')}",
            status_code=302,
        )

    request.state.user = user
    is_api = path.startswith("/api/")
    if (
        path.endswith("/admin.html")
        or path == "/admin-trace.html"
        or path.startswith("/api/admin")
    ) and not user.is_admin:
        if is_api:
            return JSONResponse({"detail": "需要管理员权限"}, status_code=403)
        return PlainTextResponse("403 Forbidden: 仅限管理员访问", status_code=403)

    try:
        from server.auth import record_user_activity
        record_user_activity(user.id)
        if not is_api and (path.endswith(".html") or path in _APP_PAGES or path == ""):
            record_event(
                user_id=user.id,
                event_type="page_view",
                cluster_id=path,
                ip=request.client.host if request.client else "",
                ua=request.headers.get("user-agent", ""),
            )
    except Exception:
        pass
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
@app.get("/chat")
@app.get("/chat/")
def index(request: Request) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/login.html")
def login_page() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "login.html"))


@app.get("/admin")
@app.get("/admin.html")
def admin_page(request: Request) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "admin.html"))


@app.get("/admin-trace.html")
def admin_trace_page(request: Request) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "admin-trace.html"))


@app.get("/ops/hotspot")
@app.get("/ops/hotspot.html")
def hotspot_ops_page(request: Request) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "hotspot_ops.html"))


@app.get("/share/{token}")
def share_view(token: str) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.on_event("shutdown")
def _shutdown() -> None:
    try:
        from server.routes.hotspot import stop_scheduler
        stop_scheduler()
    except Exception:
        logger.exception("hotspot.scheduler.stop_fail")
    return None


@app.on_event("startup")
def _startup() -> None:
    import threading

    mode = sandbox_mode()
    if is_ags_mode():
        from server.config import require_ags_config
        require_ags_config()
    logger.info(
        "adcreativebuddy started · sandbox_mode=%s · static=%s users_db=%s",
        mode,
        STATIC_DIR,
        USERS_DB_PATH,
    )

    try:
        from server.skills_registry.loader import executable_scripts, load_skills
        for _sk in load_skills():
            executable_scripts(_sk)
    except Exception:
        logger.exception("skills_warmup_failed")

    try:
        from server.routes.hotspot import start_scheduler
        start_scheduler()
    except Exception:
        logger.exception("hotspot.scheduler.start_fail")

    def _warm_hotspot() -> None:
        try:
            from server.routes.hotspot import warm_caches
            warm_caches()
        except Exception:
            logger.exception("hotspot.warm_fail")

    threading.Thread(target=_warm_hotspot, name="hotspot-warm", daemon=True).start()

    try:
        from server.agent.session_index import get_index
        get_index()
    except Exception:
        logger.exception("session_index_warmup_failed")

    if is_ags_mode():
        try:
            from server.agent.ags_sandbox import ags_manager
            threading.Thread(
                target=ags_manager.warmup_assets_cache,
                daemon=True,
                name="ags-assets-warmup",
            ).start()
        except Exception:
            logger.exception("ags_assets_warmup_failed")

    try:
        def _bootstrap_assets() -> None:
            try:
                from server.agent.asset_index import get_asset_index
                from server.routes.chat import _sessions
                idx = get_asset_index()
                if idx.needs_session_backfill():
                    res = idx.backfill_sessions(_sessions.list_all())
                    idx.mark_session_backfill(str(res))
                    logger.info("assets.backfill_done · %s", res)
            except Exception:
                logger.exception("assets.backfill_fail")

        threading.Thread(
            target=_bootstrap_assets, daemon=True, name="assets-backfill"
        ).start()
    except Exception:
        logger.exception("assets.backfill_spawn_fail")

    try:
        def _bootstrap_trace() -> None:
            try:
                from server.agent.trace_index import get_trace_index
                from server.routes.chat import _sessions
                res = get_trace_index().backfill_sessions(_sessions.list_all())
                logger.info("trace.backfill_done · %s", res)
            except Exception:
                logger.exception("trace.backfill_fail")

        threading.Thread(
            target=_bootstrap_trace, daemon=True, name="trace-backfill"
        ).start()
    except Exception:
        logger.exception("trace.backfill_spawn_fail")
