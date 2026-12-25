"""Authorized local simulator: creates moving riders and ready orders.

Example:
  python scripts/simulator.py --base-url http://127.0.0.1:8000 --riders 100 --orders 300
"""

import argparse
import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx


def signature(secret, payload):
    raw = json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    digest = hmac.new(
        secret.encode(),
        timestamp.encode() + b"." + raw,
        hashlib.sha256,
    ).hexdigest()
    return raw, {"X-Signature": f"t={timestamp},v1={digest}", "Content-Type": "application/json"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--orders", type=int, default=300)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--secret", default="whsec_aiopen_r2_test")
    args = parser.parse_args()

    if args.base_url.rstrip("/") not in ("http://127.0.0.1:8000", "http://localhost:8000"):
        raise SystemExit("Refusing non-local URL")

    started = time.time()
    with httpx.Client(base_url=args.base_url, timeout=20) as client:
        health = client.get("/health")
        health.raise_for_status()
        response = client.post(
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
            raise SystemExit("Set ENABLE_EVAL_ACTORS=true locally")
        actors = response.json()
        rider = actors["riders"][0]
        customer = actors["customers"][0]
        restaurant = actors["restaurants"][0]

        rider_headers = [{"Authorization": f"Bearer {item['token']}"} for item in actors["riders"]]
        customer_header = {"Authorization": f"Bearer {customer['token']}"}

        def move_riders():
            deadline = time.time() + args.duration
            index = 0
            while time.time() < deadline:
                item = actors["riders"][index % len(actors["riders"])]
                headers = rider_headers[index % len(rider_headers)]
                lat = 17.385 + ((index % 20) - 10) * 0.001
                lng = 78.4867 + ((index // 20) % 20 - 10) * 0.001
                try:
                    with httpx.Client(base_url=args.base_url, timeout=5) as worker:
                        worker.post(
                            f"/api/riders/{item['id']}/location",
                            json={"lat": lat, "lng": lng},
                            headers=headers,
                        )
                except httpx.RequestError:
                    pass
                index += 1
                time.sleep(0.01)

        mover = __import__("concurrent.futures").futures.ThreadPoolExecutor(max_workers=1)
        movement = mover.submit(move_riders)

        order_ids = []
        for index in range(args.orders):
            result = client.post(
                "/api/orders",
                json={"restaurant_id": restaurant["id"], "total": 199.50},
                headers={**customer_header, "Idempotency-Key": f"sim-{uuid.uuid4()}"},
            )
            if result.status_code != 201:
                movement.cancel()
                mover.shutdown(wait=True)
                raise SystemExit(f"Order creation failed: {result.text}")
            order_id = result.json()["id"]
            order_ids.append(order_id)

            event = {
                "id": f"sim-payment-{uuid.uuid4()}",
                "type": "payment.succeeded",
                "data": {"order_id": order_id, "amount": 199.50},
            }
            raw, webhook_headers = signature(args.secret, event)
            paid = client.post("/api/payments/webhook", content=raw, headers=webhook_headers)
            if paid.status_code != 200:
                raise SystemExit(f"Payment failed: {paid.text}")

            for status in ("ACCEPTED", "READY"):
                changed = client.post(
                    f"/api/orders/{order_id}/status",
                    json={"status": status},
                    headers={"Authorization": f"Bearer {restaurant['token']}"},
                )
                if changed.status_code != 200:
                    raise SystemExit(f"Status {status} failed: {changed.text}")

        deadline = time.time() + args.duration
        assigned = 0
        double_assignments = 0
        seen_order_ids = set()
        while time.time() < deadline:
            accepted_count = 0
            for item in actors["riders"]:
                headers = next(
                    headers for rider_id, headers in zip(
                        [candidate["id"] for candidate in actors["riders"]],
                        rider_headers,
                    )
                    if rider_id == item["id"]
                )
                offers = client.get(
                    f"/api/riders/{item['id']}/offers",
                    headers=headers,
                )
                if offers.status_code != 200:
                    continue
                for offer in offers.json().get("offers", []):
                    if offer["order_id"] in seen_order_ids:
                        continue
                    accepted = client.post(
                        f"/api/riders/{item['id']}/offers/{offer['offer_id']}/accept",
                        headers=headers,
                    )
                    if accepted.status_code == 200:
                        accepted_count += 1
                        if offer["order_id"] in seen_order_ids:
                            double_assignments += 1
                        seen_order_ids.add(offer["order_id"])
            assigned = len(seen_order_ids)
            if assigned == args.orders:
                break
            time.sleep(0.25)

        mover.shutdown(wait=True)
        print(json.dumps({
            "riders": args.riders,
            "orders": args.orders,
            "assigned": assigned,
            "double_assignments": double_assignments,
            "elapsed_seconds": round(time.time() - started, 3),
        }))


if __name__ == "__main__":
    main()
