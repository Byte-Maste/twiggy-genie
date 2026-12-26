# Keep-alive: stop a free hosting plan (e.g. Render's) from putting the app to sleep.
# A free Render web service sleeps after ~15 minutes without incoming traffic, which would pause the order
# simulator and drop open chats. While the app runs, this calls its own public /api/health every few minutes,
# which counts as traffic. Render tells the app its public URL in RENDER_EXTERNAL_URL; KEEP_ALIVE_URL overrides
# it; with neither (e.g. on your laptop) nothing runs.

import asyncio
import logging
import time
import urllib.request

log = logging.getLogger("twiggy.keepalive")


# One ping. Blocking (urllib), so it runs in a thread and never stalls the event loop.
def ping(url: str, timeout: float = 20) -> int:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.status


class KeepAlive:
    def __init__(self, base_url: str | None, every_minutes: float = 10):
        self.url = f"{base_url.rstrip('/')}/api/health" if base_url else None
        self.every_seconds = every_minutes * 60
        self.task: asyncio.Task | None = None
        self.wake = asyncio.Event()
        self.pings = 0

    # Start pinging when the app starts (only if we know our public URL).
    def start(self) -> None:
        if not self.url:
            log.info("keep-alive off (no public URL: set KEEP_ALIVE_URL, or Render sets RENDER_EXTERNAL_URL)")
            return
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self.loop(), name="keep-alive")
        log.info("keep-alive on: GET %s every %.0f min", self.url, self.every_seconds / 60)

    # Wait, ping, repeat. A failed ping is logged and the loop keeps going.
    async def loop(self) -> None:
        while not self.wake.is_set():
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.every_seconds)
                break  # stop() was called
            except asyncio.TimeoutError:
                pass
            started = time.perf_counter()
            try:
                status = await asyncio.to_thread(ping, self.url)
                self.pings += 1
                log.info("keep-alive ping -> %d in %.0f ms", status, (time.perf_counter() - started) * 1000)
            except Exception as e:
                log.warning("keep-alive ping FAILED: %s", e)

    # Stop when the app stops.
    async def stop(self) -> None:
        self.wake.set()
        if self.task is not None:
            await self.task
            self.task = None
