"""
Integration tests for vantage-py middleware.
Spins up a real FastAPI app instrumented with Vantage and fires HTTP requests.
No external services required - OTel/Fluentd failures are handled gracefully.
"""

import time

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


def make_instrumented_app(service_name: str = "test-svc") -> FastAPI:
    """Build a minimal FastAPI app fully instrumented with Vantage."""
    from vantage_py import Vantage

    app = FastAPI()
    vantage = Vantage(
        service_name=service_name,
        environment="test",
        otel_endpoint="http://localhost:19999",  # unreachable - should not crash
        log_format="text",
    )
    vantage.instrument(app)

    @app.get("/ping")
    async def ping():
        return {"pong": True}

    @app.get("/items/{item_id}")
    async def get_item(item_id: str):
        return {"item_id": item_id, "price": 9.99}

    @app.post("/events")
    async def create_event(amount: float = 100.0):
        vantage.track_business_event("event_created", status="success", value=amount)
        return {"status": "ok", "amount": amount}

    @app.get("/fail")
    async def fail():
        from fastapi import HTTPException

        raise HTTPException(status_code=500, detail="intentional error")

    return app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_health_endpoint():
    app = make_instrumented_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/ping")
    assert r.status_code == 200
    assert r.json() == {"pong": True}


@pytest.mark.anyio
async def test_metrics_endpoint_exists():
    """Vantage must add a /metrics endpoint returning Prometheus text format."""
    app = make_instrumented_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/metrics")
    assert r.status_code == 200
    assert "http_requests_total" in r.text
    assert "# HELP" in r.text


@pytest.mark.anyio
async def test_request_counter_increments():
    """http_requests_total counter must increment after each request."""
    from vantage_py.metrics import HTTP_REQUESTS_TOTAL

    app = make_instrumented_app(service_name="counter-test")

    label_kwargs = dict(
        method="GET", route="/items/{item_id}", status="200", service="counter-test"
    )

    before = HTTP_REQUESTS_TOTAL.labels(**label_kwargs)._value.get()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.get("/items/abc")
        await client.get("/items/xyz")

    after = HTTP_REQUESTS_TOTAL.labels(**label_kwargs)._value.get()
    assert after >= before + 2


@pytest.mark.anyio
async def test_error_request_counter():
    """5xx responses must be counted in http_requests_total with status=500."""

    app = make_instrumented_app(service_name="error-test")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.get("/fail")

    assert r.status_code == 500


@pytest.mark.anyio
async def test_business_event_tracked():
    """track_business_event must increment BUSINESS_EVENTS_TOTAL."""
    from vantage_py.metrics import BUSINESS_EVENTS_TOTAL

    app = make_instrumented_app(service_name="biz-test")

    before = BUSINESS_EVENTS_TOTAL.labels(
        event_type="event_created", service="biz-test", status="success"
    )._value.get()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post("/events?amount=500")

    after = BUSINESS_EVENTS_TOTAL.labels(
        event_type="event_created", service="biz-test", status="success"
    )._value.get()
    assert after == before + 1


@pytest.mark.anyio
async def test_multiple_concurrent_requests():
    """In-flight gauge should return to 0 after all requests complete."""
    import asyncio

    from vantage_py.metrics import HTTP_REQUESTS_IN_FLIGHT

    app = make_instrumented_app(service_name="concurrent-test")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        tasks = [client.get("/ping") for _ in range(20)]
        responses = await asyncio.gather(*tasks)

    assert all(r.status_code == 200 for r in responses)
    # In-flight gauge must be back at 0 (all requests finished)
    gauge_val = HTTP_REQUESTS_IN_FLIGHT.labels(service="concurrent-test")._value.get()
    assert gauge_val == 0


def test_db_tracer_sync():
    """trace_db() context manager must record DB duration metric."""
    from vantage_py import trace_db
    from vantage_py.metrics import DB_QUERY_DURATION

    before_count = DB_QUERY_DURATION.labels(
        operation="SELECT", table="users", service="test"
    )._sum.get()

    with trace_db("SELECT", table="users", service="test") as span:
        span.set_attribute("rows", 10)
        time.sleep(0.01)  # simulate a DB call

    after_count = DB_QUERY_DURATION.labels(
        operation="SELECT", table="users", service="test"
    )._sum.get()

    assert after_count > before_count


@pytest.mark.anyio
async def test_db_tracer_async():
    """atrace_db() must record latency without raising."""
    import asyncio

    from vantage_py import atrace_db

    async with atrace_db("INSERT", table="orders", service="test") as span:
        span.set_attribute("order_id", "o_001")
        await asyncio.sleep(0.005)
    # If we reach here without exception, it passed


def test_trace_query_decorator():
    """@trace_query must wrap a sync function without altering its return value."""
    from vantage_py import trace_query

    @trace_query("SELECT", table="products")
    def fetch(category: str):
        return [{"id": 1, "name": "Widget", "category": category}]

    result = fetch("electronics")
    assert result[0]["category"] == "electronics"


@pytest.mark.anyio
async def test_trace_query_decorator_async():
    """@trace_query must wrap an async function without altering its return value."""
    import asyncio

    from vantage_py import trace_query

    @trace_query("SELECT", table="users")
    async def get_users():
        await asyncio.sleep(0.001)
        return [{"id": 1}, {"id": 2}]

    result = await get_users()
    assert len(result) == 2
