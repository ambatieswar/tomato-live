import asyncio
import logging
import time

import redis

from .config import settings
from .db import SessionLocal
from .models import Offer, Order
from .main import dispatch_ready_order


STREAM = "tomato:dispatch"
GROUP = "tomato-dispatch-workers"
logger = logging.getLogger(__name__)


def ensure_group(client):
    try:
        client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except redis.ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def run():
    if not settings.redis_url:
        raise RuntimeError("REDIS_URL is required for distributed dispatch worker")
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
    ensure_group(client)
    consumer = f"worker-{time.time_ns()}"

    while True:
        try:
            _, reclaimed, _ = client.xautoclaim(
                STREAM, GROUP, consumer, min_idle_time=5000, start_id="0-0", count=100
            )
            entries = [(STREAM, reclaimed)] if reclaimed else client.xreadgroup(
                GROUP, consumer, {STREAM: ">"}, count=100, block=1000
            )
            if not entries:
                with SessionLocal() as db:
                    dispatch_ready_order(db)
                await asyncio.sleep(0.5)
                continue
            for _, messages in entries:
                for message_id, fields in messages:
                    order_id = fields.get("order_id")
                    if order_id:
                        with SessionLocal() as db:
                            dispatch_ready_order(db, order_id)
                    client.xack(STREAM, GROUP, message_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Redis dispatch consumer failed; pending messages will be reclaimed")
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(run())
