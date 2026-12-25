# Load test

Run only against local or explicitly authorized staging services.

```powershell
# Terminal 1
$env:DATABASE_URL="sqlite:///./load_tomato.db"
$env:JWT_SECRET="local-load-test-secret-long-enough"
$env:PAYMENT_WEBHOOK_SECRET="whsec_aiopen_r2_test"
$env:ENABLE_EVAL_ACTORS="true"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# Terminal 2
python scripts/load_test.py --base-url http://127.0.0.1:8000 --clients 10 50 100 --requests-per-client 20
```

The runner refuses non-local hostnames except `localhost`. The script reports throughput, error rate, and p50/p95/p99 latency for repeated order creation. It does not infer dispatch assignment capacity or production readiness.
