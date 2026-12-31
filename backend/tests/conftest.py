"""Test harness: a disposable Postgres database and a real uvicorn server over HTTP.

DATABASE_URL (from .env) must point at a role with CREATEDB. The suite creates
twiggy_test_<random>, migrates and seeds it, serves the app on a free port, and
drops the database afterwards. Nothing is mocked.
"""

import asyncio
import os
import secrets
import socket
import threading
import time
import uuid
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
import uvicorn

from app.config import REPO_ROOT, Settings
from app.migrate import migrate
from app.security import encode_session_jwt, hash_token
from app.genie_agent import GenieSession
from app.llm_client import LLMReply
from app.seed import seed


JWT_SECRET = "t" * 40


def _dsn_with_db(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=f"/{dbname}"))


def _base_dsn() -> str | None:
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    env = REPO_ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip()
    return None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Live:
    def __init__(self, base_url: str, dsn: str):
        self.base_url = base_url
        self.dsn = dsn

    def client(self, token: str | None = None) -> httpx.Client:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.Client(base_url=self.base_url, headers=headers, timeout=30)

    def user(self, diet: str = "nonveg", allergens: list[str] | None = None,
             city: str = "Bengaluru", budget: int = 500) -> str:
        with self.client() as c:
            r = c.post("/api/eval/token", json={"diet": diet, "allergens": allergens or [],
                                                "city": city, "budget": budget})
            assert r.status_code == 200, r.text
            return r.json()["token"]

    # A web login for the user behind an API token (only a web login may change the profile or tokens).
    def web(self, api_token: str) -> str:
        user_id = self.sql("SELECT user_id FROM api_tokens WHERE token_hash = $1", hash_token(api_token))[0]["user_id"]
        session_id = uuid.uuid4()
        token, expires = encode_session_jwt(JWT_SECRET, user_id, session_id, 60)
        self.sql("INSERT INTO sessions (id, user_id, expires_at) VALUES ($1, $2, $3)", session_id, user_id, expires)
        return token

    def sql(self, query: str, *args):
        async def _run():
            conn = await asyncpg.connect(self.dsn)
            try:
                return await conn.fetch(query, *args)
            finally:
                await conn.close()
        return asyncio.run(_run())


@pytest.fixture(scope="session")
def live():
    base = _base_dsn()
    if not base:
        pytest.skip("DATABASE_URL not set (see .env.example)")
    dbname = f"twiggy_test_{secrets.token_hex(4)}"
    test_dsn = _dsn_with_db(base, dbname)

    async def _create():
        conn = await asyncpg.connect(_dsn_with_db(base, "postgres"))
        try:
            await conn.execute(f'CREATE DATABASE "{dbname}"')
        finally:
            await conn.close()
        await migrate(test_dsn)
        await seed(test_dsn, REPO_ROOT / "data")

    async def _drop():
        conn = await asyncpg.connect(_dsn_with_db(base, "postgres"))
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        finally:
            await conn.close()

    asyncio.run(_create())
    try:
        from app.main import create_app
        port = _free_port()
        settings = Settings(
            database_url=test_dsn, jwt_secret=JWT_SECRET, enforce_hours=False,
            sim_speed=1.0, sim_interval_seconds=0.2, preview_ttl_seconds=300,
            self_url=f"http://127.0.0.1:{port}", agent_workers=2, agent_queue_max=6,
            eval_token_enabled=True,
            smtp_host=None, email_from=None,  # no emails, whatever .env says (test_account.py has its own server)
            agent_idle_seconds=8,  # reaper ticks every 2s in tests
            weather_enabled=False,
            google_client_id="test-client.apps.googleusercontent.com",  # no calls to the weather service from tests
        )
        app = create_app(settings)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 20
        while not server.started:
            if time.time() > deadline or not thread.is_alive():
                raise RuntimeError("test server failed to start")
            time.sleep(0.05)
        try:
            live = Live(f"http://127.0.0.1:{port}", test_dsn)
            live.app = app
            yield live
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    finally:
        asyncio.run(_drop())


# ---------- a scripted model for chat tests (the one stand-in: no real LLM) ----------

class ScriptedLLM:
    """Turn = one tool call (view_cart), then a reply. Sleeps to make concurrency observable."""
    live_calls = 0
    peak_calls = 0
    lock = threading.Lock()

    def __init__(self, delay: float = 0.4):
        self.delay = delay
        self.model = "scripted"

    async def chat(self, messages, tools, on_text=None):
        import asyncio
        cls = ScriptedLLM
        with cls.lock:
            cls.live_calls += 1
            cls.peak_calls = max(cls.peak_calls, cls.live_calls)
        try:
            await asyncio.sleep(self.delay)
        finally:
            with cls.lock:
                cls.live_calls -= 1
        if messages[-1]["role"] == "user" and tools:
            call = SimpleNamespace(id="call_1", function=SimpleNamespace(name="view_cart", arguments="{}"),
                                   model_dump=lambda: {"id": "call_1", "type": "function",
                                                       "function": {"name": "view_cart", "arguments": "{}"}})
            return LLMReply(content="", tool_calls=[call], prompt_tokens=10, completion_tokens=5)
        reply = "Your cart is empty. What would you like?"
        if on_text:  # stream the answer in pieces, like a real model
            for piece in ("Your cart ", "is empty. ", "What would you like?"):
                await on_text(piece)
        return LLMReply(content=reply, tool_calls=[], prompt_tokens=10, completion_tokens=8)


@pytest.fixture
def scripted(live):
    pool = live.app.state.agent_pool
    original = pool.session_factory
    pool.session_factory = lambda token: GenieSession(token, llm=ScriptedLLM())
    ScriptedLLM.peak_calls = 0
    pool.peak_turns = 0
    yield pool
    pool.session_factory = original
