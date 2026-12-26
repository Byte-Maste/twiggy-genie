# The order simulator's worker patterns: SKIP LOCKED claims, no overlapping ticks, clean shutdown.

import asyncio
import threading
import time

import asyncpg
import pytest

from app.order_simulator import OrderSimulator


def test_stop_waits_for_the_running_tick():
    async def go():
        finished = []

        async def slow_tick():
            await asyncio.sleep(0.3)
            finished.append(True)
            return 0

        sim = OrderSimulator(tick_fn=slow_tick, interval=0.05)
        sim.start()
        await asyncio.sleep(0.05)
        assert sim.running                 # a tick is in progress...
        await sim.stop()
        assert finished == [True]          # ...and shutdown let it finish instead of cutting it off
        assert not sim.running and sim.task is None
    asyncio.run(go())


def test_ticks_never_overlap():
    async def go():
        live_ticks, peak = 0, 0

        async def tick():
            nonlocal live_ticks, peak
            live_ticks += 1
            peak = max(peak, live_ticks)
            await asyncio.sleep(0.05)
            live_ticks -= 1
            return 0

        sim = OrderSimulator(tick_fn=tick, interval=0.0001)
        sim.start()
        await asyncio.sleep(0.4)
        await sim.stop()
        assert peak == 1
    asyncio.run(go())


def place_order(live, token):
    dish = live.sql("""SELECT d.id FROM dishes d JOIN restaurants r ON r.id = d.restaurant_id
                       WHERE r.city = 'Bengaluru' AND r.is_open AND d.veg_type = 'veg'
                         AND cardinality(d.allergens) = 0 ORDER BY d.id LIMIT 1""")[0]["id"]
    with live.client(token) as c:
        c.post("/api/cart/items", json={"dish_id": dish})
        cnf = c.post("/api/orders/preview").json()["confirmation_id"]
        return c.post("/api/orders", json={"confirmation_id": cnf}).json()["order_id"]


def status_of(live, order_id):
    return live.sql("SELECT status FROM orders WHERE id = $1::uuid", order_id)[0]["status"]


def wait_for(predicate, seconds=8):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


@pytest.mark.usefixtures("live")
def test_simulator_skips_orders_locked_by_someone_else(live):
    locked_order = place_order(live, live.user())   # created first, so the simulator reaches it first
    free_order = place_order(live, live.user())
    locked, release = threading.Event(), threading.Event()

    # Another "process" holds a row lock on the first order (and has made it overdue, uncommitted).
    def hold_lock():
        async def run():
            conn = await asyncpg.connect(live.dsn)
            try:
                async with conn.transaction():
                    await conn.execute("SELECT 1 FROM orders WHERE id = $1::uuid FOR UPDATE", locked_order)
                    await conn.execute("UPDATE orders SET status_changed_at = now() - interval '6 hours' "
                                       "WHERE id = $1::uuid", locked_order)
                    locked.set()
                    while not release.is_set():
                        await asyncio.sleep(0.05)
            finally:
                await conn.close()
        asyncio.run(run())

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert locked.wait(5)
    live.sql("UPDATE orders SET status_changed_at = now() - interval '6 hours' WHERE id = $1::uuid", free_order)

    # The simulator is not stuck behind the lock: it skips that order and finishes the free one.
    assert wait_for(lambda: status_of(live, free_order) == "DELIVERED")
    assert status_of(live, locked_order) == "PLACED"

    # Once the lock is released, the skipped order is picked up on a later tick.
    release.set()
    holder.join(5)
    assert wait_for(lambda: status_of(live, locked_order) == "DELIVERED")
