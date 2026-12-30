import os
from dataclasses import dataclass
from typing import Any


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


_ENVIRONMENT = {
    "service_name": ("VANTAGE_SERVICE_NAME", str),
    "environment": ("VANTAGE_ENVIRONMENT", str),
    "version": ("VANTAGE_VERSION", str),
    "otel_endpoint": ("VANTAGE_OTEL_ENDPOINT", str),
    "otel_http": ("VANTAGE_OTEL_HTTP_ENDPOINT", str),
    "use_grpc": ("VANTAGE_USE_GRPC", _parse_bool),
    "fluentd_host": ("VANTAGE_FLUENTD_HOST", str),
    "fluentd_port": ("VANTAGE_FLUENTD_PORT", int),
    "sample_rate": ("VANTAGE_TRACE_SAMPLE_RATE", float),
    "metrics_port": ("VANTAGE_METRICS_PORT", int),
    "log_level": ("VANTAGE_LOG_LEVEL", str),
    "log_format": ("VANTAGE_LOG_FORMAT", str),
}


@dataclass
class VantageConfig:
    """Settings for a Vantage instrumented service.

    An empty ``fluentd_host`` disables log forwarding and a ``metrics_port`` of 0
    disables the standalone metrics server.
    """

    service_name: str
    environment: str = "development"
    version: str = "0.1.0"
    otel_endpoint: str = "http://localhost:4317"
    otel_http: str = "http://localhost:4318"
    use_grpc: bool = True
    fluentd_host: str = ""
    fluentd_port: int = 24224
    sample_rate: float = 1.0
    metrics_port: int = 0
    log_level: str = "INFO"
    log_format: str = "json"

    def __post_init__(self) -> None:
        if not self.service_name:
            raise ValueError("service_name is required")
        if not 0.0 <= self.sample_rate <= 1.0:
            raise ValueError("sample_rate must be between 0.0 and 1.0")

    @classmethod
    def from_env(cls, **overrides: Any) -> "VantageConfig":
        """Reads ``VANTAGE_*``. An override that is not None wins over its variable."""
        values = {name: value for name, value in overrides.items() if value is not None}
        for name, (variable, parse) in _ENVIRONMENT.items():
            raw = os.getenv(variable)
            if name not in values and raw:
                values[name] = parse(raw)
        if not values.get("service_name"):
            raise ValueError(
                "Pass service_name or set the VANTAGE_SERVICE_NAME environment variable"
            )
        return cls(**values)
