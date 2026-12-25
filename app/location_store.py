from __future__ import annotations

import time

from .config import settings

_redis = None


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
        return None
