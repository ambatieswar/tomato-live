import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import Offer, Order, Rider, User
from app.security import create_token


def eval_actors(client, riders=1, restaurants=1, customers=1, near=None, capacity=2):
    payload = {
        "riders": riders,
        "restaurants": restaurants,
        "customers": customers,
        "near": near or {"lat": 17.385, "lng": 78.4867},
        "rider_capacity": capacity,
    }
    response = client.post("/api/eval/actors", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def auth(user):
    return {"Authorization": f"Bearer {user['token']}"}


def create_order(client, customer, restaurant, key="order-key", total=199.50):
    response = client.post(
        "/api/orders",
        json={"restaurant_id": restaurant["id"], "total": total},
        headers={**auth(customer), "Idempotency-Key": key},
    )
    return response


def signed_webhook(client, payload, timestamp=None, secret=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    secret = secret or settings.payment_webhook_secret
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256
    ).hexdigest()
    return client.post(
        "/api/payments/webhook",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Signature": f"t={timestamp},v1={signature}",
        },
    )


def test_health_docs_openapi_and_eval_actor_contract(client):
    assert client.get("/health").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/assets/app.js").status_code == 200

    actors = eval_actors(client, riders=2, restaurants=1, customers=2)
    assert len(actors["riders"]) == 2
    assert len(actors["restaurants"]) == 1
    assert len(actors["customers"]) == 2

    for user in actors["riders"] + actors["restaurants"] + actors["customers"]:
        payload = jwt.decode(user["token"], settings.jwt_secret, algorithms=["HS256"])
        assert payload["sub"]


def test_eval_demo_payment_is_gated_idempotent_and_customer_scoped(client, monkeypatch):
    actors = eval_actors(client, customers=2)
    order = create_order(
        client, actors["customers"][0], actors["restaurants"][0], "demo-payment"
    ).json()
    path = f"/api/eval/orders/{order['id']}/pay"

    other_customer = client.post(
        path, headers=auth(actors["customers"][1])
    )
    assert other_customer.status_code == 403

    paid = client.post(path, headers=auth(actors["customers"][0]))
    assert paid.status_code == 200
    assert paid.json()["payment_succeeded"] is True

    replay = client.post(path, headers=auth(actors["customers"][0]))
    assert replay.status_code == 200
    assert replay.json()["duplicate"] is True

    monkeypatch.setattr(settings, "enable_eval_actors", False)
    disabled = client.post(path, headers=auth(actors["customers"][0]))
    assert disabled.status_code == 404


def test_eval_actor_validation_and_disabled_mode(client, monkeypatch):
    bad = client.post(
        "/api/eval/actors",
        json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 91, "lng": 0}},
    )
    assert bad.status_code == 422

    monkeypatch.setattr(settings, "enable_eval_actors", False)
    disabled = client.post(
        "/api/eval/actors",
        json={"riders": 1, "restaurants": 1, "customers": 1, "near": {"lat": 17.385, "lng": 78.4867}},
    )
    assert disabled.status_code == 404
    assert disabled.json()["detail"]["code"] == "not_found"


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer invalid.token"])
def test_missing_malformed_and_invalid_authentication(client, header):
    request_headers = {} if header is None else {"Authorization": header}
    response = client.get("/api/orders/not-a-real-id", headers=request_headers)
    assert response.status_code in (401, 422)


def test_expired_jwt_is_rejected(client):
    expired = jwt.encode(
        {"sub": "missing", "role": "customer", "exp": int(time.time()) - 60},
        settings.jwt_secret,
        algorithm="HS256",
    )
    response = client.get(
        "/api/orders/not-a-real-id",
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "invalid_token"


def test_admin_role_is_authorized_but_not_self_registerable(client):
    registration = client.post(
        "/api/auth/register",
        json={"email": "admin@example.test", "password": "test-password", "role": "admin"},
    )
    assert registration.status_code == 422

    actors = eval_actors(client)
    order = create_order(client, actors["customers"][0], actors["restaurants"][0]).json()
    admin = User(
        id=str(uuid.uuid4()),
        email="seeded-admin@example.test",
        password_hash="seeded-out-of-band",
        role="admin",
    )
    with SessionLocal() as db:
        db.add(admin)
        db.commit()

    admin_headers = {"Authorization": f"Bearer {create_token(admin)}"}
    assert client.get(f"/api/orders/{order['id']}", headers=admin_headers).status_code == 200
    cancelled = client.post(
        f"/api/orders/{order['id']}/status",
        json={"status": "CANCELLED"},
        headers=admin_headers,
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"


def test_riders_go_offline_at_sixty_seconds(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.main import rider_online

    now = datetime.now(timezone.utc)
    monkeypatch.setattr("app.main.now_utc", lambda: now)
    rider = Rider(id=str(uuid.uuid4()), last_seen=now - timedelta(seconds=59.9))
    assert rider_online(rider) is True

    rider.last_seen = now - timedelta(seconds=60)
    assert rider_online(rider) is False


def test_order_idempotency_replays_conflicts_and_concurrency(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]

    first = create_order(client, customer, restaurant, "idem-1")
    assert first.status_code == 201
    replay = create_order(client, customer, restaurant, "idem-1")
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]

    conflict = client.post(
        "/api/orders",
        json={"restaurant_id": restaurant["id"], "total": 250.00},
        headers={**auth(customer), "Idempotency-Key": "idem-1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_key_conflict"

    def concurrent_create(_):
        return create_order(client, customer, restaurant, "idem-concurrent", 88.25)

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(concurrent_create, range(5)))
    assert all(response.status_code == 201 for response in responses)
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == 1

    missing_key = client.post(
        "/api/orders",
        json={"restaurant_id": restaurant["id"], "total": 10},
        headers=auth(customer),
    )
    assert missing_key.status_code == 400

    invalid_restaurant = create_order(
        client, customer, {"id": "00000000-0000-0000-0000-000000000000"}, "idem-invalid"
    )
    assert invalid_restaurant.status_code == 404


@pytest.mark.parametrize(
    "payload,content_type",
    [
        ("{", "application/json"),
        ('{"restaurant_id":123,"total":"bad"}', "application/json"),
    ],
)
def test_malformed_order_requests(client, payload, content_type):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    response = client.post(
        "/api/orders",
        content=payload,
        headers={**auth(customer), "Idempotency-Key": "bad-json", "Content-Type": content_type},
    )
    assert response.status_code == 422


def test_owner_and_role_access(client):
    actors = eval_actors(client, riders=1, restaurants=1, customers=2)
    customer1, customer2 = actors["customers"]
    restaurant = actors["restaurants"][0]

    created = create_order(client, customer1, restaurant)
    assert created.status_code == 201
    order_id = created.json()["id"]

    own = client.get(f"/api/orders/{order_id}", headers=auth(customer1))
    other = client.get(f"/api/orders/{order_id}", headers=auth(customer2))
    assert own.status_code == 200
    assert other.status_code == 403

    unauthenticated = client.get(f"/api/orders/{order_id}")
    assert unauthenticated.status_code == 401


def test_lifecycle_payment_gate_and_role_rules(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider = actors["riders"][0]

    created = create_order(client, customer, restaurant)
    order_id = created.json()["id"]

    unpaid = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth(restaurant),
    )
    assert unpaid.status_code == 409
    assert unpaid.json()["detail"]["code"] == "payment_required"

    event = {"id": "payment-lifecycle", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 199.50}}
    payment = signed_webhook(client, event)
    assert payment.status_code == 200

    accepted = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth(restaurant),
    )
    assert accepted.status_code == 200

    ready = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth(restaurant),
    )
    assert ready.status_code == 200

    with SessionLocal() as db:
        db_rider = db.get(Rider, rider["id"])
        order = db.get(Order, order_id)
        offer_id = str(uuid.uuid4())
        offer = Offer(
            id=offer_id,
            order_id=order_id,
            rider_id=db_rider.id,
            status="PENDING",
            expires_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            + __import__("datetime").timedelta(seconds=30),
        )
        db.add(offer)
        db.commit()

    accepted_offer = client.post(
        f"/api/riders/{rider['id']}/offers/{offer_id}/accept",
        headers=auth(rider),
    )
    assert accepted_offer.status_code == 200

    picked_up = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth(rider),
    )
    assert picked_up.status_code == 200

    delivered = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth(rider),
    )
    assert delivered.status_code == 200

    duplicate = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth(rider),
    )
    assert duplicate.status_code == 409

    cancelled = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "CANCELLED"},
        headers=auth(customer),
    )
    assert cancelled.status_code == 409


def test_pickup_requires_assignment(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]

    created = create_order(client, customer, restaurant)
    order_id = created.json()["id"]
    payment = signed_webhook(
        client,
        {"id": "payment-pickup", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 199.50}},
    )
    assert payment.status_code == 200

    for status in ("ACCEPTED", "READY"):
        response = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": status},
            headers=auth(restaurant),
        )
        assert response.status_code == 200

    pickup = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth(actors["riders"][0]),
    )
    assert pickup.status_code in (403, 409)


def test_payment_webhook_security_and_idempotency(client):
    actors = eval_actors(client)
    order = create_order(client, actors["customers"][0], actors["restaurants"][0], "payment-security").json()

    missing = client.post("/api/payments/webhook", content=b"{}", headers={"X-Signature": ""})
    assert missing.status_code in (400, 401)

    malformed = client.post(
        "/api/payments/webhook",
        content=b"{}",
        headers={"X-Signature": "not-a-signature"},
    )
    assert malformed.status_code in (400, 401)

    stale_payload = {"id": "stale", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 199.50}}
    stale = signed_webhook(client, stale_payload, timestamp=int(time.time()) - 600)
    assert stale.status_code == 401

    wrong = signed_webhook(client, stale_payload, secret="incorrect-secret")
    assert wrong.status_code == 401

    event = {"id": "payment-duplicate", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 199.50}}
    first = signed_webhook(client, event)
    assert first.status_code == 200
    duplicate = signed_webhook(client, event)
    assert duplicate.status_code == 200
    assert duplicate.json().get("duplicate") is True

    wrong_amount = {"id": "wrong-amount", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 1.00}}
    assert signed_webhook(client, wrong_amount).status_code == 400

    nonexistent = {"id": "missing-order", "type": "payment.succeeded", "data": {"order_id": "00000000-0000-0000-0000-000000000000", "amount": 10.0}}
    assert signed_webhook(client, nonexistent).status_code == 404

    unsupported = {"id": "unsupported", "type": "payment.failed", "data": {"order_id": order["id"], "amount": 199.50}}
    assert signed_webhook(client, unsupported).json()["ignored"] is True

    invalid_event_id = {"type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 199.50}}
    assert signed_webhook(client, invalid_event_id).status_code == 400


def test_offer_acceptance_authorization_expiry_and_rider_capacity(client):
    actors = eval_actors(client, riders=2, restaurants=1, customers=1, capacity=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider1, rider2 = actors["riders"]

    created = create_order(client, customer, restaurant)
    order_id = created.json()["id"]
    payment = signed_webhook(
        client,
        {"id": "payment-offer", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 199.50}},
    )
    assert payment.status_code == 200
    ready = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth(restaurant),
    )
    assert ready.status_code == 200
    ready = client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth(restaurant),
    )
    assert ready.status_code == 200

    with SessionLocal() as db:
        offer_id = str(uuid.uuid4())
        db.add(
            Offer(
                id=offer_id,
                order_id=order_id,
                rider_id=rider1["id"],
                status="PENDING",
                expires_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)
                + __import__("datetime").timedelta(seconds=30),
            )
        )
        db.commit()

    wrong = client.post(
        f"/api/riders/{rider2['id']}/offers/{offer_id}/accept",
        headers=auth(rider2),
    )
    assert wrong.status_code == 404

    accepted = client.post(
        f"/api/riders/{rider1['id']}/offers/{offer_id}/accept",
        headers=auth(rider1),
    )
    assert accepted.status_code == 200

    with SessionLocal() as db:
        order = db.get(Order, order_id)
        rider = db.get(Rider, rider1["id"])
        assert order.rider_id == rider1["id"]
        assert rider.active_load <= rider.capacity


def test_concurrent_acceptance_has_one_winner(client):
    actors = eval_actors(client, riders=2, restaurants=1, customers=1, capacity=1)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider1, rider2 = actors["riders"]

    order = create_order(client, customer, restaurant)
    order_id = order.json()["id"]
    assert signed_webhook(
        client,
        {"id": "payment-concurrency", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 199.50}},
    ).status_code == 200
    assert client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth(restaurant),
    ).status_code == 200
    assert client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth(restaurant),
    ).status_code == 200

    offer_id = str(uuid.uuid4())
    with SessionLocal() as db:
        db.add(Offer(
            id=offer_id,
            order_id=order_id,
            rider_id=rider1["id"],
            status="PENDING",
            expires_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            + __import__("datetime").timedelta(seconds=30),
        ))
        db.commit()

    def accept(_):
        return client.post(
            f"/api/riders/{rider1['id']}/offers/{offer_id}/accept",
            headers=auth(rider1),
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        responses = list(pool.map(accept, range(5)))

    successes = [response for response in responses if response.status_code == 200]
    assert len(successes) == 1

    with SessionLocal() as db:
        persisted_order = db.get(Order, order_id)
        persisted_rider = db.get(Rider, rider1["id"])
        assert persisted_order.rider_id == rider1["id"]
        assert persisted_rider.active_load == 1


def test_expired_offer_is_rejected(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider = actors["riders"][0]
    order = create_order(client, customer, restaurant).json()

    offer_id = str(uuid.uuid4())
    with SessionLocal() as db:
        db.add(Offer(
            id=offer_id,
            order_id=order["id"],
            rider_id=rider["id"],
            status="PENDING",
            expires_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            - __import__("datetime").timedelta(seconds=1),
        ))
        db.commit()

    response = client.post(
        f"/api/riders/{rider['id']}/offers/{offer_id}/accept",
        headers=auth(rider),
    )
    assert response.status_code == 409


def test_ready_orders_reserve_rider_capacity(client):
    actors = eval_actors(client, riders=1, restaurants=1, customers=1, capacity=1)
    rider = actors["riders"][0]
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]

    for key in ("capacity-order-1", "capacity-order-2"):
        order = create_order(client, customer, restaurant, key).json()
        assert signed_webhook(
            client,
            {
                "id": f"payment-{key}",
                "type": "payment.succeeded",
                "data": {"order_id": order["id"], "amount": 199.50},
            },
        ).status_code == 200
        for status in ("ACCEPTED", "READY"):
            response = client.post(
                f"/api/orders/{order['id']}/status",
                json={"status": status},
                headers=auth(restaurant),
            )
            assert response.status_code == 200

    from app.main import dispatch_ready_order
    with SessionLocal() as db:
        dispatch_ready_order(db)
        db_rider = db.get(Rider, rider["id"])
        assert db_rider.reserved_load == 1
        assert db_rider.active_load + db_rider.reserved_load <= db_rider.capacity
        pending = db.query(Offer).filter_by(rider_id=rider["id"], status="PENDING").count()
        assert pending == 1


def test_sse_emits_changed_tracking_snapshot(client, monkeypatch):
    import asyncio
    import json
    from app.config import settings
    from starlette.requests import Request
    from app.main import track_order
    from app.models import now_utc

    monkeypatch.setattr(settings, "tracking_poll_seconds", 0.02)
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider = actors["riders"][0]
    order = create_order(client, customer, restaurant).json()

    with SessionLocal() as db:
        db_order = db.get(Order, order["id"])
        db_order.status = "PICKED_UP"
        db_order.rider_id = rider["id"]
        db_rider = db.get(Rider, rider["id"])
        db_rider.active_load = 1
        db.commit()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/api/orders/{order['id']}/track",
        "raw_path": f"/api/orders/{order['id']}/track".encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "root_path": "",
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(scope, receive)

    async def connected():
        return False

    request.is_disconnected = connected

    async def read_three_events():
        with SessionLocal() as db:
            db_user = db.get(User, customer["id"])
            response = await track_order(order["id"], request, db, db_user)
        iterator = response.body_iterator.__aiter__()
        first = await anext(iterator)
        with SessionLocal() as db:
            db_rider = db.get(Rider, rider["id"])
            db_rider.lat = 17.40
            db_rider.last_seen = now_utc()
            db.commit()
        second = await anext(iterator)
        with SessionLocal() as db:
            db_order = db.get(Order, order["id"])
            db_order.status = "CANCELLED"
            db.commit()
        third = await anext(iterator)
        return first, second, third

    first, second, third = map(
        lambda event: json.loads(event.removeprefix("data: ").strip()),
        asyncio.run(read_three_events()),
    )
    assert first["status"] == "PICKED_UP"
    assert first["rider"]["lat"] == pytest.approx(17.385)
    assert second["rider"]["lat"] == pytest.approx(17.40)
    assert second["eta_minutes"] > first["eta_minutes"]
    assert third["status"] == "CANCELLED"


def test_location_validation_offline_tracking_and_support(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    restaurant = actors["restaurants"][0]
    rider = actors["riders"][0]

    valid = client.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": 17.39, "lng": 78.49},
        headers=auth(rider),
    )
    assert valid.status_code == 200

    out_of_range = client.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": 91, "lng": 78.49},
        headers=auth(rider),
    )
    assert out_of_range.status_code == 422

    unauthorized_location = client.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": 17.39, "lng": 78.49},
        headers=auth(customer),
    )
    assert unauthorized_location.status_code == 403

    with SessionLocal() as db:
        rider_row = db.get(Rider, rider["id"])
        from datetime import datetime, timedelta, timezone
        rider_row.last_seen = datetime.now(timezone.utc) - timedelta(seconds=61)
        db.commit()

    stale = client.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": 17.39, "lng": 78.49},
        headers=auth(rider),
    )
    assert stale.status_code == 200
    assert stale.json()["online"] is True

    order = create_order(client, customer, restaurant)
    assert order.status_code == 201
    order_id = order.json()["id"]

    support = client.post(
        "/api/support/ask",
        json={"question": "Why is my order delayed?", "order_id": order_id},
        headers=auth(customer),
    )
    assert support.status_code == 200
    assert support.json()["grounded"] is True
    assert support.json()["delay_reason"] == "payment_pending"
    assert support.json()["tools_used"] == ["get_order"]
    where = client.post(
        "/api/support/ask",
        json={"question": "Where is my order?", "order_id": order_id},
        headers=auth(customer),
    )
    assert where.status_code == 200
    assert where.json()["order"]["id"] == order_id
    assert where.json()["grounded"] is True


def test_tracking_sse_format_and_authorization(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    customer2 = eval_actors(client, customers=1)["customers"][0]
    restaurant = actors["restaurants"][0]
    order = create_order(client, customer, restaurant).json()
    order_id = order["id"]

    with SessionLocal() as db:
        db_order = db.get(Order, order_id)
        db_order.status = "DELIVERED"
        db.commit()

    own = client.get(f"/api/orders/{order_id}/track", headers=auth(customer))
    assert own.status_code == 200
    assert own.headers["content-type"].startswith("text/event-stream")
    assert own.text.startswith("data:")
    assert '"status":"DELIVERED"' in own.text

    other = client.get(f"/api/orders/{order_id}/track", headers=auth(customer2))
    assert other.status_code == 403


def test_invalid_uuid_formats_are_rejected(client):
    actors = eval_actors(client)
    customer = actors["customers"][0]
    response = client.get("/api/orders/not-a-uuid", headers=auth(customer))
    assert response.status_code in (400, 404, 422)
