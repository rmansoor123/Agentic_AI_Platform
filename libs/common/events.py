"""Events on the Kafka-compatible bus. Payloads carry IDs, never message text."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from common.config import env
from common.tenancy import TenantDB

log = logging.getLogger("events")
Handler = Callable[[dict[str, Any]], Awaitable[None]]


class Outbox:
    """Sends events, and keeps them in the database until the bus has them.

    async with db.tx(org) as conn:
        ...                                 # what happened
        await outbox.add(conn, topic, event)  # saved with it, or not at all
    outbox.send_soon()

    An event may arrive twice, so handlers must be idempotent. The service starts and works while the bus is down."""

    EVERY_S = 5.0

    def __init__(self, db: TenantDB) -> None:
        self._db, self._wake = db, asyncio.Event()
        self._producer: AIOKafkaProducer | None = None
        self._task = asyncio.create_task(self._run())

    async def add(self, conn: Any, topic: str, event: dict[str, Any]) -> None:
        await conn.execute(
            "INSERT INTO public.unsent_events (org_id, topic, event) VALUES ($1,$2,$3)",
            event["org_id"],
            topic,
            json.dumps(event),
        )

    def send_soon(self) -> None:
        self._wake.set()

    async def stop(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        if self._producer:
            await self._producer.stop()

    async def _run(self) -> None:
        while True:
            try:
                async with asyncio.timeout(self.EVERY_S):
                    await self._wake.wait()
            except TimeoutError:
                pass
            self._wake.clear()
            try:
                for org in await self._db.unsent_orgs():
                    while await self._send(org):
                        pass
            except Exception as exc:
                log.warning("events wait, the bus or the database is away: %s", exc)
                await asyncio.sleep(1)

    async def _connected(self) -> AIOKafkaProducer:
        if self._producer is None:
            producer = AIOKafkaProducer(
                bootstrap_servers=env("KAFKA_BROKERS"), acks="all", request_timeout_ms=10_000
            )
            try:
                await producer.start()
            except Exception:
                await producer.stop()
                raise
            self._producer = producer
        return self._producer

    async def _send(self, org_id: str) -> bool:
        """One event, the oldest. Keyed by tenant, so one tenant's events stay in order."""
        producer = await self._connected()
        async with self._db.tx(org_id) as conn:
            row = await conn.fetchrow(
                "SELECT event_id, topic, event FROM public.unsent_events ORDER BY event_id LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            if row is None:
                return False
            await producer.send_and_wait(row["topic"], row["event"].encode(), key=org_id.encode())
            await conn.execute("DELETE FROM public.unsent_events WHERE event_id=$1", row["event_id"])
        return True


async def consume(topic: str, group: str, handle: Handler) -> None:
    """At least once: an event is committed only after handling, so handlers must be idempotent."""
    consumer = AIOKafkaConsumer(
        topic,
        bootstrap_servers=env("KAFKA_BROKERS"),
        group_id=group,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        metadata_max_age_ms=5000,
    )
    await consumer.start()
    try:
        async for message in consumer:
            for attempt in range(4):
                try:
                    await handle(json.loads(message.value))
                    break
                except Exception:
                    log.exception("%s: attempt %s failed at offset %s", topic, attempt + 1, message.offset)
                    if attempt < 3:  # then skipped, so one bad event cannot block the topic
                        await asyncio.sleep(2**attempt)
            await consumer.commit()
    finally:
        await consumer.stop()
