# Seed: load the provided dataset (data/*.json) with the ids unchanged (R001, D0001...).
# Safe to run again and again: rows that already exist are skipped.
# Run from backend/:  python -m app.seed

import asyncio
import logging
import json
from pathlib import Path

import asyncpg

from app.injection_filter import sanitize_description


# Insert restaurants (with cleaned descriptions) and dishes, then return the counts.
async def seed(dsn: str, data_dir: Path) -> dict[str, int]:
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8"))

    conn = await asyncpg.connect(dsn)
    try:
        async with conn.transaction():
            await conn.executemany(
                """INSERT INTO restaurants (id, name, city, cuisine, description, description_clean,
                       description_flagged, lat, lng, rating, open_hours, is_open, price_band)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
                   ON CONFLICT (id) DO NOTHING""",
                [
                    (r["id"], r["name"], r["city"], r["cuisine"], r["description"],
                     *sanitize_description(r["description"]),
                     r["lat"], r["lng"], r["rating"], r["open_hours"], r["is_open"], r["price_band"])
                    for r in restaurants
                ],
            )
            await conn.executemany(
                """INSERT INTO dishes (id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                       allergens, price, prep_minutes, rating)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                   ON CONFLICT (id) DO NOTHING""",
                [
                    (d["id"], d["restaurant_id"], d["name"], d["veg_type"], d["jain_friendly"],
                     d["spice_level"], d["allergens"], d["price"], d["prep_minutes"], d["rating"])
                    for d in dishes
                ],
            )
        counts = {
            "restaurants": await conn.fetchval("SELECT count(*) FROM restaurants"),
            "dishes": await conn.fetchval("SELECT count(*) FROM dishes"),
            "flagged": await conn.fetchval("SELECT count(*) FROM restaurants WHERE description_flagged"),
        }
    finally:
        await conn.close()
    return counts


# Command line: use the DATABASE_URL and data folder from .env.
def main() -> None:
    from app.config import settings
    from app.logging_config import setup_logging

    s = settings()
    setup_logging(s.log_level)
    logging.getLogger("twiggy.seed").info("Seeded: %s", asyncio.run(seed(s.database_url, s.data_dir)))


if __name__ == "__main__":
    main()
