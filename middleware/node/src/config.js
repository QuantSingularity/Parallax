"use strict";

/**
 * VantageConfig - reads from constructor options or VANTAGE_* env vars.
 */
class VantageConfig {
  constructor(opts = {}) {
    this.serviceName =
      opts.serviceName || process.env.VANTAGE_SERVICE_NAME || "unknown-service";
    this.environment =
      opts.environment || process.env.VANTAGE_ENVIRONMENT || "development";
    this.version = opts.version || process.env.VANTAGE_VERSION || "0.1.0";
    this.otelEndpoint =
      opts.otelEndpoint ||
      process.env.VANTAGE_OTEL_ENDPOINT ||
      "http://localhost:4317";
    this.otelHttp =
      opts.otelHttp ||
      process.env.VANTAGE_OTEL_HTTP_ENDPOINT ||
      "http://localhost:4318";
    this.useGrpc =
      opts.useGrpc !== undefined
        ? opts.useGrpc
        : (process.env.VANTAGE_USE_GRPC || "true") === "true";
    this.fluentdHost =
      opts.fluentdHost || process.env.VANTAGE_FLUENTD_HOST || "localhost";
    this.fluentdPort =
      opts.fluentdPort ||
      parseInt(process.env.VANTAGE_FLUENTD_PORT || "24224", 10);
    this.sampleRate =
      opts.sampleRate !== undefined
        ? opts.sampleRate
        : parseFloat(process.env.VANTAGE_TRACE_SAMPLE_RATE || "1.0");
    this.metricsPort =
      opts.metricsPort || parseInt(process.env.VANTAGE_METRICS_PORT || "0", 10);
    this.logLevel = opts.logLevel || process.env.VANTAGE_LOG_LEVEL || "info";
    this.logFormat = opts.logFormat || process.env.VANTAGE_LOG_FORMAT || "json";
  }

  static fromEnv() {
    return new VantageConfig();
  }
}

module.exports = { VantageConfig };
