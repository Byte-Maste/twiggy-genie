# Rate limit: a small in-memory sliding window (fine for one server process).

import time
from collections import defaultdict, deque

from app.errors import AppError

_hits: dict[str, deque[float]] = defaultdict(deque)
_windows: dict[str, float] = {}   # key -> its window, so old keys can be forgotten
MAX_KEYS = 10_000                 # above this many keys, drop the ones with no recent hits


# Forget keys whose last hit is older than their window, so the dictionary can't grow for ever.
def forget_old_keys(now: float) -> None:
    for key in [k for k, hits in _hits.items() if not hits or now - hits[-1] > _windows.get(k, 60.0)]:
        _hits.pop(key, None)
        _windows.pop(key, None)


# Allow `limit` requests per `window_seconds` for this key, e.g. "login:127.0.0.1".
def check(key: str, limit: int, window_seconds: float = 60.0) -> None:
    now = time.monotonic()
    if len(_hits) > MAX_KEYS:
        forget_old_keys(now)
    hits = _hits[key]
    _windows[key] = window_seconds
    while hits and now - hits[0] > window_seconds:
        hits.popleft()
    if len(hits) >= limit:
        raise AppError("RATE_LIMITED", "Too many requests, slow down", 429)
    hits.append(now)
