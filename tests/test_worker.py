import asyncio

import pytest

from app import worker


def test_worker_uses_quota_friendly_redis_polling(monkeypatch):
    calls = {}

    class FakeClient:
        def xgroup_create(self, *args, **kwargs):
            pass

        def xautoclaim(self, *args, **kwargs):
            calls["reclaim"] = (args, kwargs)
            return "0-0", [], []

        def xreadgroup(self, *args, **kwargs):
            calls["read"] = (args, kwargs)
            raise asyncio.CancelledError

    class FakeRedis:
        @staticmethod
        def from_url(*args, **kwargs):
            return FakeClient()

    monkeypatch.setattr(worker.settings, "redis_url", "redis://localhost/1")
    monkeypatch.setattr(worker.redis, "Redis", FakeRedis)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.run())

    assert calls["reclaim"][1]["min_idle_time"] == 5000
    assert calls["read"][1]["block"] == worker.READ_BLOCK_MS == 10_000
    assert worker.RECLAIM_INTERVAL_SECONDS == 30
    assert worker.RECONCILE_INTERVAL_SECONDS == 30
