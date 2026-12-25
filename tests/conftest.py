import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_tomato.db")
os.environ.setdefault("JWT_SECRET", "test-secret-long-enough-for-regression")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
os.environ.setdefault("ENABLE_EVAL_ACTORS", "true")

from fastapi.testclient import TestClient
import pytest

from app.db import Base, engine
from app.main import app


@pytest.fixture(autouse=True)
def clean_database():
    if os.environ["DATABASE_URL"].startswith("postgresql"):
        yield
        return
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    return TestClient(app)
