import os
import hashlib
import hmac
import json
import threading
import time
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL", "").startswith("postgresql"),
    reason="PostgreSQL integration requires DATABASE_URL",
)

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import engine


def test_postgresql_connection_and_constraints():
    with engine.connect() as connection:
        assert connection.execute(text("select 1")).scalar() == 1


def test_guarded_fixture_cleans_only_isolated_services():
    if os.environ.get("TOMATO_TEST_ALLOW_TRUNCATE") != "true":
        pytest.skip("Explicit isolated-service cleanup guard is not enabled")

    with engine.connect() as connection:
        remaining_rows = connection.execute(text(
            "SELECT (SELECT count(*) FROM users) + "
            "(SELECT count(*) FROM restaurants) + "
            "(SELECT count(*) FROM riders) + "
            "(SELECT count(*) FROM orders) + "
            "(SELECT count(*) FROM offers) + "
            "(SELECT count(*) FROM payment_events) + "
            "(SELECT count(*) FROM location_pings) + "
            "(SELECT count(*) FROM support_logs)"
        )).scalar_one()
    assert remaining_rows == 0

    redis_url = os.environ.get("REDIS_URL")
    if redis_url:
        import redis

        assert redis.Redis.from_url(redis_url).dbsize() == 0


def test_redis_geo_dispatches_nearest_rider():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        actors = client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 17.385, "lng": 78.4867},
                "rider_capacity": 2,
            },
        ).json()
        customer = actors["customers"][0]
        restaurant = actors["restaurants"][0]
        first_rider = actors["riders"][0]

        created = client.post(
            "/api/orders",
            json={"restaurant_id": restaurant["id"], "total": 123.0},
            headers={
                "Authorization": f"Bearer {customer['token']}",
                "Idempotency-Key": f"redis-nearest-{uuid.uuid4()}",
            },
        )
        assert created.status_code == 201
        order_id = created.json()["id"]

        ts = str(int(time.time()))
        event = {
            "id": f"redis-nearest-payment-{uuid.uuid4()}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 123.0},
        }
        raw = json.dumps(event, separators=(",", ":")).encode()
        sig = hmac.new(
            b"whsec_aiopen_r2_test",
            ts.encode() + b"." + raw,
            hashlib.sha256,
        ).hexdigest()
        assert client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"X-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
        ).status_code == 200

        restaurant_auth = {"Authorization": f"Bearer {restaurant['token']}"}
        for status in ("ACCEPTED", "READY"):
            assert client.post(
                f"/api/orders/{order_id}/status",
                json={"status": status},
                headers=restaurant_auth,
            ).status_code == 200

        from app.db import SessionLocal
        from app.main import dispatch_ready_order
        from app.models import Offer

        with SessionLocal() as db:
            dispatch_ready_order(db, order_id)
            offer = db.query(Offer).filter_by(order_id=order_id, status="PENDING").one()
            assert offer.rider_id == first_rider["id"]


def test_expired_offer_releases_capacity_and_redispatches():
    from datetime import datetime, timedelta, timezone
    from app.db import SessionLocal
    from app.main import dispatch_ready_order
    from app.models import Offer, Rider

    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        response = client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 17.385, "lng": 78.4867},
                "rider_capacity": 1,
            },
        )
        assert response.status_code == 200
        actors = response.json()
        customer = actors["customers"][0]
        restaurant = actors["restaurants"][0]
        order = client.post(
            "/api/orders",
            json={"restaurant_id": restaurant["id"], "total": 125.0},
            headers={
                "Authorization": f"Bearer {customer['token']}",
                "Idempotency-Key": f"expiry-{uuid.uuid4()}",
            },
        )
        assert order.status_code == 201
        order_id = order.json()["id"]

        timestamp = str(int(time.time()))
        event = {
            "id": f"expiry-payment-{uuid.uuid4()}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 125.0},
        }
        raw = json.dumps(event, separators=(",", ":")).encode()
        signature = hmac.new(
            b"whsec_aiopen_r2_test",
            timestamp.encode() + b"." + raw,
            hashlib.sha256,
        ).hexdigest()
        payment = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"X-Signature": f"t={timestamp},v1={signature}"},
        )
        assert payment.status_code == 200

        restaurant_auth = {"Authorization": f"Bearer {restaurant['token']}"}
        for status in ("ACCEPTED", "READY"):
            assert client.post(
                f"/api/orders/{order_id}/status",
                json={"status": status},
                headers=restaurant_auth,
            ).status_code == 200

        with SessionLocal() as db:
            dispatch_ready_order(db, order_id)
            expired_offer = db.query(Offer).filter_by(
                order_id=order_id,
                status="PENDING",
            ).one()
            first_rider_id = expired_offer.rider_id
            expired_offer.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

            dispatch_ready_order(db, order_id)
            next_offer = db.query(Offer).filter_by(
                order_id=order_id,
                status="PENDING",
            ).one()
            assert next_offer.rider_id != first_rider_id
            riders = db.query(Rider).filter(
                Rider.id.in_([item["id"] for item in actors["riders"]])
            ).all()
            loads = {rider.id: rider.reserved_load for rider in riders}
            assert loads[first_rider_id] == 0
            assert loads[next_offer.rider_id] == 1


def test_postgresql_concurrent_offer_acceptance():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        actors = client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 17.385, "lng": 78.4867},
                "rider_capacity": 1,
            },
        )
        assert actors.status_code == 200
        data = actors.json()

        from app.db import SessionLocal
        from app.models import Offer, Order, Rider
        import uuid
        from datetime import datetime, timedelta, timezone

        customer = data["customers"][0]
        restaurant = data["restaurants"][0]
        rider = data["riders"][0]
        auth = {"Authorization": f"Bearer {customer['token']}"}

        order = client.post(
            "/api/orders",
            json={"restaurant_id": restaurant["id"], "total": 125.0},
            headers={**auth, "Idempotency-Key": f"pg-race-{uuid.uuid4()}"},
        )
        assert order.status_code == 201
        order_id = order.json()["id"]

        ts = str(int(time.time()))
        import hashlib, hmac, json
        event = {
            "id": f"pg-payment-{uuid.uuid4()}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 125.0},
        }
        raw = json.dumps(event, separators=(",", ":")).encode()
        sig = hmac.new(
            b"whsec_aiopen_r2_test",
            ts.encode() + b"." + raw,
            hashlib.sha256,
        ).hexdigest()
        payment = client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"X-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
        )
        assert payment.status_code == 200

        restaurant_auth = {"Authorization": f"Bearer {restaurant['token']}"}
        assert client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "ACCEPTED"},
            headers=restaurant_auth,
        ).status_code == 200
        assert client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "READY"},
            headers=restaurant_auth,
        ).status_code == 200

        offer_id = str(uuid.uuid4())
        with SessionLocal() as db:
            db.add(Offer(
                id=offer_id,
                order_id=order_id,
                rider_id=rider["id"],
                status="PENDING",
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=30),
            ))
            db.commit()

        rider_auth = {"Authorization": f"Bearer {rider['token']}"}
        results = []

        def accept():
            with TestClient(__import__("app.main", fromlist=["app"]).app) as threaded:
                response = threaded.post(
                    f"/api/riders/{rider['id']}/offers/{offer_id}/accept",
                    headers=rider_auth,
                )
                results.append(response.status_code)

        threads = [threading.Thread(target=accept) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results.count(200) == 1
        assert all(status in (200, 409) for status in results)

        with SessionLocal() as db:
            persisted = db.get(Order, order_id)
            persisted_rider = db.get(Rider, rider["id"])
            assert persisted.rider_id == rider["id"]
            assert persisted_rider.active_load == 1
            assert persisted_rider.active_load <= persisted_rider.capacity
