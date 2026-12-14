"""Jira block consumer — appends events to the log and updates BLOCKS_TICKET_OF (ADR-008).

The mapping from Avro record to interaction lives in
``pipelines.kafka.interactions`` and is shared with replay, so live consumption
and a replay from offset 0 apply identical logic.  Idempotency is a property of
the log: an event id is applied at most once.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from neo4j import AsyncDriver

from pipelines.kafka import topics
from pipelines.kafka.consumers.base import BaseTelemetryConsumer
from pipelines.kafka.interactions import interaction_from_record, record_interaction
from pipelines.kafka.serialization import JIRA_BLOCK_SCHEMA

if TYPE_CHECKING:
    from pipelines.kafka.registry import RegistrySerde

logger = logging.getLogger(__name__)


class JiraBlockConsumer(BaseTelemetryConsumer):
    def __init__(
        self, bootstrap_servers: str, driver: AsyncDriver, serde: RegistrySerde | None = None
    ) -> None:
        super().__init__(
            topic=topics.JIRA_TICKET_BLOCKED,
            group_id=topics.GROUP_JIRA_BLOCK,
            bootstrap_servers=bootstrap_servers,
            driver=driver,
            avro_schema=JIRA_BLOCK_SCHEMA,
            serde=serde,
        )

    async def process(self, record: dict) -> bool:
        interaction = interaction_from_record(topics.JIRA_TICKET_BLOCKED, record)
        if interaction is None:
            logger.debug("Skipping non-interaction event_id=%s", record.get("event_id"))
            return False
        return await record_interaction(self.driver, interaction)
