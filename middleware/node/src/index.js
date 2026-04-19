"use strict";

/**
 * Vantage Node.js Middleware
 * ==========================
 * Auto-instruments any Express/Node.js service with traces, structured logs,
 * and Prometheus metrics using a single require and three lines of config.
 *
 * Usage (Express):
 *   const { Vantage } = require('vantage-node');
 *
 *   const vantage = new Vantage({
 *     serviceName:  'payment-service',
 *     environment:  'production',
 *     otelEndpoint: 'http://otel-collector:4317',
 *   });
 *   vantage.instrument(app);   // app is your Express instance
 *
 * Usage (from env vars):
 *   const vantage = Vantage.fromEnv();
 *   vantage.instrument(app);
 */

const { Vantage } = require("./vantage");
const { getLogger } = require("./logger");
const { getMetrics } = require("./metrics");
const { traceDb, traceDbFn } = require("./db_tracer");
const config = require("./config");

module.exports = {
  Vantage,
  getLogger,
  getMetrics,
  traceDb,
  traceDbFn,
  VantageConfig: config.VantageConfig,
};
