"use strict";

const { VantageConfig } = require("./config");
const {
  _init: _initLogger,
  _shutdown: _shutdownLogger,
  getLogger,
} = require("./logger");
const { getMetrics, trackBusinessEvent } = require("./metrics");

/**
 * Vantage — Node.js auto-instrumentation.
 *
 * Three-line integration:
 *   const { Vantage } = require('vantage-node');
 *   const vantage = new Vantage({ serviceName: 'my-service', environment: 'production', otelEndpoint: 'http://otel:4317' });
 *   vantage.instrument(app);
 */
class Vantage {
  constructor(opts = {}) {
    this.config = new VantageConfig(opts);
    this._sdk = null;
    this._setup();
  }

  static fromEnv() {
    return new Vantage();
  }

  _setup() {
    // 1 — Init structured logger
    _initLogger(this.config);
    this._logger = getLogger("vantage");

    // 2 — Init OTel SDK
    this._setupTracing();

    this._logger.info("Vantage initialised", {
      service: this.config.serviceName,
      environment: this.config.environment,
      version: this.config.version,
      otel: this.config.otelEndpoint,
    });
  }

  _setupTracing() {
    try {
      const { NodeSDK } = require("@opentelemetry/sdk-node");
      const { Resource } = require("@opentelemetry/resources");
      const {
        SemanticResourceAttributes,
      } = require("@opentelemetry/semantic-conventions");
      const {
        TraceIdRatioBasedSampler,
        ParentBasedSampler,
      } = require("@opentelemetry/sdk-trace-node");
      const {
        HttpInstrumentation,
      } = require("@opentelemetry/instrumentation-http");
      const {
        ExpressInstrumentation,
      } = require("@opentelemetry/instrumentation-express");

      let exporter;
      try {
        if (this.config.useGrpc) {
          const {
            OTLPTraceExporter,
          } = require("@opentelemetry/exporter-trace-otlp-grpc");
          exporter = new OTLPTraceExporter({ url: this.config.otelEndpoint });
        } else {
          const {
            OTLPTraceExporter,
          } = require("@opentelemetry/exporter-trace-otlp-http");
          exporter = new OTLPTraceExporter({ url: this.config.otelHttp });
        }
      } catch (e) {
        this._logger.warn(
          "Could not init OTel exporter — traces will not be exported",
          { error: e.message },
        );
        return;
      }

      const resource = new Resource({
        [SemanticResourceAttributes.SERVICE_NAME]: this.config.serviceName,
        [SemanticResourceAttributes.SERVICE_VERSION]: this.config.version,
        "deployment.environment": this.config.environment,
      });

      this._sdk = new NodeSDK({
        resource,
        traceExporter: exporter,
        sampler: new ParentBasedSampler({
          root: new TraceIdRatioBasedSampler(this.config.sampleRate),
        }),
        instrumentations: [
          new HttpInstrumentation(),
          new ExpressInstrumentation(),
        ],
      });

      this._sdk.start();
      this._logger.info("OTel SDK started", {
        endpoint: this.config.otelEndpoint,
      });
    } catch (e) {
      this._logger.warn("OTel setup skipped — packages not installed", {
        error: e.message,
      });
    }
  }

  /**
   * Instrument an Express application.
   * Adds: request logging, Prometheus metrics, /metrics endpoint.
   *
   * @param {object} app - Express application instance
   * @returns {object} The same app instance
   */
  instrument(app) {
    const cfg = this.config;
    const metrics = getMetrics();
    const logger = this._logger;

    // ── Request metrics + logging middleware ─────────────────────────────────
    app.use((req, res, next) => {
      const start = process.hrtime.bigint();
      metrics.httpRequestsInFlight.labels(cfg.serviceName).inc();

      // Normalise route (avoid high-cardinality paths like /users/123)
      const getRoute = () => {
        if (req.route) return req.route.path;
        return req.path.replace(/\/[0-9a-f-]{8,}/gi, "/:id");
      };

      res.on("finish", () => {
        const elapsed = Number(process.hrtime.bigint() - start) / 1e9;
        const route = getRoute();
        const method = req.method;
        const status = String(res.statusCode);

        metrics.httpRequestsInFlight.labels(cfg.serviceName).dec();
        metrics.httpRequestsTotal
          .labels(method, route, status, cfg.serviceName)
          .inc();
        metrics.httpRequestDuration
          .labels(method, route, cfg.serviceName)
          .observe(elapsed);

        const level =
          res.statusCode >= 500
            ? "error"
            : res.statusCode >= 400
              ? "warn"
              : "info";
        logger[level](`${method} ${route} → ${status}`, {
          "http.method": method,
          "http.route": route,
          "http.status_code": res.statusCode,
          "http.duration_ms": (elapsed * 1000).toFixed(2),
          "http.url": req.originalUrl,
        });
      });

      next();
    });

    // ── /metrics endpoint ────────────────────────────────────────────────────
    const client = require("prom-client");
    app.get("/metrics", async (req, res) => {
      try {
        res.set("Content-Type", client.register.contentType);
        res.end(await client.register.metrics());
      } catch (e) {
        res.status(500).end(e.message);
      }
    });

    // ── /health endpoint ─────────────────────────────────────────────────────
    app.get("/health", (req, res) => {
      res.json({
        status: "ok",
        service: cfg.serviceName,
        version: cfg.version,
      });
    });

    logger.info(`Vantage instrumented Express app: ${cfg.serviceName}`);
    return app;
  }

  getLogger(name = "app") {
    return getLogger(name);
  }

  getTracer(name) {
    try {
      const api = require("@opentelemetry/api");
      return api.trace.getTracer(name || this.config.serviceName);
    } catch (_) {
      return _noopTracer;
    }
  }

  trackBusinessEvent(
    eventType,
    status = "success",
    value = null,
    metricName = "value",
  ) {
    trackBusinessEvent(
      eventType,
      this.config.serviceName,
      status,
      value,
      metricName,
    );
  }

  async shutdown() {
    if (this._sdk) {
      try {
        await this._sdk.shutdown();
      } catch (_) {}
      this._sdk = null;
    }
    this._logger.info("Vantage shutdown complete");
    // Close the Fluentd socket / logger transports so the event loop can drain.
    try {
      _shutdownLogger();
    } catch (_) {}
  }
}

// ── No-op tracer for when OTel is not available ────────────────────────────────
const _noopSpan = {
  setAttribute: () => _noopSpan,
  addEvent: () => _noopSpan,
  recordException: () => _noopSpan,
  end: () => {},
};
const _noopTracer = {
  startSpan: () => _noopSpan,
  startActiveSpan: (name, fn) => fn(_noopSpan),
};

module.exports = { Vantage };
