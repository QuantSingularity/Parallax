/// <reference types="node" />

export interface VantageOptions {
  serviceName?: string;
  environment?: string;
  version?: string;
  otelEndpoint?: string;
  otelHttp?: string;
  useGrpc?: boolean;
  fluentdHost?: string;
  fluentdPort?: number;
  sampleRate?: number;
  metricsPort?: number;
  logLevel?: "debug" | "info" | "warn" | "error";
  logFormat?: "json" | "text";
}

export interface Logger {
  debug(message: string, meta?: Record<string, unknown>): void;
  info(message: string, meta?: Record<string, unknown>): void;
  warn(message: string, meta?: Record<string, unknown>): void;
  error(message: string, meta?: Record<string, unknown>): void;
}

export interface Tracer {
  startSpan(name: string, options?: unknown): Span;
  startActiveSpan<T>(name: string, fn: (span: Span) => T): T;
}

export interface Span {
  setAttribute(key: string, value: string | number | boolean): this;
  addEvent(name: string, attributes?: Record<string, unknown>): this;
  recordException(error: Error): this;
  end(): void;
}

export interface Metrics {
  httpRequestsTotal: unknown;
  httpRequestDuration: unknown;
  httpRequestsInFlight: unknown;
  dbQueryDuration: unknown;
  dbErrorsTotal: unknown;
  businessEventsTotal: unknown;
  trackBusinessEvent(
    eventType: string,
    service: string,
    status?: string,
    value?: number,
    metricName?: string,
  ): void;
  register: unknown;
}

export declare class VantageConfig {
  constructor(opts?: VantageOptions);
  static fromEnv(): VantageConfig;
  serviceName: string;
  environment: string;
  version: string;
  otelEndpoint: string;
  sampleRate: number;
  logLevel: string;
  logFormat: string;
}

export declare class Vantage {
  constructor(opts?: VantageOptions);
  static fromEnv(): Vantage;
  config: VantageConfig;

  instrument(app: unknown): unknown;
  getLogger(name?: string): Logger;
  getTracer(name?: string): Tracer;
  trackBusinessEvent(
    eventType: string,
    status?: string,
    value?: number,
    metricName?: string,
  ): void;
  shutdown(): Promise<void>;
}

export declare function getLogger(name?: string): Logger;
export declare function getMetrics(): Metrics;
