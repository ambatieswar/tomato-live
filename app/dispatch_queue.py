from __future__ import annotations

import asyncio
import logging
from .config import settings

queue: asyncio.Queue[str] = asyncio.Queue()
loop: asyncio.AbstractEventLoop | None = None
logger = logging.getLogger(__name__)


def set_loop(current_loop: asyncio.AbstractEventLoop):
    global loop
    loop = current_loop


def enqueue(order_id: str):
    if settings.redis_url:
        try:
            import redis

            client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
            client.xadd("tomato:dispatch", {"order_id": order_id}, maxlen=10000)
            return
        except Exception:
            logger.exception("Failed to enqueue order %s in Redis; database polling will recover", order_id)
    if loop is None:
        return
    loop.call_soon_threadsafe(queue.put_nowait, order_id)
