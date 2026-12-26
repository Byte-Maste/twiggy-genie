# Rate limit: a small in-memory sliding window (fine for one server process).

import time
from collections import defaultdict, deque

from app.errors import AppError

_hits: dict[str, deque[float]] = defaultdict(deque)


# Allow `limit` requests per `window_seconds` for this key, e.g. "login:127.0.0.1".
def check(key: str, limit: int, window_seconds: float = 60.0) -> None:
    now = time.monotonic()
    hits = _hits[key]
    while hits and now - hits[0] > window_seconds:
        hits.popleft()
    if len(hits) >= limit:
        raise AppError("RATE_LIMITED", "Too many requests, slow down", 429)
    hits.append(now)
