import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx

from events_aggregator.outbox import OutboxWorker


def test_outbox_marks_sent_only_on_success():
    async def run():
        item = SimpleNamespace(
            id=uuid4(),
            event_type="ticket_purchased",
            status="pending",
            payload={"ticket_id": str(uuid4()), "message": "Registration confirmed"},
        )
        session = AsyncMock()
        session.scalars.return_value = SimpleNamespace(all=lambda: [item])
        factory = Mock()
        factory.return_value.__aenter__ = AsyncMock(return_value=session)
        factory.return_value.__aexit__ = AsyncMock(return_value=None)
        client = AsyncMock(spec=httpx.AsyncClient)
        client.post.return_value = Mock(status_code=201)
        client.post.return_value.raise_for_status.return_value = None
        worker = OutboxWorker(factory, client, "https://example.com", "token", 10)
        assert await worker.run_once() == 1
        assert item.status == "sent"
        assert client.post.await_args.kwargs["json"]["idempotency_key"] == str(item.id)
        session.commit.assert_awaited_once()

    asyncio.run(run())


def test_outbox_keeps_failed_event_pending():
    async def run():
        item = SimpleNamespace(
            id=uuid4(),
            event_type="ticket_purchased",
            status="pending",
            payload={"ticket_id": str(uuid4()), "message": "Registration confirmed"},
        )
        session = AsyncMock()
        session.scalars.return_value = SimpleNamespace(all=lambda: [item])
        factory = Mock()
        factory.return_value.__aenter__ = AsyncMock(return_value=session)
        factory.return_value.__aexit__ = AsyncMock(return_value=None)
        client = AsyncMock(spec=httpx.AsyncClient)
        client.post.side_effect = httpx.ConnectError("down")
        worker = OutboxWorker(factory, client, "https://example.com", "token", 10)
        assert await worker.run_once() == 0
        assert item.status == "pending"
        session.commit.assert_awaited_once()

    asyncio.run(run())


def test_outbox_marks_unknown_event_as_failed():
    async def run():
        item = SimpleNamespace(
            id=uuid4(),
            event_type="unknown_event",
            status="pending",
            payload={},
        )

        session = AsyncMock()
        session.scalars.return_value = SimpleNamespace(all=lambda: [item])

        factory = Mock()
        factory.return_value.__aenter__ = AsyncMock(return_value=session)
        factory.return_value.__aexit__ = AsyncMock(return_value=None)

        client = AsyncMock(spec=httpx.AsyncClient)

        worker = OutboxWorker(factory, client, "https://example.com", "token", 10)

        assert await worker.run_once() == 0
        assert item.status == "failed"

        client.post.assert_not_awaited()
        session.commit.assert_awaited_once()

    asyncio.run(run())
