import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import urljoin
from uuid import UUID

import httpx
from sqlalchemy import select

from events_aggregator.models import OutboxEvent
from events_aggregator.statuses import OutboxEventType, OutboxStatus

logger = logging.getLogger(__name__)


class OutboxWorker:
    def __init__(
        self, session_factory, client: httpx.AsyncClient, url: str, api_key: str, batch_size: int
    ):
        self.session_factory = session_factory
        self.client = client
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.batch_size = batch_size

    async def run_once(self) -> int:
        if not self.api_key:
            logger.warning("Outbox worker skipped: CAPASHINO_API_TOKEN is missing")
            return 0
        processed = 0
        async with self.session_factory() as session:
            pending = await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.status == OutboxStatus.PENDING)
                .order_by(
                    OutboxEvent.last_attempt_at.asc().nulls_first(),
                    OutboxEvent.created_at,
                    OutboxEvent.id,
                )
                .limit(self.batch_size)
                .with_for_update(skip_locked=True)
            )
            for item in pending.all():
                item.last_attempt_at = datetime.now(timezone.utc)
                if item.event_type != OutboxEventType.TICKET_PURCHASED:
                    logger.error("Unknown outbox event type: %s", item.event_type)
                    item.status = OutboxStatus.FAILED
                    continue
                payload = item.payload
                try:
                    response = await self.client.post(
                        urljoin(self.url, "/api/notifications"),
                        headers={"X-API-Key": self.api_key},
                        json={
                            "message": payload["message"],
                            "reference_id": str(UUID(payload["ticket_id"])),
                            "idempotency_key": str(item.id),
                        },
                    )
                    response.raise_for_status()
                    if response.status_code != 201:
                        raise ValueError(
                            f"Capashino returned unexpected status {response.status_code}"
                        )
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    logger.warning("Outbox send failed for %s: %s", item.id, exc)
                else:
                    item.status = OutboxStatus.SENT
                    processed += 1
            await session.commit()
        return processed


async def scheduled_outbox(stop: asyncio.Event, worker: OutboxWorker, interval: float):
    while not stop.is_set():
        try:
            await worker.run_once()
        except Exception:
            logger.exception("Outbox iteration failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
