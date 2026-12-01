import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from events_aggregator.errors import IdempotencyConflict
from events_aggregator.schemas import TicketCreate
from events_aggregator.services import TicketService


def test_retry_returns_original_ticket_without_provider_call():
    async def run():
        ticket_id, event_id = uuid4(), uuid4()
        data = TicketCreate(event_id=event_id, first_name="Ivan", last_name="Ivanov",
                            email="ivan@example.com", seat="A1", idempotency_key="retry")
        tickets = AsyncMock()
        # Compute the hash using the same canonical payload as the service.
        import hashlib
        import json
        digest = hashlib.sha256(json.dumps(
            data.model_dump(mode="json", exclude={"idempotency_key"}),
            sort_keys=True, ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        tickets.get_idempotency.return_value = SimpleNamespace(
            ticket_id=ticket_id, request_hash=digest
        )
        provider, events, cache = AsyncMock(), AsyncMock(), Mock()
        assert await TicketService(provider, events, tickets, cache).create(data) == ticket_id
        tickets.lock_idempotency.assert_awaited_once_with("retry")
        provider.register.assert_not_awaited()
        events.get.assert_not_awaited()

    asyncio.run(run())


def test_retry_with_different_payload_is_conflict():
    async def run():
        data = TicketCreate(event_id=uuid4(), first_name="Ivan", last_name="Ivanov",
                            email="ivan@example.com", seat="A1", idempotency_key="retry")
        tickets = AsyncMock()
        tickets.get_idempotency.return_value = SimpleNamespace(
            ticket_id=uuid4(), request_hash="different"
        )
        provider, events, cache = AsyncMock(), AsyncMock(), Mock()
        with pytest.raises(IdempotencyConflict):
            await TicketService(provider, events, tickets, cache).create(data)
        provider.register.assert_not_awaited()

    asyncio.run(run())


def test_failed_provider_registration_does_not_save_key():
    from datetime import datetime, timedelta, timezone

    import httpx

    from events_aggregator.errors import ProviderUnavailable
    from events_aggregator.statuses import EventStatus

    async def run():
        data = TicketCreate(event_id=uuid4(), first_name="Ivan", last_name="Ivanov",
                            email="ivan@example.com", seat="A1", idempotency_key="retry")
        tickets, provider, events = AsyncMock(), AsyncMock(), AsyncMock()
        tickets.get_idempotency.return_value = None
        future = datetime.now(timezone.utc) + timedelta(days=1)
        events.get.return_value = SimpleNamespace(status=EventStatus.PUBLISHED,
                                                  event_time=future, registration_deadline=future,
                                                  name="Concert")
        provider.get_seats.return_value = {"seats": ["A1"]}
        provider.register.side_effect = httpx.ConnectError("down")
        with pytest.raises(ProviderUnavailable):
            await TicketService(provider, events, tickets, Mock()).create(data)
        tickets.save.assert_not_awaited()

    asyncio.run(run())
