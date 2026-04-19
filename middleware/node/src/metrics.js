"use strict";

const client = require("prom-client");

// Enable default Node.js metrics (heap, GC, event loop lag, etc.)
client.collectDefaultMetrics({ prefix: "nodejs_" });

// ── HTTP Metrics ───────────────────────────────────────────────────────────────

const httpRequestsTotal = new client.Counter({
  name: "http_requests_total",
  help: "Total HTTP requests",
  labelNames: ["method", "route", "status", "service"],
});

const httpRequestDuration = new client.Histogram({
  name: "http_request_duration_seconds",
  help: "HTTP request duration in seconds",
  labelNames: ["method", "route", "service"],
  buckets: [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
});

const httpRequestsInFlight = new client.Gauge({
  name: "http_requests_in_flight",
  help: "Currently active HTTP requests",
  labelNames: ["service"],
});

const httpRequestSize = new client.Histogram({
  name: "http_request_size_bytes",
  help: "HTTP request body size in bytes",
  labelNames: ["method", "route", "service"],
  buckets: [64, 256, 1024, 4096, 16384, 65536, 262144, 1048576],
});

// ── Database Metrics ───────────────────────────────────────────────────────────

const dbQueryDuration = new client.Histogram({
  name: "db_query_duration_seconds",
  help: "Database query duration in seconds",
  labelNames: ["operation", "table", "service"],
  buckets: [0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0],
});

const dbErrorsTotal = new client.Counter({
  name: "db_errors_total",
  help: "Total database errors",
  labelNames: ["operation", "service"],
});

// ── Business Metrics ───────────────────────────────────────────────────────────

const businessEventsTotal = new client.Counter({
  name: "vantage_business_events_total",
  help: "Custom business events",
  labelNames: ["event_type", "service", "status"],
});

const businessValue = new client.Histogram({
  name: "vantage_business_value",
  help: "Business metric value (e.g. transaction amount)",
  labelNames: ["metric_name", "service"],
  buckets: [1, 10, 100, 1000, 10000, 100000],
});

/**
 * Track a custom business event.
 *
 * @param {string} eventType  - e.g. 'payment_processed'
 * @param {string} service    - service name
 * @param {string} status     - 'success' | 'failed' | 'pending'
 * @param {number} [value]    - optional numeric value (e.g. transaction amount)
 * @param {string} [metricName] - label for the value histogram
 */
function trackBusinessEvent(
  eventType,
  service,
  status = "success",
  value = null,
  metricName = "value",
) {
  businessEventsTotal.labels(eventType, service, status).inc();
  if (value !== null && !isNaN(value)) {
    businessValue.labels(metricName, service).observe(value);
  }
}

function getMetrics() {
  return {
    httpRequestsTotal,
    httpRequestDuration,
    httpRequestsInFlight,
    httpRequestSize,
    dbQueryDuration,
    dbErrorsTotal,
    businessEventsTotal,
    businessValue,
    trackBusinessEvent,
    register: client.register,
  };
}

module.exports = { getMetrics, trackBusinessEvent };
