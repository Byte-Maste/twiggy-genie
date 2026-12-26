# Order events: in-process publish/subscribe for live order status (feeds the SSE stream).
# Works because the app runs as one process with one event loop.

import asyncio
from collections import defaultdict

_subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)


# A listener (an open SSE connection) starts listening to one order.
def subscribe(order_id: str) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    _subscribers[order_id].add(queue)
    return queue


# The listener disconnected: stop sending to it.
def unsubscribe(order_id: str, queue: asyncio.Queue) -> None:
    _subscribers[order_id].discard(queue)
    if not _subscribers[order_id]:
        _subscribers.pop(order_id, None)


# Send an event to everyone listening to this order. A stuck listener is skipped, never waited for.
def publish(order_id: str, event: dict) -> None:
    for queue in list(_subscribers.get(order_id, ())):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass
