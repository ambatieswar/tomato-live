import os
from pathlib import Path
from urllib.parse import urlparse

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_tomato.db")
os.environ.setdefault("JWT_SECRET", "test-secret-long-enough-for-regression")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
os.environ.setdefault("ENABLE_EVAL_ACTORS", "true")

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.db import Base, engine
from app.main import app


def reset_postgresql_test_state():
    if os.environ.get("TOMATO_TEST_ALLOW_TRUNCATE") != "true":
        return
    if engine.url.database != "tomato_test":
        raise RuntimeError("PostgreSQL cleanup is only allowed for the tomato_test database")

    redis_url = os.environ.get("REDIS_URL")
    redis_client = None
    if redis_url:
        parsed = urlparse(redis_url)
        if parsed.scheme != "redis" or parsed.hostname not in ("127.0.0.1", "localhost", "::1") or parsed.path != "/1":
            raise RuntimeError("Redis cleanup is only allowed for local Redis DB 1")
        import redis

        redis_client = redis.Redis.from_url(redis_url)

    with engine.begin() as connection:
        connection.execute(text(
            "TRUNCATE TABLE support_logs, location_pings, payment_events, "
            "offers, orders, riders, restaurants, users RESTART IDENTITY CASCADE"
        ))
    if redis_client:
        redis_client.flushdb()


@pytest.fixture(autouse=True)
def clean_database():
    if os.environ["DATABASE_URL"].startswith("postgresql"):
        reset_postgresql_test_state()
        yield
        return
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(app)
