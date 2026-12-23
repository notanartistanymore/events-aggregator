import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from prometheus_client import REGISTRY

from events_aggregator.cache import SeatsCache
from events_aggregator.database import get_db
from events_aggregator.events_provider import EventsProviderClient
from events_aggregator.main import app


def test_http_metrics():
    labels = {
        "method": "GET",
        "endpoint": "/api/health",
        "status": "200",
    }

    before = REGISTRY.get_sample_value("http_requests_total", labels) or 0

    async def run():
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/health")
            assert response.status_code == 200

    asyncio.run(run())

    after = REGISTRY.get_sample_value("http_requests_total", labels)

    assert after == before + 1


def test_metrics_endpoint():
    async def dummy_db():
        db = AsyncMock()
        db.scalar.side_effect = [200, 15, 3]
        yield db

    async def run():
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get("/metrics")

        assert response.status_code == 200
        assert "events_total 200.0" in response.text
        assert "tickets_created_total 15.0" in response.text
        assert "tickets_cancelled_total 3.0" in response.text
        assert "# TYPE http_requests_total counter" in response.text
        assert "# TYPE http_request_duration_seconds histogram" in response.text

    app.dependency_overrides[get_db] = dummy_db

    try:
        asyncio.run(run())
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_cache_metrics():
    hits_before = REGISTRY.get_sample_value("cache_hits_total") or 0
    misses_before = REGISTRY.get_sample_value("cache_misses_total") or 0

    cache = SeatsCache(30)
    event_id = uuid4()

    assert cache.get(event_id) is None

    cache.set(event_id, ["A1"])

    assert cache.get(event_id) == ["A1"]

    assert REGISTRY.get_sample_value("cache_hits_total") == hits_before + 1
    assert REGISTRY.get_sample_value("cache_misses_total") == misses_before + 1


def test_provider_metrics():
    labels = {
        "endpoint": "/api/events/",
        "status": "200",
    }

    before = REGISTRY.get_sample_value("events_provider_requests_total", labels) or 0

    async def run():
        transport = AsyncMock()
        request = httpx.Request("GET", "https://example.com/api/events/")

        transport.request.return_value = httpx.Response(
            200,
            json={"results": [], "next": None},
            request=request,
        )

        provider = EventsProviderClient(
            "https://example.com",
            "token",
            client=transport,
        )

        await provider.get_events("2000-01-01")

    asyncio.run(run())

    after = REGISTRY.get_sample_value("events_provider_requests_total", labels)

    assert after == before + 1


def test_http_duration_metrics():
    labels = {
        "method": "GET",
        "endpoint": "/api/health",
    }

    before = REGISTRY.get_sample_value("http_request_duration_seconds_count", labels) or 0

    async def run():
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/health")
            assert response.status_code == 200

    asyncio.run(run())

    after = REGISTRY.get_sample_value("http_request_duration_seconds_count", labels)

    assert after == before + 1
