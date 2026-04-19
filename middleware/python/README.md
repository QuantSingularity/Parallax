# vantage-py

> Auto-instrumentation middleware for Python services (FastAPI, Flask, Starlette).
> Single import, three lines of config - distributed traces, structured logs, and Prometheus metrics.

## Install

```bash
# From source (recommended during development)
pip install -e "middleware/python/[all]"

# Core only (no OTel, no Fluentd)
pip install vantage-py

# With specific extras
pip install "vantage-py[tracing]"    # OTel traces
pip install "vantage-py[fastapi]"    # FastAPI auto-instrumentation
pip install "vantage-py[flask]"      # Flask auto-instrumentation
pip install "vantage-py[logging]"    # Fluentd log forwarding
pip install "vantage-py[all]"        # Everything
```

## Three-Line Integration

### FastAPI / Starlette

```python
from vantage_py import Vantage

vantage = Vantage(
    service_name  = "payment-service",
    environment   = "production",
    otel_endpoint = "http://otel-collector:4317",
)
vantage.instrument(app)   # your FastAPI instance
```

### Flask

```python
from vantage_py import Vantage

vantage = Vantage.from_env()
vantage.instrument(app)   # your Flask instance
```

### From Environment Variables

```bash
export VANTAGE_SERVICE_NAME=payment-service
export VANTAGE_ENVIRONMENT=production
export VANTAGE_OTEL_ENDPOINT=http://otel-collector:4317
export VANTAGE_FLUENTD_HOST=fluentd
export VANTAGE_FLUENTD_PORT=24224
```

```python
from vantage_py import Vantage

vantage = Vantage.from_env()
vantage.instrument(app)
```

## Environment Variables

| Variable                     | Default                 | Description                        |
| ---------------------------- | ----------------------- | ---------------------------------- |
| `VANTAGE_SERVICE_NAME`       | _(required)_            | Service identifier                 |
| `VANTAGE_ENVIRONMENT`        | `development`           | Deployment environment             |
| `VANTAGE_VERSION`            | `0.1.0`                 | Service version                    |
| `VANTAGE_OTEL_ENDPOINT`      | `http://localhost:4317` | OTel gRPC collector endpoint       |
| `VANTAGE_OTEL_HTTP_ENDPOINT` | `http://localhost:4318` | OTel HTTP collector endpoint       |
| `VANTAGE_USE_GRPC`           | `true`                  | Use gRPC exporter (`false` = HTTP) |
| `VANTAGE_FLUENTD_HOST`       | `localhost`             | Fluentd host for log forwarding    |
| `VANTAGE_FLUENTD_PORT`       | `24224`                 | Fluentd TCP port                   |
| `VANTAGE_TRACE_SAMPLE_RATE`  | `1.0`                   | Sampling rate 0.0–1.0              |
| `VANTAGE_LOG_LEVEL`          | `INFO`                  | Python logging level               |
| `VANTAGE_LOG_FORMAT`         | `json`                  | `json` or `text`                   |

## API Reference

### `Vantage(service_name, environment, otel_endpoint, ...)`

Main class. Call `.instrument(app)` to auto-wire everything.

```python
vantage = Vantage(
    service_name   = "fraud-service",
    environment    = "staging",
    otel_endpoint  = "http://otel:4317",
    sample_rate    = 0.25,           # sample 25% of traces
    fluentd_host   = "fluentd",
    log_format     = "json",
)
```

### `vantage.instrument(app, db_engine=None)`

Instruments a FastAPI/Flask/Starlette app. Adds:

- OTel trace propagation on every request
- `http_requests_total`, `http_request_duration_seconds`, `http_requests_in_flight` Prometheus metrics
- Structured JSON request log per response (with trace_id + span_id)
- `/metrics` endpoint (Prometheus scrape target)
- SQLAlchemy query tracing if `db_engine` is provided
- Outgoing `httpx` request tracing

### `vantage.get_logger(name)` → `logging.Logger`

Returns a structured JSON logger with OTel trace injection.

```python
logger = vantage.get_logger(__name__)
logger.info("Order placed", extra={"order_id": "o_123", "amount": 250.0})
# → {"@timestamp":"...","level":"INFO","message":"Order placed",
#    "order_id":"o_123","amount":250.0,"trace_id":"4bf92f...","span_id":"a3ce92..."}
```

### `vantage.get_tracer()` → OTel Tracer

```python
tracer = vantage.get_tracer()

with tracer.start_as_current_span("fraud-check") as span:
    span.set_attribute("transaction.id", txn_id)
    span.set_attribute("transaction.amount", amount)
    result = run_fraud_check(txn_id)
```

### `vantage.track_business_event(event_type, status, value, metric_name)`

Emit a custom business metric to Prometheus.

```python
vantage.track_business_event(
    event_type  = "payment_processed",
    status      = "success",
    value       = 250.0,
    metric_name = "payment_amount",
)
```

Appears in Grafana under **Custom Business Metrics** panel.

### `get_logger(name)` - module-level shortcut

```python
from vantage_py import get_logger
logger = get_logger(__name__)
```

### `track_business_event(...)` - module-level shortcut

```python
from vantage_py import track_business_event
track_business_event("kyc_approved", service="kyc-svc", status="success")
```

### DB Tracing Helpers

```python
from vantage_py import trace_db, atrace_db, trace_query

# Sync context manager
with trace_db("SELECT", table="users") as span:
    span.set_attribute("filter", "active=true")
    rows = db.execute("SELECT * FROM users WHERE active=true")

# Async context manager
async with atrace_db("INSERT", table="orders") as span:
    await db.execute("INSERT INTO orders ...")

# Decorator
@trace_query("SELECT", table="products")
async def fetch_products(db, category: str):
    return await db.fetch("SELECT * FROM products WHERE category=$1", category)
```

## What Gets Auto-Instrumented

| Signal     | What                                                         | How to view                        |
| ---------- | ------------------------------------------------------------ | ---------------------------------- |
| Traces     | Every HTTP request, DB query, outgoing httpx call            | Jaeger UI → http://localhost:16686 |
| Metrics    | Request rate, latency (p50/p95/p99), error rate, in-flight   | Grafana → API Latency dashboard    |
| Logs       | Structured JSON with trace_id, span_id, service, environment | Kibana → vantage-logs-\*           |
| `/metrics` | Prometheus scrape endpoint auto-added to your app            | Prometheus → Targets               |

## Running the Demo

```bash
docker compose up -d
# Visit http://localhost:8080
curl http://localhost:8080/orders/order-001
curl http://localhost:8080/payments?amount=250
curl http://localhost:8080/metrics   # Prometheus metrics
```

## Running Tests

```bash
cd middleware/python
pip install pytest -e ".[all]"
pytest tests/ -v
```
