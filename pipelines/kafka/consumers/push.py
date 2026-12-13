"""Push consumer — appends commits (author → files) to the log as :Contribution (ADR-008).

Feeds the truck factor and socio-technical congruence metrics of ADR-010.
Idempotency is shared with the interaction log (``:ProcessedEvent`` label).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from neo4j import AsyncDriver

from pipelines.kafka import topics
from pipelines.kafka.consumers.base import BaseTelemetryConsumer
from pipelines.kafka.interactions import record_contribution
from pipelines.kafka.serialization import PUSH_SCHEMA

if TYPE_CHECKING:
    from pipelines.kafka.registry import RegistrySerde


class PushConsumer(BaseTelemetryConsumer):
    def __init__(
        self, bootstrap_servers: str, driver: AsyncDriver, serde: RegistrySerde | None = None
    ) -> None:
        super().__init__(
            topic=topics.GITHUB_PUSH,
            group_id=topics.GROUP_PUSH,
            bootstrap_servers=bootstrap_servers,
            driver=driver,
            avro_schema=PUSH_SCHEMA,
            serde=serde,
        )

    async def process(self, record: dict) -> bool:
        return await record_contribution(self.driver, topics.GITHUB_PUSH, record)
