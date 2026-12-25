import asyncio
import time

import redis

from .config import settings
from .db import SessionLocal
from .models import Offer, Order
from .main import dispatch_ready_order


STREAM = "tomato:dispatch"
GROUP = "tomato-dispatch-workers"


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
            entries = client.xreadgroup(
                GROUP,
                consumer,
                {STREAM: ">"},
                count=100,
                block=1000,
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
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(run())
