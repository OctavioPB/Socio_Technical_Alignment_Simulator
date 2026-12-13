"""ADR-008 — event-sourced graph: the interaction log, replay and projection rebuild.

Acceptance criterion: replaying the topics from offset 0 into an empty database
reproduces the live aggregates exactly.  Records go through real Avro bytes
(``serialize`` → ``deserialize``) so the decode path used by Kafka is covered too.
"""

from __future__ import annotations

import random

import pytest
from neo4j import AsyncDriver

from pipelines.kafka import topics
from pipelines.kafka.interactions import (
    EVENT_SOURCED_TYPES,
    interaction_from_record,
    rebuild_aggregates,
    record_contribution,
    record_interaction,
)
from pipelines.kafka.replay import TOPIC_SCHEMAS, replay_records
from pipelines.kafka.serialization import deserialize, serialize

pytestmark = pytest.mark.asyncio

ENGINEERS = ["ana", "bo", "cy", "dee"]
DAY_MS = 86_400_000
T0 = 1_767_225_600_000  # 2026-01-01T00:00:00Z


async def _seed_engineers(driver: AsyncDriver, ids: list[str] = ENGINEERS) -> None:
    async with driver.session() as session:
        for eid in ids:
            await session.run(
                "MERGE (e:Engineer {id: $id}) SET e.name = $id, e.skills = [],"
                " e.seniority = 'mid', e.team = 'core', e.org_id = 'org_log'",
                {"id": eid},
            )


def _pr(eid: str, reviewer: str, author: str, day: int, files: list[str] | None = None):
    return topics.PR_REVIEWED, {
        "event_id": eid,
        "reviewer_id": reviewer,
        "author_id": author,
        "repo": "acme/core",
        "pr_number": 1,
        "timestamp": T0 + day * DAY_MS,
        "files_changed": files or [],
    }


def _slack(eid: str, helper: str, asker: str, day: int, resolved: bool = True):
    return topics.SLACK_THREAD_RESOLVED, {
        "event_id": eid,
        "helper_id": helper,
        "asker_id": asker,
        "channel": "C1",
        "thread_ts": f"{day}.0",
        "resolved": resolved,
        "timestamp": T0 + day * DAY_MS,
    }


def _jira(eid: str, blocker: str, blocked: str, day: int, hours: float):
    return topics.JIRA_TICKET_BLOCKED, {
        "event_id": eid,
        "blocker_id": blocker,
        "blocked_id": blocked,
        "issue_key": f"CORE-{day}",
        "duration_hours": hours,
        "timestamp": T0 + day * DAY_MS,
    }


def _stream() -> list[tuple[str, dict]]:
    """A Kafka-like stream: duplicates, out-of-order timestamps, an unresolved thread."""
    events = [
        _pr("pr-1", "ana", "bo", 5, ["src/a.py"]),
        _pr("pr-2", "ana", "bo", 2),  # older than pr-1: valid_from must move back
        _pr("pr-1", "ana", "bo", 5),  # redelivery
        _pr("pr-3", "bo", "ana", 9),
        _slack("sl-1", "cy", "dee", 3),
        _slack("sl-2", "cy", "dee", 7, resolved=False),  # not an interaction
        _slack("sl-3", "cy", "dee", 1),
        _jira("ji-1", "dee", "ana", 4, 2.5),
        _jira("ji-2", "dee", "ana", 8, 0.75),
        _jira("ji-2", "dee", "ana", 8, 0.75),  # redelivery
    ]
    # Round-trip through Avro exactly like Kafka messages
    return [(t, deserialize(serialize(r, TOPIC_SCHEMAS[t]), TOPIC_SCHEMAS[t])) for t, r in events]


async def _aggregates(driver: AsyncDriver) -> list[dict]:
    async with driver.session() as session:
        result = await session.run(
            """
            MATCH (s:Engineer)-[r]->(t:Engineer) WHERE type(r) IN $types
            RETURN s.id AS s, t.id AS t, type(r) AS type, r.count AS count,
                   r.weight AS weight, r.baseline_count AS baseline,
                   toString(r.valid_from) AS valid_from,
                   toString(r.first_event_at) AS first, toString(r.last_event_at) AS last,
                   r.total_hours AS hours
            ORDER BY s, t, type
            """,
            {"types": sorted(EVENT_SOURCED_TYPES)},
        )
        return await result.data()


async def _wipe_log_and_projection(driver: AsyncDriver) -> None:
    async with driver.session() as session:
        await session.run("MATCH (n:ProcessedEvent) DETACH DELETE n")
        await session.run(
            "MATCH ()-[r]->() WHERE type(r) IN $types DELETE r",
            {"types": sorted(EVENT_SOURCED_TYPES)},
        )


class TestLiveProjection:
    async def test_aggregates_follow_the_events(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        agg = {(a["s"], a["t"], a["type"]): a for a in await _aggregates(neo4j_driver)}

        ab = agg[("ana", "bo", "REVIEWS_PR_OF")]
        assert ab["count"] == ab["weight"] == 2  # pr-1 once, pr-2
        assert ab["baseline"] == 0
        assert ab["valid_from"].startswith("2026-01-03")  # day 2, the older event
        assert ab["last"].startswith("2026-01-06")  # day 5

        assert agg[("cy", "dee", "RESOLVES_DOUBT_FOR")]["count"] == 2  # sl-2 unresolved
        assert agg[("dee", "ana", "BLOCKS_TICKET_OF")]["hours"] == pytest.approx(3.25)

    async def test_interactions_are_logged_with_both_times_and_tenant(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        async with neo4j_driver.session() as session:
            r = await session.run(
                "MATCH (i:Interaction) RETURN count(i) AS n,"
                " count(i.recorded_at) AS recorded, collect(DISTINCT i.org_id) AS orgs,"
                " [x IN collect(i) WHERE x.event_id = 'pr-1' | x.files_changed][0] AS files"
            )
            row = await r.single()
        assert row["n"] == 7  # 10 messages − 2 redeliveries − 1 unresolved
        assert row["recorded"] == 7
        assert row["orgs"] == ["org_log"]
        assert row["files"] == ["src/a.py"]


class TestReplay:
    async def test_replay_from_offset_zero_reproduces_live_aggregates(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        live = await _aggregates(neo4j_driver)

        await _wipe_log_and_projection(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        assert await _aggregates(neo4j_driver) == live

    async def test_order_does_not_matter(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        live = await _aggregates(neo4j_driver)

        await _wipe_log_and_projection(neo4j_driver)
        shuffled = _stream()
        random.Random(3).shuffle(shuffled)
        await replay_records(neo4j_driver, shuffled)
        replayed = await _aggregates(neo4j_driver)
        for a, b in zip(live, replayed, strict=True):
            assert {**a, "hours": None} == {**b, "hours": None}
            assert a["hours"] == pytest.approx(b["hours"]) if a["hours"] else b["hours"] is None

    async def test_rebuild_from_log_matches_live(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        await replay_records(neo4j_driver, _stream())
        live = await _aggregates(neo4j_driver)
        await rebuild_aggregates(neo4j_driver)
        rebuilt = await _aggregates(neo4j_driver)
        for a, b in zip(live, rebuilt, strict=True):
            assert {**a, "hours": None} == {**b, "hours": None}
            if a["hours"] is not None:
                assert b["hours"] == pytest.approx(a["hours"])


class TestLogBeforeEngineers:
    async def test_events_for_unknown_engineers_are_kept_and_linked_later(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        stats = await replay_records(neo4j_driver, [_pr("early", "ana", "bo", 1)])
        assert stats.logged_only == 1
        assert await _aggregates(neo4j_driver) == []

        await _seed_engineers(neo4j_driver)
        await rebuild_aggregates(neo4j_driver)
        agg = await _aggregates(neo4j_driver)
        assert [(a["s"], a["t"], a["count"]) for a in agg] == [("ana", "bo", 1)]


class TestLegacyBaseline:
    async def test_pre_log_history_is_kept_by_live_writes_and_rebuild(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        async with neo4j_driver.session() as session:  # an edge written before ADR-008
            await session.run(
                "MATCH (s:Engineer {id: 'ana'}), (t:Engineer {id: 'bo'})"
                " CREATE (s)-[:REVIEWS_PR_OF {weight: 5,"
                " first_event_at: datetime('2025-06-01T00:00:00Z'),"
                " last_event_at: datetime('2025-12-01T00:00:00Z')}]->(t)"
            )
        await replay_records(neo4j_driver, [_pr("new-1", "ana", "bo", 1)])
        (edge,) = await _aggregates(neo4j_driver)
        assert (edge["count"], edge["baseline"]) == (6, 5)
        assert edge["valid_from"].startswith("2025-06-01")

        await rebuild_aggregates(neo4j_driver)
        (rebuilt,) = await _aggregates(neo4j_driver)
        assert (rebuilt["count"], rebuilt["baseline"]) == (6, 5)
        assert rebuilt == edge


class TestContributions:
    async def test_push_is_logged_once_with_files(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_engineers(neo4j_driver)
        record = {
            "event_id": "github:commit:acme/core:abc",
            "author_id": "ana",
            "repo": "acme/core",
            "commit_sha": "abc",
            "files_changed": ["src/a.py", "README.md"],
            "timestamp": T0,
        }
        raw = serialize(record, TOPIC_SCHEMAS[topics.GITHUB_PUSH])
        decoded = deserialize(raw, TOPIC_SCHEMAS[topics.GITHUB_PUSH])
        assert await record_contribution(neo4j_driver, topics.GITHUB_PUSH, decoded) is True
        assert await record_contribution(neo4j_driver, topics.GITHUB_PUSH, decoded) is False
        async with neo4j_driver.session() as session:
            r = await session.run(
                "MATCH (c:Contribution) RETURN count(c) AS n, collect(c.org_id)[0] AS org,"
                " collect(c.files_changed)[0] AS files"
            )
            row = await r.single()
        assert (row["n"], row["org"]) == (1, "org_log")
        assert row["files"] == ["src/a.py", "README.md"]


class TestMappingUnit:
    def test_avro_datetime_timestamp_becomes_epoch_ms(self) -> None:
        topic, record = _stream()[0]
        assert not isinstance(record["timestamp"], int)  # fastavro decodes timestamp-millis
        ev = interaction_from_record(topic, record)
        assert ev is not None and ev.ts_ms == T0 + 5 * DAY_MS

    def test_unresolved_thread_is_not_an_interaction(self) -> None:
        topic, record = _slack("x", "cy", "dee", 1, resolved=False)
        assert interaction_from_record(topic, record) is None


async def test_record_interaction_rejects_duplicate(
    neo4j_driver: AsyncDriver, clean_db: None
) -> None:
    await _seed_engineers(neo4j_driver)
    ev = interaction_from_record(*_pr("dup", "ana", "bo", 1))
    assert ev is not None
    assert await record_interaction(neo4j_driver, ev) is True
    assert await record_interaction(neo4j_driver, ev) is False
