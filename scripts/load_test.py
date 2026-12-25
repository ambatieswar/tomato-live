"""Local-only API load runner. It must only be pointed at a local or authorized staging URL."""

import argparse
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import httpx


def percentile(values, fraction):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return ordered[index]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--clients", type=int, nargs="+", default=[10, 50, 100])
    parser.add_argument("--requests-per-client", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    base_url = urlparse(args.base_url)
    if base_url.scheme != "http" or base_url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing non-local URL. Use 127.0.0.1 or localhost for load testing.")

    with httpx.Client(base_url=args.base_url, timeout=args.timeout) as client:
        health = client.get("/health")
        health.raise_for_status()
        actors = client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 17.385, "lng": 78.4867},
                "rider_capacity": 2,
            },
        )
        if actors.status_code != 200:
            raise SystemExit("Eval actors are required; set ENABLE_EVAL_ACTORS=true locally")
        actor = actors.json()
        customer = actor["customers"][0]
        restaurant = actor["restaurants"][0]

    print("Workload assumptions:")
    print("- 50,000 orders/day = 0.579 requests/second average")
    print("- 10x peak assumption = 5.79 orders/second")
    print("- Script measures repeated order creation and does not claim dispatch capacity")

    for clients in args.clients:
        def run_request(_):
            headers = {
                "Authorization": "Bearer " + customer["token"],
                "Idempotency-Key": str(uuid.uuid4()),
            }
            started = time.perf_counter()
            with httpx.Client(base_url=args.base_url, timeout=args.timeout) as client:
                try:
                    response = client.post(
                        "/api/orders",
                        json={"restaurant_id": restaurant["id"], "total": 199.50},
                        headers=headers,
                    )
                    status = response.status_code
                except httpx.TimeoutException:
                    status = 408
            elapsed_ms = (time.perf_counter() - started) * 1000
            return status, elapsed_ms

        jobs = clients * args.requests_per_client
        started = time.perf_counter()
        latencies = []
        statuses = {}
        with ThreadPoolExecutor(max_workers=clients) as pool:
            futures = [pool.submit(run_request, index) for index in range(jobs)]
            for future in as_completed(futures):
                status, elapsed = future.result()
                latencies.append(elapsed)
                statuses[status] = statuses.get(status, 0) + 1
        duration = time.perf_counter() - started
        errors = sum(count for status, count in statuses.items() if status >= 400)

        print(
            f"clients={clients} requests={jobs} "
            f"throughput={jobs/duration:.2f}/s errors={errors/jobs:.2%} "
            f"p50={percentile(latencies,0.50):.1f}ms "
            f"p95={percentile(latencies,0.95):.1f}ms "
            f"p99={percentile(latencies,0.99):.1f}ms"
        )


if __name__ == "__main__":
    main()
