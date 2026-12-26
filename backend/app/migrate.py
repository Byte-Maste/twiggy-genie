# Migrate: apply the SQL files in backend/migrations/ in order, each in its own transaction,
# and remember which ones ran (schema_migrations table).
# Run from backend/:  python -m app.migrate

import asyncio
import logging
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"


# Apply every migration that hasn't run yet. Returns the names applied now.
async def migrate(dsn: str) -> list[str]:
    conn = await asyncpg.connect(dsn)
    applied_now: list[str] = []
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute("INSERT INTO schema_migrations (version) VALUES ($1)", path.name)
            applied_now.append(path.name)
    finally:
        await conn.close()
    return applied_now


# Command line: use the DATABASE_URL from .env.
def main() -> None:
    from app.config import settings
    from app.logging_config import setup_logging

    setup_logging(settings().log_level)
    applied = asyncio.run(migrate(settings().database_url))
    logging.getLogger("twiggy.migrate").info("Applied %d migration(s): %s", len(applied),
                                               ", ".join(applied) or "none pending")


if __name__ == "__main__":
    main()
