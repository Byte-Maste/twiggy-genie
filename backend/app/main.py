# Main: builds the app. REST under /api, the MCP server under /mcp, plus two background jobs:
# the order simulator and the Genie worker pool.
# Run from backend/:  python -m uvicorn app.main:create_app --factory --port 8000
# One worker process only: the simulator, the SSE events and the chat sessions live in this process.

import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastmcp.utilities.lifespan import combine_lifespans

from app import (account, api_tokens, auth, cart, catalog, chat, config, database, eval_token, orders, profile,
                 email_sender, google_auth, retention, suggestions)
from app.agent_worker import AgentPool
from app.errors import AppError
from app.logging_config import setup_logging, short_id
from app.mcp_server import build_mcp
from app.keep_alive import KeepAlive
from app.order_simulator import OrderSimulator

api_log = logging.getLogger("twiggy.api")

ROUTERS = [auth.router, google_auth.router, account.router, profile.router, api_tokens.router, eval_token.router,
           catalog.router, cart.router, orders.router, suggestions.router, chat.router]


# Build the app. Tests pass their own settings; the server reads .env.
def create_app(settings: config.Settings | None = None) -> FastAPI:
    if settings is not None:
        config.configure(settings)
    s = config.settings()
    setup_logging(s.log_level)

    mcp_app = build_mcp().http_app(path="/mcp")
    simulator = OrderSimulator()
    eraser = OrderSimulator(retention.purge, retention.PURGE_INTERVAL_SECONDS)  # the same loop, hourly
    keep_alive = KeepAlive(s.keep_alive_url or s.render_external_url, s.keep_alive_minutes)
    agent_pool = AgentPool(
        workers=s.agent_workers, queue_max=s.agent_queue_max, idle_seconds=s.agent_idle_seconds,
        max_sessions=s.agent_max_sessions, turn_timeout=s.agent_turn_timeout_seconds,
        max_per_user=s.agent_max_conversations_per_user,
    )

    # Start: open the database, then start the simulator and the keep-alive. Stop: the reverse.
    @contextlib.asynccontextmanager
    async def database_and_simulator(_app: FastAPI) -> AsyncIterator[None]:
        await database.connect(s.database_url)
        simulator.start()
        eraser.start()
        keep_alive.start()
        try:
            yield
        finally:
            await keep_alive.stop()
            await email_sender.finish_sending()
            await eraser.stop()
            await simulator.stop()  # waits for the current tick to finish
            await database.close()

    # Start the Genie workers. On shutdown they close every agent's MCP client while /mcp is still up.
    @contextlib.asynccontextmanager
    async def genie_workers(_app: FastAPI) -> AsyncIterator[None]:
        await agent_pool.start()
        try:
            yield
        finally:
            await agent_pool.stop()

    # Lifespans start in this order and stop in reverse: agents first, then MCP, then the database.
    app = FastAPI(title="Twiggy Commerce API", version="0.1.0",
                  lifespan=combine_lifespans(database_and_simulator, mcp_app.lifespan, genie_workers))
    app.state.agent_pool = agent_pool

    # Our errors become {"code", "message", "details"} with the right HTTP status.
    @app.exception_handler(AppError)
    async def app_error(req: Request, e: AppError) -> JSONResponse:
        # Refusals and bad requests are normal traffic (INFO); auth failures and server-side problems are warnings.
        level = logging.WARNING if e.status in (401, 429) or e.status >= 500 else logging.INFO
        who = short_id(getattr(req.state, "user_id", None))
        api_log.log(level, "user=%s %s %s -> %d %s | %s", who, req.method, req.url.path, e.status, e.code,
                    e.message[:160])
        headers = {"WWW-Authenticate": "Bearer"} if e.status == 401 else None
        return JSONResponse({"code": e.code, "message": e.message, "details": e.details},
                            status_code=e.status, headers=headers)

    # Bad input (wrong types, out of range) uses the same error shape.
    @app.exception_handler(RequestValidationError)
    async def validation_error(req: Request, e: RequestValidationError) -> JSONResponse:
        # Only where, what and which kind: the raw errors repeat the input (a password, or bytes JSON can't hold).
        details = [{"loc": [str(x) for x in err.get("loc", [])], "msg": err.get("msg", ""), "type": err.get("type", "")}
                   for err in e.errors()]
        fields = ", ".join(".".join(str(x) for x in err.get("loc", [])) for err in e.errors())
        api_log.info("%s %s -> 422 VALIDATION_ERROR | bad fields: %s", req.method, req.url.path, fields[:160])
        return JSONResponse({"code": "VALIDATION_ERROR", "message": "Invalid request",
                             "details": details}, status_code=422)

    # GET /api/health: the database answers, plus the worker pool's numbers.
    @app.get("/api/health", tags=["health"])
    async def health() -> dict:
        await database.pool().fetchval("SELECT 1")
        return {"status": "ok", "agent": agent_pool.stats()}

    for router in ROUTERS:
        app.include_router(router, prefix="/api")

    # The built web app (web/dist) at /app, and / sends people there. In development Vite serves it instead.
    if (s.web_dist_dir / "index.html").exists():
        app.mount("/app", StaticFiles(directory=s.web_dist_dir, html=True), name="web")

        # GET / -> the web app
        @app.get("/", include_in_schema=False)
        async def home() -> RedirectResponse:
            return RedirectResponse("/app/")

    # Mounted last so it doesn't hide the /api routes. Serves /mcp.
    app.mount("/", mcp_app)
    return app
