# Database: one asyncpg connection pool for the whole app, plus a transaction helper.

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

_pool: asyncpg.Pool | None = None


# Every new connection reads and writes jsonb columns as Python dicts and lists.
async def _setup_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


# Open the pool when the app starts.
async def connect(dsn: str) -> None:
    global _pool
    _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10, init=_setup_connection)


# Close the pool when the app stops.
async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


# The open pool. Use it for single queries.
def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool is not connected")
    return _pool


# Run several queries as one transaction: all of them commit, or none do.
@asynccontextmanager
async def transaction() -> AsyncIterator[asyncpg.Connection]:
    async with pool().acquire() as conn:
        async with conn.transaction():
            yield conn
