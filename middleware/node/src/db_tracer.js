"use strict";

/**
 * Vantage DB Tracer — Node.js
 * ============================
 * Utility for manually tracing DB operations with OTel + Prometheus metrics.
 * Use when the auto-instrumentation doesn't cover your driver
 * (e.g. raw pg, ioredis, mongoose with custom queries).
 *
 * Usage:
 *   const { traceDb } = require('vantage-node/db_tracer');
 *
 *   // Promise-based
 *   const result = await traceDb('SELECT', 'users', async (span) => {
 *     span.setAttribute('query.filter', 'active=true');
 *     return db.query('SELECT * FROM users WHERE active = $1', [true]);
 *   });
 *
 *   // Decorator pattern
 *   const tracedFetch = traceDbFn('SELECT', 'orders')(fetchOrders);
 *   const orders = await tracedFetch(userId);
 */

const { getMetrics } = require("./metrics");

let _api = null;
let _tracer = null;

function _getTracer() {
  if (_tracer) return _tracer;
  try {
    _api = require("@opentelemetry/api");
    _tracer = _api.trace.getTracer("vantage.db");
  } catch (_) {
    _tracer = _noopTracer;
  }
  return _tracer;
}

/**
 * Trace a DB operation.
 *
 * @param {string}   operation  - SQL verb: SELECT | INSERT | UPDATE | DELETE | QUERY
 * @param {string}   table      - Primary table name
 * @param {Function} fn         - Async function to execute; receives (span) argument
 * @param {object}   [opts]
 * @param {string}   [opts.dbSystem]  - 'postgresql' | 'mysql' | 'redis' | 'mongodb'
 * @param {string}   [opts.service]   - Service name for Prometheus labels
 * @returns {Promise<*>} Result of fn()
 */
async function traceDb(operation, table, fn, opts = {}) {
  const { dbSystem = "postgresql", service = "unknown" } = opts;
  const metrics = getMetrics();
  const tracer = _getTracer();
  const spanName = `db.${operation.toLowerCase()}`;

  const start = process.hrtime.bigint();
  let error = false;

  const span = tracer.startSpan(spanName, {
    attributes: {
      "db.system": dbSystem,
      "db.operation": operation,
      "db.sql.table": table,
    },
  });

  // Make span active in context
  const ctx = _api
    ? _api.context.with(
        _api.trace.setSpan(_api.context.active(), span),
        () => {},
      )
    : null;

  try {
    const result = await fn(span);
    return result;
  } catch (err) {
    error = true;
    if (span.recordException) span.recordException(err);
    if (span.setStatus && _api) {
      span.setStatus({ code: _api.SpanStatusCode.ERROR, message: err.message });
    }
    metrics.dbErrorsTotal.labels(operation, service).inc();
    throw err;
  } finally {
    const elapsedSec = Number(process.hrtime.bigint() - start) / 1e9;
    metrics.dbQueryDuration
      .labels(operation, table, service)
      .observe(elapsedSec);
    if (span.end) span.end();
  }
}

/**
 * Higher-order function that wraps an async DB function with tracing.
 *
 * @param {string} operation
 * @param {string} table
 * @param {object} [opts]
 * @returns {Function} Decorator that wraps the provided fn
 *
 * Usage:
 *   const fetchUser = traceDbFn('SELECT', 'users')(async (id) => {
 *     return db.query('SELECT * FROM users WHERE id = $1', [id]);
 *   });
 *   const user = await fetchUser(userId);
 */
function traceDbFn(operation, table, opts = {}) {
  return function decorator(fn) {
    return async function (...args) {
      return traceDb(operation, table, () => fn(...args), opts);
    };
  };
}

// ── No-op tracer fallback ──────────────────────────────────────────────────────
const _noopSpan = {
  setAttribute: () => _noopSpan,
  recordException: () => _noopSpan,
  setStatus: () => _noopSpan,
  end: () => {},
};
const _noopTracer = {
  startSpan: () => _noopSpan,
};

module.exports = { traceDb, traceDbFn };
