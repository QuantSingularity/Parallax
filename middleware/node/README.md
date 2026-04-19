# vantage-node

> Auto-instrumentation middleware for Node.js/Express services.
> Single import, three lines of config - traces, logs, and metrics.

## Install

```bash
npm install vantage-node
# or from source:
cd middleware/node && npm install
```

## Usage

```javascript
const express = require("express");
const { Vantage } = require("vantage-node");

const vantage = new Vantage({
  serviceName: "my-service",
  environment: "production",
  otelEndpoint: "http://otel-collector:4317",
});
const app = express();
vantage.instrument(app);
```

From env vars:

```javascript
const vantage = Vantage.fromEnv();
vantage.instrument(app);
```

## Environment Variables

| Variable                    | Default                 | Description             |
| --------------------------- | ----------------------- | ----------------------- |
| `VANTAGE_SERVICE_NAME`      | `unknown-service`       | Service identifier      |
| `VANTAGE_ENVIRONMENT`       | `development`           | deployment environment  |
| `VANTAGE_OTEL_ENDPOINT`     | `http://localhost:4317` | OTel gRPC endpoint      |
| `VANTAGE_FLUENTD_HOST`      | `localhost`             | Fluentd host            |
| `VANTAGE_FLUENTD_PORT`      | `24224`                 | Fluentd port            |
| `VANTAGE_TRACE_SAMPLE_RATE` | `1.0`                   | Sampling rate (0.0–1.0) |
| `VANTAGE_LOG_LEVEL`         | `info`                  | Winston log level       |
| `VANTAGE_LOG_FORMAT`        | `json`                  | `json` or `text`        |

## API

### `new Vantage(opts)` / `Vantage.fromEnv()`

### `vantage.instrument(app)` → Express app

Adds request middleware, `/metrics`, and `/health` routes.

### `vantage.getLogger(name)` → Winston logger

```javascript
const logger = vantage.getLogger("payments");
logger.info("Payment processed", { amount: 99.99, userId: "u_123" });
```

### `vantage.getTracer(name)` → OTel tracer

```javascript
const tracer = vantage.getTracer();
tracer.startActiveSpan("fraud-check", (span) => {
  span.setAttribute("txn.id", txnId);
  // ... your logic ...
  span.end();
});
```

### `vantage.trackBusinessEvent(eventType, status, value, metricName)`

```javascript
vantage.trackBusinessEvent(
  "payment_processed",
  "success",
  250.0,
  "payment_amount",
);
```

### `traceDb(operation, table, fn, opts)` - DB tracing helper

```javascript
const { traceDb } = require("vantage-node");

const users = await traceDb(
  "SELECT",
  "users",
  async (span) => {
    span.setAttribute("filter", "active=true");
    return db.query("SELECT * FROM users WHERE active = $1", [true]);
  },
  { dbSystem: "postgresql", service: "my-service" },
);
```

## What's Auto-Instrumented

| Signal    | Details                                                                                                    |
| --------- | ---------------------------------------------------------------------------------------------------------- |
| Traces    | All HTTP requests via `@opentelemetry/instrumentation-express`                                             |
| Metrics   | `http_requests_total`, `http_request_duration_seconds`, `http_requests_in_flight`, Node.js runtime metrics |
| Logs      | Structured JSON via Winston, Fluentd forwarding, trace ID injection                                        |
| Endpoints | `/metrics` (Prometheus), `/health` (JSON status)                                                           |

## Tests

```bash
npm test
```
