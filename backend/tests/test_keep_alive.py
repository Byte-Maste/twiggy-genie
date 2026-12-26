# Keep-alive: pings the app's own /api/health on a timer, stops cleanly, and does nothing without a URL.

import asyncio

import pytest

from app.keep_alive import KeepAlive


def test_no_url_means_no_task():
    async def go():
        keep = KeepAlive(None)
        keep.start()
        assert keep.task is None
        await keep.stop()
    asyncio.run(go())


@pytest.mark.usefixtures("live")
def test_pings_health_on_a_timer_and_stops_cleanly(live):
    async def go():
        keep = KeepAlive(live.base_url + "/", every_minutes=0.2 / 60)  # every 0.2s for the test
        keep.start()
        assert keep.url == f"{live.base_url}/api/health"
        await asyncio.sleep(1.0)
        await keep.stop()
        assert keep.task is None
        return keep.pings
    assert asyncio.run(go()) >= 3
