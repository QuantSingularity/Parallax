"use strict";

const winston = require("winston");

let _config = null;
const _loggers = {};

/**
 * JSON log format that injects OTel trace/span IDs for log-trace correlation.
 */
const vantageFormat = winston.format((info) => {
  // Inject trace context if OTel is active
  try {
    const api = require("@opentelemetry/api");
    const span = api.trace.getActiveSpan();
    if (span) {
      const ctx = span.spanContext();
      if (api.isSpanContextValid(ctx)) {
        info.trace_id = ctx.traceId;
        info.span_id = ctx.spanId;
      }
    }
  } catch (_) {}

  // Add standard fields
  if (_config) {
    info.service = _config.serviceName;
    info.environment = _config.environment;
    info.version = _config.version;
  }
  info.host = require("os").hostname();
  info["@timestamp"] = new Date().toISOString();

  return info;
});

/**
 * Fluentd transport for Winston.
 * Forwards log records to Fluentd TCP input.
 */
class FluentdTransport extends winston.Transport {
  constructor(opts = {}) {
    super(opts);
    this.tag = opts.tag || "vantage.node";
    this.host = opts.host || "localhost";
    this.port = opts.port || 24224;
    this._client = null;
    this._initClient();
  }

  _initClient() {
    try {
      const fluent = require("fluent-logger");
      this._client = fluent.createFluentSender(this.tag, {
        host: this.host,
        port: this.port,
        timeout: 3.0,
        reconnectInterval: 600000,
      });
    } catch (_) {
      // fluent-logger not available — silently skip
    }
  }

  log(info, callback) {
    if (this._client) {
      try {
        this._client.emit("log", info);
      } catch (_) {}
    }
    callback();
  }

  close() {
    if (this._client && typeof this._client.end === "function") {
      try {
        this._client.end();
      } catch (_) {}
    }
    this._client = null;
  }
}

/**
 * Initialise the logger subsystem.
 * Called internally by Vantage.
 */
function _init(cfg) {
  _config = cfg;
}

/**
 * Close all logger transports (notably the Fluentd TCP socket) and clear the
 * registry. Without this the Fluentd sender keeps the Node event loop alive,
 * so a process/test run never exits cleanly.
 */
function _shutdown() {
  for (const name of Object.keys(_loggers)) {
    const logger = _loggers[name];
    for (const t of logger.transports || []) {
      if (typeof t.close === "function") {
        try {
          t.close();
        } catch (_) {}
      }
    }
    try {
      logger.close();
    } catch (_) {}
    delete _loggers[name];
  }
}

/**
 * Get a structured logger instance.
 *
 * @param {string} name - Logger name / module identifier
 * @returns {winston.Logger}
 *
 * Usage:
 *   const logger = getLogger('payments');
 *   logger.info('Payment processed', { orderId: 'o_123', amount: 99.99 });
 *   logger.error('Payment failed',   { error: err.message });
 */
function getLogger(name = "vantage") {
  if (_loggers[name]) return _loggers[name];

  const cfg = _config || {};

  const transports = [
    new winston.transports.Console({
      format:
        cfg.logFormat === "json"
          ? winston.format.combine(vantageFormat(), winston.format.json())
          : winston.format.combine(vantageFormat(), winston.format.simple()),
    }),
  ];

  // Add Fluentd transport if host configured
  if (cfg.fluentdHost && cfg.fluentdHost !== "") {
    transports.push(
      new FluentdTransport({
        tag: `vantage.${cfg.serviceName || "node"}`,
        host: cfg.fluentdHost,
        port: cfg.fluentdPort || 24224,
      }),
    );
  }

  const logger = winston.createLogger({
    level: cfg.logLevel || "info",
    defaultMeta: { logger: name },
    transports,
  });

  _loggers[name] = logger;
  return logger;
}

module.exports = { getLogger, _init, _shutdown };
