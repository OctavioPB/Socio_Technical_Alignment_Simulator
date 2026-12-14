"""Event-sourced collaboration graph (ADR-008).

Every telemetry event becomes an append-only ``:Interaction`` node — the source
of truth — and, in the same transaction, updates an aggregate relationship
between the two engineers, which is only a *projection* of the log.

Projection invariant, for every event-sourced relationship ``r`` of type T
between engineers s and t::

    r.count = r.baseline_count + |{ i : Interaction | i.type = T,
                                     i.source_id = s.id, i.target_id = t.id }|

``baseline_count`` is the part not backed by the log: history accumulated before
ADR-008 (moved there by migration 003) or synthetic seed data.  Because the
update is commutative (count +1, min/max of timestamps, sum of hours), replaying
the same events in any order — or rebuilding from the log — reproduces the live
aggregates.

Time is bitemporal:
    business time  ``Interaction.ts``           — when the collaboration happened
    system time    ``Interaction.recorded_at``  — when STAS learned about it
Relationships carry ``valid_from`` / ``valid_to`` (business) and ``recorded_at``.

Interaction nodes also carry the ``:ProcessedEvent`` label (``id`` = event id),
so idempotency is a property of the log itself: an event id is applied once,
and events recorded before ADR-008 (plain ``ProcessedEvent`` nodes) are still
recognised as duplicates.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from neo4j import AsyncDriver, AsyncManagedTransaction

from pipelines.kafka import topics

logger = logging.getLogger(__name__)

# Relationship types that are projections of the interaction log, by topic.
# Cypher cannot parameterise relationship types: queries are built only from
# this allowlist, never from event content.
TOPIC_RELATIONSHIP: dict[str, str] = {
    topics.PR_REVIEWED: "REVIEWS_PR_OF",
    topics.SLACK_THREAD_RESOLVED: "RESOLVES_DOUBT_FOR",
    topics.JIRA_TICKET_BLOCKED: "BLOCKS_TICKET_OF",
}
EVENT_SOURCED_TYPES: frozenset[str] = frozenset(TOPIC_RELATIONSHIP.values())

_SOURCE_SYSTEM = {
    topics.PR_REVIEWED: "github",
    topics.SLACK_THREAD_RESOLVED: "slack",
    topics.JIRA_TICKET_BLOCKED: "jira",
}


@dataclass(frozen=True)
class Interaction:
    """One directed collaboration event: ``source`` helped/reviewed/blocked ``target``."""

    event_id: str
    rel_type: str
    source_id: str
    target_id: str
    ts_ms: int
    topic: str
    system: str
    hours: float | None = None  # Jira block duration
    attrs: dict[str, Any] = field(default_factory=dict)  # scalar or list-of-string props

    def __post_init__(self) -> None:
        if self.rel_type not in EVENT_SOURCED_TYPES:
            raise ValueError(f"not an event-sourced relationship type: {self.rel_type}")


def epoch_ms(value: int | datetime) -> int:
    """Avro ``timestamp-millis`` decodes to an aware datetime; tests pass raw ints."""
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000)
    return int(value)


def interaction_from_record(topic: str, record: dict[str, Any]) -> Interaction | None:
    """Map a deserialised Avro record to an Interaction; None if it is not one.

    Shared by the live consumers and by replay, so both apply identical logic.
    """
    rel_type = TOPIC_RELATIONSHIP[topic]
    system = _SOURCE_SYSTEM[topic]
    common = {
        "event_id": record["event_id"],
        "ts_ms": epoch_ms(record["timestamp"]),
        "topic": topic,
    }
    if topic == topics.PR_REVIEWED:
        return Interaction(
            rel_type=rel_type,
            system=system,
            source_id=record["reviewer_id"],
            target_id=record["author_id"],
            attrs={
                "repo": record["repo"],
                "pr_number": record["pr_number"],
                "files_changed": list(record.get("files_changed") or []),
            },
            **common,
        )
    if topic == topics.SLACK_THREAD_RESOLVED:
        if not record["resolved"]:
            return None  # unresolved threads carry no knowledge flow
        return Interaction(
            rel_type=rel_type,
            system=system,
            source_id=record["helper_id"],
            target_id=record["asker_id"],
            attrs={"channel": record["channel"], "thread_ts": record["thread_ts"]},
            **common,
        )
    if topic == topics.JIRA_TICKET_BLOCKED:
        return Interaction(
            rel_type=rel_type,
            system=system,
            source_id=record["blocker_id"],
            target_id=record["blocked_id"],
            hours=float(record["duration_hours"]),
            attrs={"issue_key": record["issue_key"]},
            **common,
        )
    raise ValueError(f"no interaction mapping for topic {topic}")


# ── Write path ────────────────────────────────────────────────────────────────

# A relationship written before ADR-008 has no baseline_count.  Its accumulated
# history is moved into the baseline before the first logged event is added, so
# that history is never double counted.  Migration 003 does the same for all of
# them at once; this keeps consumers correct if they run before the migration.
ADOPT_LEGACY = """
FOREACH (_ IN CASE WHEN r.baseline_count IS NULL THEN [1] ELSE [] END |
    SET r.baseline_count = coalesce(r.count, r.weight, 0),
        r.baseline_hours = r.total_hours,
        r.baseline_valid_from = coalesce(r.valid_from, r.first_event_at),
        r.baseline_last_event_at = r.last_event_at,
        r.valid_from = coalesce(r.valid_from, r.first_event_at),
        r.origin = coalesce(r.origin, 'legacy')
)
"""

_RECORD_QUERY = """
OPTIONAL MATCH (seen:ProcessedEvent {{id: $event_id}})
WITH seen WHERE seen IS NULL
CREATE (i:Interaction:ProcessedEvent {{
    id: $event_id, event_id: $event_id, type: $rel_type,
    source: $system, topic: $topic,
    source_id: $source_id, target_id: $target_id,
    ts: datetime({{epochMillis: $ts_ms}}), recorded_at: datetime(),
    hours: $hours
}})
SET i += $attrs
WITH i
OPTIONAL MATCH (s:Engineer {{id: $source_id}})
OPTIONAL MATCH (t:Engineer {{id: $target_id}})
FOREACH (_ IN CASE WHEN s IS NOT NULL AND t IS NOT NULL THEN [1] ELSE [] END |
    MERGE (s)-[r:{rel_type}]->(t)
    ON CREATE SET r.baseline_count = 0, r.origin = 'events'
    {adopt_legacy}
    SET i.org_id = CASE WHEN s.org_id = t.org_id THEN s.org_id END
    SET r.count = coalesce(r.count, r.weight, 0) + 1,
        r.total_hours = CASE WHEN $hours IS NULL THEN r.total_hours
                             ELSE coalesce(r.total_hours, 0.0) + $hours END,
        r.valid_from = CASE WHEN r.valid_from IS NULL OR i.ts < r.valid_from
                            THEN i.ts ELSE r.valid_from END,
        r.first_event_at = CASE WHEN r.first_event_at IS NULL OR i.ts < r.first_event_at
                                THEN i.ts ELSE r.first_event_at END,
        r.last_event_at = CASE WHEN r.last_event_at IS NULL OR i.ts > r.last_event_at
                               THEN i.ts ELSE r.last_event_at END,
        r.recorded_at = i.recorded_at
    SET r.weight = r.count
)
RETURN s IS NOT NULL AND t IS NOT NULL AS linked
"""


async def _record_tx(tx: AsyncManagedTransaction, ev: Interaction) -> bool | None:
    # rel_type is validated against the allowlist in Interaction.__post_init__
    query = _RECORD_QUERY.format(rel_type=ev.rel_type, adopt_legacy=ADOPT_LEGACY)
    result = await tx.run(
        query,
        {
            "event_id": ev.event_id,
            "rel_type": ev.rel_type,
            "system": ev.system,
            "topic": ev.topic,
            "source_id": ev.source_id,
            "target_id": ev.target_id,
            "ts_ms": ev.ts_ms,
            "hours": ev.hours,
            "attrs": ev.attrs,
        },
    )
    row = await result.single()
    return None if row is None else bool(row["linked"])


async def record_interaction(driver: AsyncDriver, ev: Interaction) -> bool:
    """Append ``ev`` to the log and update its aggregate, atomically and idempotently.

    Returns True when the aggregate changed.  A duplicate event id returns False.
    An event whose engineers are not (yet) in the graph is still logged and returns
    False; ``rebuild_aggregates`` links it once the engineers exist.
    """
    async with driver.session() as session:
        linked = await session.execute_write(_record_tx, ev)
    if linked is None:
        logger.debug("Skipping duplicate event_id=%s", ev.event_id)
        return False
    if not linked:
        logger.warning(
            "Logged %s event %s but engineers are not in the graph: %s → %s",
            ev.rel_type,
            ev.event_id,
            ev.source_id,
            ev.target_id,
        )
    return linked


# ── Contributions (push events) ───────────────────────────────────────────────

_CONTRIBUTION_QUERY = """
OPTIONAL MATCH (seen:ProcessedEvent {id: $event_id})
WITH seen WHERE seen IS NULL
CREATE (c:Contribution:ProcessedEvent {
    id: $event_id, event_id: $event_id, source: 'github', topic: $topic,
    author_id: $author_id, repo: $repo, commit_sha: $commit_sha,
    files_changed: $files_changed,
    ts: datetime({epochMillis: $ts_ms}), recorded_at: datetime()
})
WITH c
OPTIONAL MATCH (a:Engineer {id: $author_id})
SET c.org_id = a.org_id
RETURN a IS NOT NULL AS linked
"""


async def record_contribution(driver: AsyncDriver, topic: str, record: dict[str, Any]) -> bool:
    """Append a push (commit → files) to the log.  Idempotent on event_id.

    Returns True when a new contribution of a known engineer was recorded.
    """

    async def _tx(tx: AsyncManagedTransaction) -> bool | None:
        result = await tx.run(
            _CONTRIBUTION_QUERY,
            {
                "event_id": record["event_id"],
                "topic": topic,
                "author_id": record["author_id"],
                "repo": record["repo"],
                "commit_sha": record["commit_sha"],
                "files_changed": list(record.get("files_changed") or []),
                "ts_ms": epoch_ms(record["timestamp"]),
            },
        )
        row = await result.single()
        return None if row is None else bool(row["linked"])

    async with driver.session() as session:
        linked = await session.execute_write(_tx)
    return bool(linked)


# ── Projection rebuild ────────────────────────────────────────────────────────

_RESET_QUERY = """
MATCH (:Engineer)-[r:{rel_type}]->(:Engineer)
{adopt_legacy}
SET r.count = coalesce(r.baseline_count, 0),
    r.weight = coalesce(r.baseline_count, 0),
    r.total_hours = CASE WHEN r.baseline_hours IS NULL THEN null ELSE r.baseline_hours END,
    r.valid_from = r.baseline_valid_from,
    r.first_event_at = r.baseline_valid_from,
    r.last_event_at = r.baseline_last_event_at
"""

_APPLY_QUERY = """
MATCH (i:Interaction {{type: $rel_type}})
MATCH (s:Engineer {{id: i.source_id}})
MATCH (t:Engineer {{id: i.target_id}})
SET i.org_id = CASE WHEN s.org_id = t.org_id THEN s.org_id END
WITH s, t, count(i) AS n, min(i.ts) AS first_ts, max(i.ts) AS last_ts,
     max(i.recorded_at) AS recorded_at,
     CASE WHEN count(i.hours) = 0 THEN null ELSE sum(i.hours) END AS hours
MERGE (s)-[r:{rel_type}]->(t)
ON CREATE SET r.baseline_count = 0, r.origin = 'events'
SET r.count = coalesce(r.count, 0) + n,
    r.total_hours = CASE WHEN hours IS NULL THEN r.total_hours
                         ELSE coalesce(r.total_hours, 0.0) + hours END,
    r.valid_from = CASE WHEN r.valid_from IS NULL OR first_ts < r.valid_from
                        THEN first_ts ELSE r.valid_from END,
    r.first_event_at = CASE WHEN r.first_event_at IS NULL OR first_ts < r.first_event_at
                            THEN first_ts ELSE r.first_event_at END,
    r.last_event_at = CASE WHEN r.last_event_at IS NULL OR last_ts > r.last_event_at
                           THEN last_ts ELSE r.last_event_at END,
    r.recorded_at = recorded_at
SET r.weight = r.count
"""

_DROP_EMPTY_QUERY = """
MATCH (:Engineer)-[r:{rel_type}]->(:Engineer)
WHERE r.count = 0 AND coalesce(r.baseline_count, 0) = 0
DELETE r
"""


async def rebuild_aggregates(driver: AsyncDriver) -> dict[str, int]:
    """Recompute every event-sourced relationship from the log (plus its baseline).

    Use after a replay, after engineers were added for already-logged events, or to
    repair a projection.  Returns the number of logged interactions per type.
    Hours are summed in the database's aggregation order, so ``total_hours`` can
    differ from the live value in the last floating-point digit.
    """
    counts: dict[str, int] = {}
    async with driver.session() as session:
        for rel_type in sorted(EVENT_SOURCED_TYPES):
            await session.run(_RESET_QUERY.format(rel_type=rel_type, adopt_legacy=ADOPT_LEGACY))
            await session.run(_APPLY_QUERY.format(rel_type=rel_type), {"rel_type": rel_type})
            await session.run(_DROP_EMPTY_QUERY.format(rel_type=rel_type))
            r = await session.run(
                "MATCH (i:Interaction {type: $t}) RETURN count(i) AS n", {"t": rel_type}
            )
            counts[rel_type] = (await r.single())["n"]
    return counts
