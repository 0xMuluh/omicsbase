"""OmicsBase Gateway for OpenHands v1.x (Agent Canvas + Agent Server).

Main application entrypoint configuring CORS, static asset mounting,
and modular routers for sessions, proxying, Monaco editor, and reports.
"""
import asyncio
import hmac
import os
from importlib.metadata import entry_points

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.requests import HTTPConnection
from starlette.routing import Match

from gateway.auth import get_authenticated_user, request_is_authorized
from gateway.core import ADDONS_DISABLED, ASSETS_DIR, MODELS_KEY, ROIHU, get_session_api_key, logger
from gateway.models import LentModels
from gateway.sessions import router as sessions_router
from gateway.proxy import router as proxy_router
from gateway.editor import router as editor_router
from gateway.report import router as report_router
from gateway.project import router as project_router
from gateway.publish import router as publish_router
from gateway.freelimit import watch_free_limits

app = FastAPI(title="OmicsBase OpenHands Gateway", version="1.0.0")

# Credentialed cross-origin requests come only from the OmicsBase app (DOMAIN_CLIENT), also in a
# session container of a server install, which the launcher gives the app's address. A Roihu
# job is not given it: there the job's session key guards every request, and Caddy adds the key
# only for the app's and the Reports page's own requests (deployment/roihu/roihu_router.py).
APP_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("DOMAIN_CLIENT", "").split(",") if o.strip()]
if ROIHU and not APP_ORIGINS:
    origins = {"allow_origin_regex": r"https?://.*"}
else:
    origins = {"allow_origins": APP_ORIGINS}
app.add_middleware(
    CORSMiddleware,
    **origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def has_session_key(caller: HTTPConnection) -> bool:
    key = get_session_api_key()
    given = caller.headers.get("X-Session-API-Key", "")
    return bool(key) and hmac.compare_digest(given.encode(), key.encode())


if ROIHU:
    @app.middleware("http")
    async def require_session_key(request: Request, call_next):
        """Other users on the compute node can reach this port; only the owner's
        requests (Caddy adds the job's key) get through."""
        if request.method != "OPTIONS" and request.url.path != "/api/omicsbase/health" and not has_session_key(request):
            return Response(status_code=401)
        return await call_next(request)


# Mount static assets for custom Monaco editor
if ASSETS_DIR.is_dir():
    app.mount("/api/omicsbase/assets", StaticFiles(directory=str(ASSETS_DIR)), name="editor-assets")


@app.get("/api/omicsbase/auth")
async def login_gate(request: Request):
    """Caddy forward_auth check for the public OpenHands host."""
    return Response(status_code=204 if request_is_authorized(request) else 401)


@app.on_event("startup")
async def start_free_limit_watch():
    """Move OpenCode conversations off a free model once it reaches its usage limit."""
    app.state.free_limit_watch = asyncio.create_task(watch_free_limits())


@app.get("/api/omicsbase/health")
async def health():
    return {"status": "ok", "service": "omicsbase-gateway"}


# Include modular routers
app.include_router(sessions_router)
app.include_router(proxy_router)
app.include_router(editor_router)
app.include_router(report_router)
app.include_router(project_router)
app.include_router(publish_router)


class AddonCallerCheck:
    """The core's caller check for whatever an add-on's register(app) added: routes, mounts and
    websockets alike. A request whose route, the first that matches in full, is not one of the
    core routes needs the session key on Roihu and a signed-in user elsewhere, else 401. Only
    CORS preflights pass unchecked: CORSMiddleware answers them itself, as Starlette's does for
    an OPTIONS request with Origin and Access-Control-Request-Method."""

    def __init__(self, app, core_routes):
        self.app, self.core_routes = app, core_routes

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            caller = HTTPConnection(scope)
            preflight = scope.get("method") == "OPTIONS" and "origin" in caller.headers \
                and "access-control-request-method" in caller.headers
            route = next((r for r in app.router.routes if r.matches(scope)[0] == Match.FULL), None)
            if not preflight and not any(route is core for core in self.core_routes) and not (
                has_session_key(caller) if ROIHU else get_authenticated_user(caller)
            ):
                await Response(status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


# Add-on routers: each entry point in the group omicsbase.reports is a register(app), called
# after the core routes.
addons = [] if ADDONS_DISABLED else sorted(entry_points(group="omicsbase.reports"), key=lambda ep: ep.name)
if addons:
    app.add_middleware(AddonCallerCheck, core_routes=tuple(app.router.routes))
for addon in addons:
    try:
        addon.load()(app)
    except Exception:
        logger.exception(f"Reports add-on {addon.name} failed to register; continuing without it")

# Last, so around everything above.
if MODELS_KEY:
    app.add_middleware(LentModels)
