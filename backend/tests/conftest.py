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
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
import uvicorn

from app.config import REPO_ROOT, Settings
from app.migrate import migrate
from app.seed import seed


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
            database_url=test_dsn, jwt_secret="t" * 40, enforce_hours=False,
            sim_speed=1.0, sim_interval_seconds=0.2, preview_ttl_seconds=300,
            self_url=f"http://127.0.0.1:{port}", agent_workers=2, agent_queue_max=6,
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
