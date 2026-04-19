from setuptools import find_packages, setup

setup(
    name="vantage-py",
    version="0.1.0",
    description="Vantage — Python auto-instrumentation middleware (traces, logs, metrics)",
    author="Abrar Ahmed",
    packages=find_packages(where="src"),
    package_dir={"": "src"},
    python_requires=">=3.9",
    install_requires=[
        "prometheus-client>=0.20.0",
    ],
    extras_require={
        "tracing": [
            "opentelemetry-api>=1.24.0",
            "opentelemetry-sdk>=1.24.0",
            "opentelemetry-exporter-otlp-proto-grpc>=1.24.0",
            "opentelemetry-exporter-otlp-proto-http>=1.24.0",
            "opentelemetry-instrumentation-logging>=0.45b0",
        ],
        "fastapi": [
            "opentelemetry-instrumentation-fastapi>=0.45b0",
            "opentelemetry-instrumentation-httpx>=0.45b0",
            "starlette>=0.37.0",
        ],
        "flask": [
            "opentelemetry-instrumentation-flask>=0.45b0",
            "flask>=3.0.0",
        ],
        "sqlalchemy": [
            "opentelemetry-instrumentation-sqlalchemy>=0.45b0",
        ],
        "logging": [
            "fluent-logger>=0.10.0",
        ],
        "all": [
            "opentelemetry-api>=1.24.0",
            "opentelemetry-sdk>=1.24.0",
            "opentelemetry-exporter-otlp-proto-grpc>=1.24.0",
            "opentelemetry-exporter-otlp-proto-http>=1.24.0",
            "opentelemetry-instrumentation-logging>=0.45b0",
            "opentelemetry-instrumentation-fastapi>=0.45b0",
            "opentelemetry-instrumentation-flask>=0.45b0",
            "opentelemetry-instrumentation-sqlalchemy>=0.45b0",
            "opentelemetry-instrumentation-httpx>=0.45b0",
            "starlette>=0.37.0",
            "fluent-logger>=0.10.0",
            "prometheus-client>=0.20.0",
        ],
    },
)
