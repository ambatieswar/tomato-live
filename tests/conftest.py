import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_tomato.db")
os.environ.setdefault("JWT_SECRET", "test-secret-long-enough-for-regression")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
os.environ.setdefault("ENABLE_EVAL_ACTORS", "true")

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from app.db import Base, engine
from app.main import app


@pytest.fixture(autouse=True)
def clean_database():
    if os.environ["DATABASE_URL"].startswith("postgresql"):
        if os.environ.get("TOMATO_TEST_ALLOW_TRUNCATE") == "true":
            with engine.begin() as connection:
                connection.execute(text(
                    "TRUNCATE TABLE support_logs, location_pings, payment_events, "
                    "offers, orders, riders, restaurants, users RESTART IDENTITY CASCADE"
                ))
            redis_url = os.environ.get("REDIS_URL")
            if redis_url:
                import redis

                redis.Redis.from_url(redis_url).flushdb()
        yield
        return
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(app)
