"""Run against a dedicated, migrated PostgreSQL database in CI."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from events_aggregator.models import Event, IdempotencyRecord, OutboxEvent, Place, Ticket
from events_aggregator.outbox import OutboxWorker
from events_aggregator.repositories import EventRepository, TicketRepository
from events_aggregator.schemas import TicketCreate
from events_aggregator.services import TicketService
from events_aggregator.statuses import EventStatus, OutboxEventType


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Dedicated PostgreSQL required")
def test_purchase_concurrency_and_delivery():
    async def run():
        engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
        factory = async_sessionmaker(engine, expire_on_commit=False)
        event_id, place_id, ticket_id = uuid4(), uuid4(), uuid4()
        now = datetime.now(timezone.utc)
        try:
            async with factory() as db:
                db.add(
                    Place(
                        id=place_id, name="Hall", city="City", address="Street", seats_pattern="A1"
                    )
                )
                await db.flush()
                db.add(
                    Event(
                        id=event_id,
                        place_id=place_id,
                        name="Concert",
                        event_time=now + timedelta(days=2),
                        registration_deadline=now + timedelta(days=1),
                        status=EventStatus.PUBLISHED,
                        changed_at=now,
                    )
                )
                await db.commit()
            provider = AsyncMock()
            provider.get_seats.return_value = {"seats": ["A1"]}
            provider.register.return_value = {"ticket_id": str(ticket_id)}
            data = TicketCreate(
                event_id=event_id,
                first_name="Ivan",
                last_name="Ivanov",
                email="ivan@example.com",
                seat="A1",
                idempotency_key=str(uuid4()),
            )

            async def purchase():
                async with factory() as db:
                    return await TicketService(
                        provider,
                        EventRepository(db),
                        TicketRepository(db, idempotency_ttl_seconds=86400),
                        Mock(),
                    ).create(data)

            assert await asyncio.gather(purchase(), purchase()) == [ticket_id, ticket_id]
            provider.register.assert_awaited_once()
            async with factory() as db:
                assert await db.get(Ticket, ticket_id) is not None
                assert (
                    await db.get(IdempotencyRecord, data.idempotency_key)
                ).ticket_id == ticket_id
                assert await db.scalar(select(func.count()).select_from(OutboxEvent)) == 1
            # Force a uniqueness failure in the same commit: neither the new
            # ticket nor its outbox event may survive.
            rejected_ticket = uuid4()
            async with factory() as db:
                with pytest.raises(IntegrityError):
                    await TicketRepository(db, idempotency_ttl_seconds=86400).save(
                        rejected_ticket,
                        data,
                        outbox_event=OutboxEvent(
                            event_type=OutboxEventType.TICKET_PURCHASED,
                            payload={
                                "ticket_id": str(rejected_ticket),
                                "message": "Registration confirmed",
                            },
                        ),
                        request_hash="x" * 64,
                    )
                await db.rollback()
            async with factory() as db:
                assert await db.get(Ticket, rejected_ticket) is None
                assert await db.scalar(select(func.count()).select_from(OutboxEvent)) == 1
            requests = []

            def notification(request):
                requests.append(request.content)
                return httpx.Response(503 if len(requests) == 1 else 201)

            async with httpx.AsyncClient(transport=httpx.MockTransport(notification)) as client:
                worker = OutboxWorker(factory, client, "https://example.com", "token", 10)
                assert await worker.run_once() == 0
                assert await worker.run_once() == 1
                assert await worker.run_once() == 0
            assert len(requests) == 2 and requests[0] == requests[1]
            async with factory() as db:
                assert await db.scalar(select(OutboxEvent.status)) == "sent"
        finally:
            await engine.dispose()

    asyncio.run(run())
