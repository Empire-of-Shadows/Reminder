"""FastAPI application for the ImperialReminder web dashboard."""

import asyncio
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from dashboard import db
from dashboard._engine.activity import activity_middleware, setup_dashboard_logging
from dashboard._engine.auth.csrf import csrf_endpoint, csrf_middleware
from dashboard._engine.auth.session import (
    ensure_oauth_state_ttl_index,
    ensure_session_ttl_index,
)
from dashboard._engine.hidden_routes import is_api_path, unknown_address
from dashboard.config import CORS_ORIGINS, IS_PRODUCTION
from dashboard.holiday_brand import SEASONAL_CACHE_CONTROL, is_seasonal_path, seasonal_file
from dashboard._engine.permissions import make_permission_router
from dashboard._engine.rate_limit import rate_limit_middleware
from dashboard._engine.auth.oauth import router as auth_router
from dashboard.auth.panel_role import require_panel_access
from dashboard.routers.audit_log import router as audit_log_router
from dashboard.routers.dashboard import router as dashboard_router
from dashboard.routers.discord_objects import router as discord_objects_router
from dashboard.routers.member import router as member_router
from dashboard.routers.overview import router as overview_router
from dashboard.routers.settings import router as settings_router
from dashboard.routers.staff import router as staff_router
from dashboard.routers.user_data import router as user_data_router
from status_push import start_status_push, stop_status_push
from storage.log import get_logger
from storage.settings.permissions import MANIFEST

# Configure the sinks before anything logs. Without this the process keeps
# loguru's default DEBUG handler and prints every library's debug output; with
# it the dashboard logs at INFO (LOG_LEVEL still wins) to console + logs/.
setup_dashboard_logging("dashboard-reminder")

startup_logger = get_logger("dashboard.startup")
health_logger = get_logger("dashboard.health")

_frontend_dist = os.path.abspath(os.path.join(os.path.dirname(__file__), "frontend", "dist"))
_frontend_public = os.path.abspath(os.path.join(os.path.dirname(__file__), "frontend", "public"))
_index_html = os.path.join(_frontend_dist, "index.html")
_START_TIME = time.time()

# CSP matched to the Vite SPA: bundled JS/CSS from self, Google Fonts, and images
# from self and Discord's CDN (server icons, avatars; the nav icons ship with the
# build), the same image rule as the other dashboards. No inline scripts are emitted
# by the build, so script-src is 'self' with no 'unsafe-inline'.
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: https://cdn.discordapp.com; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "object-src 'none'"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    startup_logger.info("Dashboard starting up")
    await db.connect()
    await ensure_oauth_state_ttl_index()
    await ensure_session_ttl_index()
    # The dashboard's own Uptime Kuma push monitor (the bot pushes its own). Off when unset.
    push_task = start_status_push(
        os.getenv("KUMA_PUSH_URL_DASHBOARD"), _status_verdict, label="ImperialReminder dashboard",
    )
    startup_logger.info("Dashboard ready (frontend_built=%s)", os.path.isfile(_index_html))
    yield
    startup_logger.info("Dashboard shutting down")
    # Before the databases close, so a redeploy never pushes "Database unavailable".
    await stop_status_push(push_task)
    await db.close()


# No public API docs in production (security review 2026-11-21, same as TheCodex):
# /docs, /redoc and /openapi.json listed every route for any anonymous visitor.
_docs = {} if not IS_PRODUCTION else {"docs_url": None, "redoc_url": None, "openapi_url": None}
app = FastAPI(title="ImperialReminder Dashboard", lifespan=lifespan, **_docs)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.middleware("http")(csrf_middleware)
app.middleware("http")(rate_limit_middleware)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = _CSP
    if IS_PRODUCTION:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


# Registered last, so it is the outermost middleware and sees the final status -
# including the rate limiter's 429s and the CSRF check's 403s.
app.middleware("http")(activity_middleware)


# CSRF token + API/auth routes (registered first so they take priority over the
# static page fallback below).
app.add_api_route("/auth/csrf", csrf_endpoint, methods=["GET"])
app.include_router(auth_router, prefix="/auth")
app.include_router(dashboard_router, prefix="/api")
app.include_router(member_router, prefix="/api")
app.include_router(overview_router, prefix="/api")
app.include_router(settings_router, prefix="/api")
app.include_router(audit_log_router, prefix="/api")
app.include_router(discord_objects_router, prefix="/api")
app.include_router(user_data_router, prefix="/api")
app.include_router(staff_router, prefix="/api")
# GET /guilds/{id}/permission-incidents: the reminders and countdowns Discord refused in one
# server, for its admins, each with its Grant permissions link (2026-12-29).
app.include_router(
    make_permission_router(
        guild_admin=require_panel_access,
        incidents_collection=db.permission_incidents,
        manifest_getter=lambda: MANIFEST,
        record_grant_urls=True,
    ),
    prefix="/api",
)


# Each database gets this long to answer. Both pings run at once, so /health stays inside
# HealthCheck's 5 second poll timeout even when both are down.
_HEALTH_PING_TIMEOUT = 2.5


async def _ping(get_client, name: str) -> float | None:
    """One bounded ping: its round trip in ms, or None when it failed.

    The failure is logged; none of its detail reaches the response.
    """
    started = time.perf_counter()
    try:
        client = get_client()
        await asyncio.wait_for(client.admin.command("ping"), _HEALTH_PING_TIMEOUT)
        return round((time.perf_counter() - started) * 1000, 1)
    except Exception:
        health_logger.warning(f"Mongo health ping failed for the {name} database", exc_info=True)
        return None


async def _check() -> tuple[str, bool, bool, float | None]:
    """``(status, data_ok, sessions_ok, data_ping_ms)``, shared by /health and the Kuma push.

    ``database`` is the bot's own data (MONGO_URI): without it no page can read or save
    a setting, so a failure is ``unhealthy``, the rule the bot's own endpoint follows.
    ``sessions`` is the shared sign-in store: without it nobody can sign in but the public
    pages still load, so on its own it is ``degraded``.
    """
    from storage.settings.collections import db_manager

    data_ms, sessions_ms = await asyncio.gather(
        _ping(db_manager.get_client, "bot"),
        _ping(db._get_client, "shared sessions"),
    )
    data_ok, sessions_ok = data_ms is not None, sessions_ms is not None
    if not data_ok:
        status = "unhealthy"
    elif not sessions_ok:
        status = "degraded"
    else:
        status = "healthy"
    return status, data_ok, sessions_ok, data_ms


async def _status_verdict() -> tuple[str, str, float | None]:
    """``(status, message, ping_ms)`` for the dashboard's Uptime Kuma push monitor.

    The message is shown on the PUBLIC status page: plain words naming each failing check,
    "Online" when none fail. The ping is the round trip to the bot's own database.
    """
    status, data_ok, sessions_ok, data_ms = await _check()
    problems = []
    if not data_ok:
        problems.append("Database unavailable")
    if not sessions_ok:
        problems.append("Sign-in unavailable")
    return status, ", ".join(problems) or "Online", data_ms


@app.get("/health")
async def health():
    """Liveness plus both databases, per the fleet health contract (see ``_check``).

    ``unhealthy`` answers HTTP 503; ``degraded`` stays 200 (the monitor discards the body of
    any non-200, so a degraded answer must stay 200). The body carries statuses only - never
    a hostname, connection string or exception text.
    """
    status, data_ok, sessions_ok, _ = await _check()
    response = {
        "status": status,
        "timestamp": time.time(),
        "service": "ImperialReminder Dashboard",
        "component": "ImperialReminder Dashboard - WebUI",
        "uptime": int(time.time() - _START_TIME),
        "frontend_built": os.path.isfile(_index_html),
        "database_connected": data_ok,
        "sessions_connected": sessions_ok,
        "checks": {
            "database": {"status": "healthy" if data_ok else "unhealthy"},
            "sessions": {"status": "healthy" if sessions_ok else "unhealthy"},
        },
    }
    return JSONResponse(status_code=503 if status == "unhealthy" else 200, content=response)


# Serve bundled static assets (JS/CSS/images) from the Vite build.
if os.path.isdir(_frontend_dist):
    app.mount("/assets", StaticFiles(directory=os.path.join(_frontend_dist, "assets")), name="assets")


# SPA fallback - any unmatched GET returns index.html for client-side routing.
# Real files shipped in dist/ or public/ (favicons, brand images, robots.txt)
# are served directly first so the fallback doesn't swallow them.
@app.get("/{path:path}")
async def spa_fallback(request: Request, path: str):
    # An API address nothing serves is a plain 404, never the page: the hidden staff
    # routes answer exactly the same, so neither tells the other apart
    # (dashboard/_engine/hidden_routes.py, owner ruling 2026-12-23).
    if is_api_path(path):
        raise unknown_address(request)
    if path and ".." not in path:
        # The favicon and the bot avatar follow the holiday calendar under their fixed
        # addresses (dashboard/holiday_brand.py); a browser must ask again before reusing
        # its copy, on a holiday and off one, or the change would wait out its cache.
        seasonal = is_seasonal_path(path)
        headers = {"Cache-Control": SEASONAL_CACHE_CONTROL} if seasonal else None
        if seasonal:
            holiday_file = seasonal_file(path)
            if holiday_file is not None:
                return FileResponse(holiday_file, headers=headers)
        for root in (_frontend_dist, _frontend_public):
            candidate = os.path.normpath(os.path.join(root, path))
            if candidate.startswith(root) and os.path.isfile(candidate):
                return FileResponse(candidate, headers=headers)
    if os.path.isfile(_index_html):
        return FileResponse(_index_html)
    return {"error": "Frontend not built. Run: cd dashboard/frontend && npm run build"}


if __name__ == "__main__":
    import uvicorn
    from dashboard.config import HOST, PORT

    # Reload (file-watching, extra process) only in development. The container
    # entrypoint is `python -m dashboard.app`, so this path runs in production.
    # log_config=None leaves uvicorn's own loggers propagating into our loguru
    # sinks instead of installing a second, separately-formatted handler;
    # access_log=False because activity_middleware logs the same requests with
    # the actor and guild attached.
    uvicorn.run(
        "dashboard.app:app",
        host=HOST,
        port=PORT,
        reload=not IS_PRODUCTION,
        log_config=None,
        access_log=False,
    )
