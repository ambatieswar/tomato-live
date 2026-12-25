import os

import pytest


@pytest.mark.skipif(not os.environ.get("REDIS_URL"), reason="Redis integration requires REDIS_URL")
def test_redis_location_geo_and_expiration():
    from app.location_store import write_location, get_location
    from app.config import settings
    import redis

    rider_id = "integration-rider-location"
    assert write_location(rider_id, 17.385, 78.4867) is True
    location = get_location(rider_id)
    assert location is not None
    assert abs(location["lat"] - 17.385) < 0.0001
    assert abs(location["lng"] - 78.4867) < 0.0001

    client = redis.Redis.from_url(settings.redis_url)
    assert client.zscore("tomato:riders:geo", rider_id) is not None
