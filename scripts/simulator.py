"""Authorized local dispatch simulation with parallel rider polling and movement."""

import argparse
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import httpx


def signature(secret, payload):
    raw = json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return raw, {"X-Signature": f"t={timestamp},v1={digest}", "Content-Type": "application/json"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL"))
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=300)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--secret", default=os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test"))
    args = parser.parse_args()

    base_url = urlparse(args.base_url)
    if base_url.scheme != "http" or base_url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing non-local URL; use only local or explicitly authorized staging")
    if args.riders < 1 or args.orders < 1 or args.duration < 1:
        raise SystemExit("riders, orders, and duration must be positive")

    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from sqlalchemy import select, func
    from app.db import SessionLocal
    from app.models import Order, Rider, Offer

    stop = threading.Event()
    counts_lock = threading.Lock()
    assigned_ids = set()
    ping_errors = 0
    offer_poll_count = 0
    offers_seen = 0
    offer_poll_errors = 0
    offer_accept_errors = 0
    delivery_status_errors = 0
    peak_capacity_use = 0
    order_ids = []
    in_window_order_ids = []

    with httpx.Client(base_url=args.base_url, timeout=max(60, args.duration)) as control:
        control.get("/health").raise_for_status()
        response = control.post(
            "/api/eval/actors",
            json={
                "riders": args.riders,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 17.385, "lng": 78.4867},
                "rider_capacity": 2,
            },
        )
        if response.status_code != 200:
            raise SystemExit("Set ENABLE_EVAL_ACTORS=true in the local API environment")
        actors = response.json()

    restaurant = actors["restaurants"][0]
    customer = actors["customers"][0]
    riders = actors["riders"]
    rider_ids = [item["id"] for item in riders]
    rider_headers = {
        item["id"]: {"Authorization": f"Bearer {item['token']}"} for item in riders
    }
    restaurant_headers = {"Authorization": f"Bearer {restaurant['token']}"}
    customer_headers = {"Authorization": f"Bearer {customer['token']}"}
    started = time.monotonic()
    rider_worker_count = min(args.riders, 10)
    rider_groups = [
        [(item, index) for index, item in enumerate(riders) if index % rider_worker_count == group]
        for group in range(rider_worker_count)
    ]

    def move_riders(items):
        nonlocal ping_errors
        with httpx.Client(base_url=args.base_url, timeout=8) as client:
            tick = 0
            while not stop.is_set():
                for item, index in items:
                    if tick == 0 and stop.wait(index * 0.05):
                        return
                    lat = 17.385 + ((index % 20) - 10) * 0.001 + (tick % 4) * 0.0001
                    lng = 78.4867 + ((index // 20) - 2) * 0.001 + (tick % 4) * 0.0001
                    try:
                        result = client.post(
                            f"/api/riders/{item['id']}/location",
                            json={"lat": lat, "lng": lng},
                            headers=rider_headers[item["id"]],
                        )
                        if result.status_code != 200:
                            with counts_lock:
                                ping_errors += 1
                    except httpx.RequestError:
                        with counts_lock:
                            ping_errors += 1
                tick += 1
                stop.wait(10)

    def provision_order(index):
        order_key = f"sim-{uuid.uuid4()}"
        with httpx.Client(base_url=args.base_url, timeout=8) as client:
            result = client.post(
                "/api/orders",
                json={"restaurant_id": restaurant["id"], "total": 199.50},
                headers={**customer_headers, "Idempotency-Key": order_key},
            )
            if result.status_code != 201:
                return None, f"create: {result.status_code}"
            order = result.json()
            event = {
                "id": f"sim-payment-{uuid.uuid4()}",
                "type": "payment.succeeded",
                "data": {"order_id": order["id"], "amount": 199.50},
            }
            raw, webhook_headers = signature(args.secret, event)
            paid = client.post("/api/payments/webhook", content=raw, headers=webhook_headers)
            if paid.status_code != 200:
                return None, f"payment: {paid.status_code}"
            accepted = client.post(
                f"/api/orders/{order['id']}/status",
                json={"status": "ACCEPTED"},
                headers=restaurant_headers,
            )
            if accepted.status_code != 200:
                return None, f"accept: {accepted.status_code}"
            ready = client.post(
                f"/api/orders/{order['id']}/status",
                json={"status": "READY"},
                headers=restaurant_headers,
            )
            if ready.status_code != 200:
                return None, f"ready: {ready.status_code}"
            return order["id"], None

    def poll_riders(items):
        nonlocal offer_poll_count, offers_seen, offer_poll_errors
        nonlocal offer_accept_errors, delivery_status_errors
        with httpx.Client(base_url=args.base_url, timeout=5) as client:
            first_cycle = True
            while not stop.is_set() and time.monotonic() - started < args.duration:
                for item, index in items:
                    if first_cycle and stop.wait(index * 0.05):
                        return
                    if stop.is_set() or time.monotonic() - started >= args.duration:
                        break
                    headers = rider_headers[item["id"]]
                    try:
                        response = client.get(
                            f"/api/riders/{item['id']}/offers",
                            headers=headers,
                        )
                    except httpx.RequestError:
                        with counts_lock:
                            offer_poll_errors += 1
                        continue
                    if response.status_code != 200:
                        with counts_lock:
                            offer_poll_errors += 1
                        continue
                    offers = response.json().get("offers", [])
                    with counts_lock:
                        offer_poll_count += 1
                        offers_seen += len(offers)
                    for offer in offers:
                        with counts_lock:
                            if offer["order_id"] in assigned_ids:
                                continue
                        try:
                            accepted = client.post(
                                f"/api/riders/{item['id']}/offers/{offer['offer_id']}/accept",
                                headers=headers,
                            )
                        except httpx.RequestError:
                            with counts_lock:
                                offer_accept_errors += 1
                            continue
                        if accepted.status_code != 200:
                            with counts_lock:
                                offer_accept_errors += 1
                            continue
                        with counts_lock:
                            assigned_ids.add(offer["order_id"])
                        for status in ("PICKED_UP", "DELIVERED"):
                            try:
                                result = client.post(
                                    f"/api/orders/{offer['order_id']}/status",
                                    json={"status": status},
                                    headers=headers,
                                )
                            except httpx.RequestError:
                                with counts_lock:
                                    delivery_status_errors += 1
                                continue
                            if result.status_code != 200:
                                with counts_lock:
                                    delivery_status_errors += 1
                first_cycle = False
                stop.wait(2)

    rider_pool = ThreadPoolExecutor(max_workers=rider_worker_count)
    rider_futures = [rider_pool.submit(move_riders, group) for group in rider_groups]

    monitor_stop = threading.Event()

    def monitor_capacity():
        nonlocal peak_capacity_use
        while not monitor_stop.wait(0.25):
            with SessionLocal() as db:
                values = db.scalars(
                    select(Rider.active_load + Rider.reserved_load).where(Rider.id.in_(rider_ids))
                ).all()
                observed = max(values, default=0)
                with counts_lock:
                    peak_capacity_use = max(peak_capacity_use, observed)

    monitor = threading.Thread(target=monitor_capacity, daemon=True)
    monitor.start()
    poll_pool = ThreadPoolExecutor(max_workers=rider_worker_count)
    poll_futures = [poll_pool.submit(poll_riders, group) for group in rider_groups]

    provision_pool = ThreadPoolExecutor(max_workers=min(args.orders, max(8, args.riders // 10)))
    provision_futures = {
        provision_pool.submit(provision_order, i) for i in range(args.orders)
    }
    pending = set(provision_futures)
    errors = []

    def collect_finished(futures):
        for future in list(futures):
            if not future.done():
                continue
            futures.remove(future)
            if future.cancelled():
                errors.append("provision request canceled at duration limit")
                continue
            try:
                order_id, error = future.result()
            except httpx.RequestError as exc:
                errors.append(f"request error: {type(exc).__name__}")
                continue
            if order_id:
                order_ids.append(order_id)
                if time.monotonic() - started <= args.duration:
                    in_window_order_ids.append(order_id)
            elif error:
                errors.append(error)

    while time.monotonic() - started < args.duration:
        collect_finished(pending)
        with counts_lock:
            assigned_count = len(assigned_ids)
        if not pending and assigned_count >= len(order_ids):
            break
        time.sleep(0.1)

    with SessionLocal() as db:
        assigned_at_deadline = db.scalar(
            select(func.count()).select_from(Order).where(
                Order.id.in_(in_window_order_ids),
                Order.rider_id.is_not(None)
            )
        ) or 0

    for future in pending:
        future.cancel()
    provision_pool.shutdown(wait=True, cancel_futures=True)
    collect_finished(pending)
    stop.set()
    poll_pool.shutdown(wait=True)
    rider_pool.shutdown(wait=True)
    monitor_stop.set()
    monitor.join(timeout=5)

    with SessionLocal() as db:
        persisted_assigned = db.scalar(
            select(func.count()).select_from(Order).where(Order.id.in_(order_ids), Order.rider_id.is_not(None))
        ) or 0
        duplicate_accepted_orders = db.scalar(
            select(func.count()).select_from(
                select(Offer.order_id)
                .where(Offer.order_id.in_(order_ids), Offer.status == "ACCEPTED")
                .group_by(Offer.order_id)
                .having(func.count() > 1)
                .subquery()
            )
        ) or 0
        violations = db.scalar(
            select(func.count()).select_from(Rider).where(
                Rider.id.in_(rider_ids),
                Rider.active_load + Rider.reserved_load > Rider.capacity
            )
        ) or 0

    elapsed = time.monotonic() - started
    print(json.dumps({
        "riders": args.riders,
        "orders_requested": args.orders,
        "orders_created": len(order_ids),
        "orders_created_within_duration": len(in_window_order_ids),
        "persisted_assigned": int(persisted_assigned),
        "persisted_assigned_at_deadline": int(assigned_at_deadline),
        "duplicate_accepted_orders": int(duplicate_accepted_orders),
        "capacity_violations": int(violations),
        "peak_active_plus_reserved": int(peak_capacity_use),
        "location_ping_errors": ping_errors,
        "offer_poll_count": offer_poll_count,
        "offers_seen": offers_seen,
        "offer_poll_errors": offer_poll_errors,
        "offer_accept_errors": offer_accept_errors,
        "delivery_status_errors": delivery_status_errors,
        "provision_errors": errors[:10],
        "elapsed_seconds": round(elapsed, 2),
        "within_duration": elapsed <= args.duration,
    }))


if __name__ == "__main__":
    main()
