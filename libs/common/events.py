"""Events on the Kafka-compatible bus. Payloads carry IDs, never message text."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

from common.config import env

log = logging.getLogger("events")
Handler = Callable[[dict[str, Any]], Awaitable[None]]


class Publisher:
    async def start(self) -> None:
        self._producer = AIOKafkaProducer(bootstrap_servers=env("KAFKA_BROKERS"), acks="all")
        await self._producer.start()

    async def stop(self) -> None:
        await self._producer.stop()

    async def publish(self, topic: str, event: dict[str, Any]) -> None:
        """Keyed by tenant, so one tenant's events stay in order."""
        await self._producer.send_and_wait(topic, json.dumps(event).encode(), key=event["org_id"].encode())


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
