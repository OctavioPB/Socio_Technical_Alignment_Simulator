"""Rebuild the graph projection by replaying the Kafka event log (ADR-008).

The Kafka topics are the system of record.  Replaying them from offset 0 into an
empty database (engineers loaded, no interactions) reproduces the live aggregates:
the same mapping (``interaction_from_record``) and the same commutative update are
used as by the live consumers, and the interaction log deduplicates event ids.

Usage:
    python -m pipelines.kafka.replay                 # all topics, from offset 0
    python -m pipelines.kafka.replay --rebuild-only  # recompute from the Neo4j log

Replay reads each partition from the beginning up to the end offset observed at
start, so it terminates even while producers keep writing.  It uses no consumer
group and commits nothing, so live consumers are unaffected.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field

from neo4j import AsyncDriver, AsyncGraphDatabase

from pipelines.kafka import topics
from pipelines.kafka.interactions import (
    TOPIC_RELATIONSHIP,
    interaction_from_record,
    rebuild_aggregates,
    record_contribution,
    record_interaction,
)
from pipelines.kafka.registry import RegistrySerde, serde_from_env
from pipelines.kafka.serialization import (
    JIRA_BLOCK_SCHEMA,
    PR_REVIEW_SCHEMA,
    PUSH_SCHEMA,
    SLACK_THREAD_SCHEMA,
    deserialize,
)

logger = logging.getLogger(__name__)

TOPIC_SCHEMAS: dict[str, dict] = {
    topics.PR_REVIEWED: PR_REVIEW_SCHEMA,
    topics.SLACK_THREAD_RESOLVED: SLACK_THREAD_SCHEMA,
    topics.JIRA_TICKET_BLOCKED: JIRA_BLOCK_SCHEMA,
    topics.GITHUB_PUSH: PUSH_SCHEMA,
}


@dataclass
class ReplayStats:
    applied: int = 0  # changed an aggregate or recorded a contribution
    logged_only: int = 0  # logged, but engineers unknown (or not an interaction)
    duplicates_or_skipped: int = 0
    by_topic: dict[str, int] = field(default_factory=dict)


async def apply_record(driver: AsyncDriver, topic: str, record: dict) -> bool | None:
    """Apply one deserialised record exactly as the live consumer would.

    Returns True (aggregate changed), False (logged / duplicate) or None (skipped).
    """
    if topic == topics.GITHUB_PUSH:
        return await record_contribution(driver, topic, record)
    if topic not in TOPIC_RELATIONSHIP:
        raise ValueError(f"unknown topic {topic}")
    interaction = interaction_from_record(topic, record)
    if interaction is None:
        return None
    return await record_interaction(driver, interaction)


async def replay_records(
    driver: AsyncDriver, records: Iterable[tuple[str, dict]] | AsyncIterator[tuple[str, dict]]
) -> ReplayStats:
    """Apply ``(topic, record)`` pairs in order (Kafka offset order per partition)."""
    stats = ReplayStats()

    async def _apply(topic: str, record: dict) -> None:
        outcome = await apply_record(driver, topic, record)
        stats.by_topic[topic] = stats.by_topic.get(topic, 0) + 1
        if outcome is True:
            stats.applied += 1
        elif outcome is False:
            stats.logged_only += 1
        else:
            stats.duplicates_or_skipped += 1

    if hasattr(records, "__aiter__"):
        async for topic, record in records:  # type: ignore[union-attr]
            await _apply(topic, record)
    else:
        for topic, record in records:  # type: ignore[union-attr]
            await _apply(topic, record)
    return stats


async def read_topics_from_beginning(
    bootstrap_servers: str, topic_names: Iterable[str], serde: RegistrySerde | None = None
) -> AsyncIterator[tuple[str, dict]]:
    """Yield every retained record of ``topic_names``, per partition in offset order.

    With ``serde`` (ADR-011) framed messages are decoded by their registry schema id;
    unframed ones (and every message without ``serde``) use the embedded schemas.
    """
    from aiokafka import AIOKafkaConsumer, TopicPartition

    consumer = AIOKafkaConsumer(
        bootstrap_servers=bootstrap_servers,
        enable_auto_commit=False,
        group_id=None,
    )
    await consumer.start()
    try:
        partitions = [
            TopicPartition(t, p)
            for t in topic_names
            for p in sorted(consumer.partitions_for_topic(t) or [])
        ]
        if not partitions:
            return
        consumer.assign(partitions)
        await consumer.seek_to_beginning(*partitions)
        end = await consumer.end_offsets(partitions)
        remaining = {tp for tp in partitions if end[tp] > 0}
        while remaining:
            batch = await consumer.getmany(*remaining, timeout_ms=1000)
            for tp, messages in batch.items():
                for msg in messages:
                    if msg.offset >= end[tp]:
                        remaining.discard(tp)
                        break
                    reader = TOPIC_SCHEMAS[tp.topic]
                    record = (
                        await serde.decode(msg.value, reader)
                        if serde is not None
                        else deserialize(msg.value, reader)
                    )
                    yield tp.topic, record
                    if msg.offset + 1 >= end[tp]:
                        remaining.discard(tp)
    finally:
        await consumer.stop()


async def _main(rebuild_only: bool) -> None:
    driver = AsyncGraphDatabase.driver(
        os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
        auth=(
            os.environ.get("NEO4J_USER", "neo4j"),
            os.environ.get("NEO4J_PASSWORD", "changeme_dev"),
        ),
    )
    serde = serde_from_env()
    try:
        if not rebuild_only:
            stats = await replay_records(
                driver,
                read_topics_from_beginning(
                    os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092"),
                    TOPIC_SCHEMAS,
                    serde,
                ),
            )
            logger.info("Replay done: %s", stats)
        counts = await rebuild_aggregates(driver)
        logger.info("Projection rebuilt from the log: %s", counts)
    finally:
        await driver.close()
        if serde is not None:
            await serde.client.aclose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--rebuild-only",
        action="store_true",
        help="skip Kafka; recompute the aggregates from the interaction log in Neo4j",
    )
    asyncio.run(_main(parser.parse_args().rebuild_only))
