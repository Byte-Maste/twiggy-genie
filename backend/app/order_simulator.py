# Order simulator: moves orders PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED.
# The stage durations add up to the order's ETA. SIM_SPEED makes time pass faster for demos.
#
# Background-worker patterns:
#   - each order is claimed with FOR UPDATE SKIP LOCKED, so two server processes never move the same order;
#   - a running/stopped guard: ticks never overlap, and shutdown waits for the current tick to finish;
#   - status_changed_at is set to when a step was DUE, so a server that slept catches up correctly.

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from uuid import UUID

from app import database, order_events
from app.config import settings

log = logging.getLogger("twiggy.simulator")

NEXT_STATUS = {"PLACED": "ACCEPTED", "ACCEPTED": "PREPARING", "PREPARING": "OUT_FOR_DELIVERY",
               "OUT_FOR_DELIVERY": "DELIVERED"}
ACTIVE_STATUSES = list(NEXT_STATUS)


# How many real minutes an order stays in each status. 1 + 1 + prep + (travel + 3) = prep + travel + 5 = ETA.
def stage_minutes(status: str, prep_minutes: int, travel_minutes: int) -> float:
    return {
        "PLACED": 1,
        "ACCEPTED": 1,
        "PREPARING": prep_minutes,
        "OUT_FOR_DELIVERY": travel_minutes + 3,
    }[status]


# Move ONE order forward as far as it is due, inside one transaction.
# SKIP LOCKED: if another process (or a cancel request) holds this order right now, skip it this tick.
async def advance_order(order_id: UUID, now: datetime, speed: float) -> list[dict]:
    moved: list[dict] = []
    async with database.transaction() as conn:
        row = await conn.fetchrow(
            """SELECT status, status_changed_at, prep_minutes, travel_minutes FROM orders
               WHERE id = $1 AND status = ANY($2::text[]) FOR UPDATE SKIP LOCKED""",
            order_id, ACTIVE_STATUSES,
        )
        if row is None:
            return moved

        status, changed = row["status"], row["status_changed_at"]
        while status in NEXT_STATUS:
            minutes = stage_minutes(status, row["prep_minutes"], row["travel_minutes"]) / speed
            due = changed + timedelta(minutes=minutes)
            if due > now:
                break
            nxt = NEXT_STATUS[status]
            await conn.execute("UPDATE orders SET status = $2, status_changed_at = $3, updated_at = now() "
                               "WHERE id = $1", order_id, nxt, due)
            await conn.execute("INSERT INTO order_events (order_id, status, at) VALUES ($1, $2, $3)",
                               order_id, nxt, due)
            moved.append({"status": nxt, "at": due.isoformat()})
            log.info("order=%s %s -> %s", str(order_id)[:8], status, nxt)
            status, changed = nxt, due

    # Tell live listeners only after the transaction has committed.
    for event in moved:
        order_events.publish(str(order_id), event)
    return moved


# One pass over all active orders. Uses the database clock, like every other time check.
async def tick() -> int:
    pool = database.pool()
    now = await pool.fetchval("SELECT now()")
    ids = await pool.fetch("SELECT id FROM orders WHERE status = ANY($1::text[]) ORDER BY created_at",
                           ACTIVE_STATUSES)
    speed = settings().sim_speed
    moved = 0
    for row in ids:
        moved += len(await advance_order(row["id"], now, speed))
    return moved


class OrderSimulator:
    # tick_fn can be swapped so tests can use a fake tick.
    def __init__(self, tick_fn: Callable[[], Awaitable[int]] = tick, interval: float | None = None):
        self.tick_fn = tick_fn
        self.interval = interval
        self.task: asyncio.Task | None = None
        self.running = False   # a tick is in progress
        self.stopped = False   # shutdown was asked for
        self.wake = asyncio.Event()

    # Start the loop when the app starts.
    def start(self) -> None:
        self.stopped = False
        self.wake = asyncio.Event()
        if self.interval is None:
            self.interval = settings().sim_interval_seconds
        self.task = asyncio.create_task(self.loop(), name="order-simulator")

    # Tick, wait, tick... A failing tick is logged and the loop keeps going.
    async def loop(self) -> None:
        while not self.stopped:
            self.running = True
            try:
                await self.tick_fn()
            except Exception:
                log.exception("background tick failed")
            finally:
                self.running = False
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    # Clean shutdown: no new ticks, and wait for the current one to finish (never cut it off mid-transaction).
    async def stop(self) -> None:
        self.stopped = True
        self.wake.set()
        if self.task is not None:
            await self.task
            self.task = None
