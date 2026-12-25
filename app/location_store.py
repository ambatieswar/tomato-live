from __future__ import annotations

import time
import logging

from .config import settings

_redis = None
logger = logging.getLogger(__name__)


def redis_client():
    global _redis
    if not settings.redis_url:
        return None
    if _redis is None:
        try:
            import redis

            _redis = redis.Redis.from_url(settings.redis_url, decode_responses=True)
            _redis.ping()
        except Exception:
            logger.exception("Unable to connect to configured Redis location store")
            _redis = None
    return _redis


def write_location(rider_id: str, lat: float, lng: float):
    client = redis_client()
    if client is None:
        return False
    try:
        pipe = client.pipeline(transaction=False)
        pipe.geoadd("tomato:riders:geo", (lng, lat, rider_id))
        pipe.hset(
            "tomato:riders:last_seen",
            key=rider_id,
            value=str(time.time()),
        )
        pipe.hset(
            f"tomato:rider:{rider_id}",
            mapping={"lat": str(lat), "lng": str(lng), "seen": str(time.time())},
        )
        pipe.expire(f"tomato:rider:{rider_id}", settings.rider_silence_seconds + 10)
        pipe.execute()
        return True
    except Exception:
        logger.exception("Unable to write rider location to Redis")
        return False


def get_location(rider_id: str):
    client = redis_client()
    if client is None:
        return None
    try:
        values = client.hgetall(f"tomato:rider:{rider_id}")
        if not values:
            return None
        return {
            "lat": float(values["lat"]),
            "lng": float(values["lng"]),
            "seen": float(values["seen"]),
        }
    except Exception:
        logger.exception("Unable to read rider location from Redis")
        return None


def nearby_rider_ids(longitude: float, latitude: float, radius_km: float):
    client = redis_client()
    if client is None:
        return None
    try:
        members = client.geosearch(
            "tomato:riders:geo",
            longitude=longitude,
            latitude=latitude,
            radius=radius_km,
            unit="km",
            sort="ASC",
        )
        now = time.time()
        pipe = client.pipeline()
        for member in members:
            pipe.hget("tomato:riders:last_seen", member)
        timestamps = pipe.execute()
        fresh = []
        stale = []
        for rider_id, seen in zip(members, timestamps):
            if seen is not None and now - float(seen) <= settings.rider_silence_seconds:
                fresh.append(rider_id)
            else:
                stale.append(rider_id)
        if stale:
            client.zrem("tomato:riders:geo", *stale)
        return fresh
    except Exception:
        logger.exception("Unable to query rider candidates from Redis GEO")
        return None
