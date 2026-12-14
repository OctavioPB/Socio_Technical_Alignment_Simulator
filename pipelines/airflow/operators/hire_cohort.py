"""HireCohortOperator — observed ramp-up of new hires (ADR-008 §4).

For every engineer hired in the last year, records:

* weekly interaction counts since ``hired_at`` (completed weeks only), and
* weighted closeness centrality at +30, +60, +90, +180 and +365 days, computed on
  the team graph *as it was* at each milestone, from the append-only
  ``:Interaction`` log.

These are the observations that time-to-value calibration and backtesting
(ADR-019) compare predictions against. When the hire was simulated before
joining, ``Engineer.predicted_result_id`` is copied onto the cohort record so the
prediction and the outcome can be joined.

Graph model written (all MERGEd, so reruns are idempotent):

    (:HireCohort {org_id, engineer_id})-[:OBSERVED_AT]->
        (:HireCohortObservation {org_id, engineer_id, milestone_days})

Milestone graph semantics:

* members: the hire's team at the milestone (``hired_at <= T < left_at``; engineers
  without dates count as always employed). Team moves are not versioned.
* edges: the ADR-009 affinity graph at T. Each logged interaction between members
  with ``ts <= T`` contributes ``c_type · exp(−(T − ts)/τ)`` (τ = 90 days; review
  and help 1, pair 2; BLOCKS_TICKET_OF is a dependency and contributes nothing),
  summed over both directions. Decay puts veterans' old history and the hire's
  first weeks on the same footing without a hard window. Pre-ADR-008 baselines
  have no timestamps and are not included.
* metric: Wasserman-Faust closeness with ADR-006 lengths
  ``d = (w_ref / min(w, w_ref)) ** alpha``, ``w_ref`` the strongest edge of the
  milestone graph. Kept self-contained (the Airflow image has no ``simulation``
  package); ``tests/airflow/test_hire_cohort.py`` checks it equals
  ``simulation.metrics``.

The cohort is personal data about employees: ADR-016 (pseudonymisation,
retention) and ADR-017 (worker information) apply.
"""

from __future__ import annotations

import heapq
import os
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

try:
    from airflow.models import BaseOperator  # type: ignore[import]

    _BASE: type = BaseOperator
except ImportError:
    _BASE = object  # tests outside the Airflow container use this fallback

MILESTONES_DAYS = (30, 60, 90, 180, 365)
DEFAULT_ALPHA = 0.5
DEFAULT_TAU_DAYS = 90.0
# ADR-009 affinity coefficients by relationship type (mirrors simulation.multiplex)
AFFINITY_COEFFICIENTS: dict[str, float] = {
    "REVIEWS_PR_OF": 1.0,
    "RESOLVES_DOUBT_FOR": 1.0,
    "PAIR_PROGRAMS_WITH": 2.0,
}
WEEKS_TRACKED = 52
# A hire stays in the cohort a little past +365 d, so a weekly run never skips
# the last milestone.
COHORT_LOOKBACK = timedelta(days=365 + 14)
METRIC_VERSION = "closeness-wf-adr006-affinity-decay-adr009-v2"


# ── Pure metric (mirrors simulation.metrics) ──────────────────────────────────


def edge_distance(weight: float, w_ref: float, alpha: float = DEFAULT_ALPHA) -> float:
    """ADR-006 length of an edge with collaboration strength ``weight`` (≥ 1)."""
    if weight <= 0:
        raise ValueError("edge weight must be positive")
    return float((w_ref / min(weight, w_ref)) ** alpha)


def undirected_weights(edges: Iterable[tuple[str, str, float]]) -> dict[frozenset, float]:
    """Sum directed (source, target, weight) triples into undirected pair weights."""
    pairs: dict[frozenset, float] = defaultdict(float)
    for s, t, w in edges:
        if s != t and w > 0:
            pairs[frozenset((s, t))] += float(w)
    return dict(pairs)


def weighted_closeness(
    nodes: Iterable[str],
    edges: Iterable[tuple[str, str, float]],
    v: str,
    alpha: float = DEFAULT_ALPHA,
    w_ref: float | None = None,
) -> float:
    """Wasserman-Faust closeness of ``v`` with ADR-006 edge lengths, in [0, 1].

    ``w_ref`` defaults to the strongest edge. Isolated or unknown nodes score 0.
    """
    node_set = set(nodes)
    if v not in node_set or len(node_set) <= 1:
        return 0.0
    pairs = {p: w for p, w in undirected_weights(edges).items() if p <= node_set}
    if not pairs:
        return 0.0
    ref = w_ref if w_ref is not None else max(pairs.values())

    adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for pair, w in pairs.items():
        a, b = tuple(pair)
        d = edge_distance(w, ref, alpha)
        adj[a].append((b, d))
        adj[b].append((a, d))

    dist = {v: 0.0}
    heap = [(0.0, v)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, float("inf")):
            continue
        for nb, length in adj[u]:
            nd = d + length
            if nd < dist.get(nb, float("inf")):
                dist[nb] = nd
                heapq.heappush(heap, (nd, nb))

    reachable = [d for u, d in dist.items() if u != v]
    total = sum(reachable)
    if not reachable or total <= 0:
        return 0.0
    r = len(reachable)
    return (r / (len(node_set) - 1)) * (r / total)


# ── Pure cohort logic ─────────────────────────────────────────────────────────


def due_milestones(
    hired_at: datetime, now: datetime, milestones: Iterable[int] = MILESTONES_DAYS
) -> list[tuple[int, datetime]]:
    """Milestones (days, as-of time) already reached at ``now``."""
    return [
        (days, hired_at + timedelta(days=days))
        for days in milestones
        if hired_at + timedelta(days=days) <= now
    ]


def weekly_counts(
    hired_at: datetime,
    timestamps: Iterable[datetime],
    now: datetime,
    weeks: int = WEEKS_TRACKED,
) -> list[int]:
    """Interactions per completed week since ``hired_at`` (week 0 first)."""
    completed = min(weeks, max(0, int((now - hired_at) / timedelta(weeks=1))))
    counts = [0] * completed
    for ts in timestamps:
        index = int((ts - hired_at) / timedelta(weeks=1))
        if ts >= hired_at and 0 <= index < completed:
            counts[index] += 1
    return counts


@dataclass(frozen=True)
class MilestoneObservation:
    milestone_days: int
    as_of: datetime
    closeness: float
    degree: int
    hire_interactions: int
    team_size: int
    team_edges: int
    w_ref: float


def observe_milestone(
    engineer_id: str,
    milestone_days: int,
    as_of: datetime,
    members: list[str],
    edges: list[tuple[str, str, float]],
    alpha: float = DEFAULT_ALPHA,
    hire_interactions: int = 0,
) -> MilestoneObservation:
    """Metrics of ``engineer_id`` in the milestone graph (``members`` + ``edges``).

    ``edges`` carry affinity strengths; ``hire_interactions`` is the raw count of
    the hire's affinity interactions up to the milestone.
    """
    member_set = set(members)
    pairs = {p: w for p, w in undirected_weights(edges).items() if p <= member_set}
    w_ref = max(pairs.values()) if pairs else 1.0
    return MilestoneObservation(
        milestone_days=milestone_days,
        as_of=as_of,
        closeness=round(weighted_closeness(members, edges, engineer_id, alpha), 6),
        degree=sum(1 for p in pairs if engineer_id in p),
        hire_interactions=int(hire_interactions),
        team_size=len(member_set),
        team_edges=len(pairs),
        w_ref=float(w_ref),
    )


# ── Cypher ────────────────────────────────────────────────────────────────────

_COHORT_QUERY = """
MATCH (e:Engineer)
WHERE e.hired_at IS NOT NULL AND e.org_id IS NOT NULL
  AND e.hired_at <= $now AND e.hired_at > $since
RETURN e.org_id AS org_id, e.id AS engineer_id, e.team AS team,
       e.hired_at AS hired_at, e.left_at AS left_at,
       e.predicted_result_id AS predicted_result_id
ORDER BY org_id, engineer_id
"""

_MEMBERS_QUERY = """
MATCH (e:Engineer {org_id: $org_id, team: $team})
WHERE (e.hired_at IS NULL OR e.hired_at <= $as_of)
  AND (e.left_at IS NULL OR e.left_at > $as_of)
RETURN e.id AS id
ORDER BY id
"""

_EDGES_QUERY = """
MATCH (i:Interaction {org_id: $org_id})
WHERE i.ts <= $as_of AND i.type IN keys($coef)
  AND i.source_id IN $ids AND i.target_id IN $ids
WITH i, duration.inSeconds(i.ts, $as_of).seconds AS age
RETURN i.source_id AS source, i.target_id AS target, count(*) AS n,
       sum($coef[i.type] * exp(-toFloat(age) / ($tau_days * 86400.0))) AS strength
"""

_HIRE_EVENTS_QUERY = """
MATCH (i:Interaction {org_id: $org_id})
WHERE (i.source_id = $engineer_id OR i.target_id = $engineer_id)
  AND i.type IN keys($coef)
  AND i.ts >= $hired_at AND i.ts < $until
RETURN i.ts AS ts
"""

_WRITE_QUERY = """
MERGE (c:HireCohort {org_id: $org_id, engineer_id: $engineer_id})
SET c.team = $team,
    c.hired_at = $hired_at,
    c.left_at = $left_at,
    c.predicted_result_id = $predicted_result_id,
    c.weekly_interactions = $weekly,
    c.weeks_observed = size($weekly),
    c.tau_days = $tau_days,
    c.alpha = $alpha,
    c.metric_version = $metric_version,
    c.updated_at = $computed_at
WITH c
UNWIND $observations AS o
MERGE (obs:HireCohortObservation {
    org_id: $org_id, engineer_id: $engineer_id, milestone_days: o.milestone_days})
SET obs.as_of = o.as_of,
    obs.closeness = o.closeness,
    obs.degree = o.degree,
    obs.hire_interactions = o.hire_interactions,
    obs.team_size = o.team_size,
    obs.team_edges = o.team_edges,
    obs.w_ref = o.w_ref,
    obs.employed = o.employed,
    obs.tau_days = $tau_days,
    obs.alpha = $alpha,
    obs.metric_version = $metric_version,
    obs.predicted_result_id = $predicted_result_id,
    obs.computed_at = $computed_at
MERGE (c)-[:OBSERVED_AT]->(obs)
"""


def _to_native(value: Any) -> datetime | None:
    """neo4j.time.DateTime → aware datetime.datetime."""
    if value is None:
        return None
    if hasattr(value, "to_native"):
        value = value.to_native()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


# ── Operator ──────────────────────────────────────────────────────────────────


class HireCohortOperator(_BASE):  # type: ignore[misc]
    """Airflow operator — record ramp-up observations for recent hires."""

    ui_color = "#00695c"

    def __init__(
        self,
        task_id: str,
        tau_days: float = DEFAULT_TAU_DAYS,
        alpha: float = DEFAULT_ALPHA,
        neo4j_uri: str | None = None,
        neo4j_user: str | None = None,
        neo4j_password: str | None = None,
        **kwargs: Any,
    ) -> None:
        if _BASE is not object:
            super().__init__(task_id=task_id, **kwargs)
        else:
            self.task_id = task_id
        if tau_days <= 0:
            raise ValueError("tau_days must be > 0")
        self.tau_days = float(tau_days)
        self.alpha = alpha
        self._neo4j_uri = neo4j_uri
        self._neo4j_user = neo4j_user
        self._neo4j_password = neo4j_password

    def _get_driver(self) -> Any:
        from neo4j import GraphDatabase  # type: ignore[import]

        return GraphDatabase.driver(
            self._neo4j_uri or os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
            auth=(
                self._neo4j_user or os.environ.get("NEO4J_USER", "neo4j"),
                self._neo4j_password or os.environ.get("NEO4J_PASSWORD", "changeme_dev"),
            ),
        )

    def _info(self, msg: str, *args: object) -> None:
        try:
            self.log.info(msg, *args)  # type: ignore[attr-defined]
        except AttributeError:
            print(msg % args if args else msg)

    def execute(self, context: Any) -> dict:  # noqa: ARG002
        driver = self._get_driver()
        try:
            return self.record(driver)
        finally:
            driver.close()

    # ── Core logic (testable with a plain sync driver) ────────────────────────

    def record(self, driver: Any, now: datetime | None = None) -> dict:
        """Recompute and MERGE every recent hire's cohort record; return a summary."""
        now = now or datetime.now(tz=UTC)
        hires = observations = 0
        with driver.session() as session:
            cohort = session.run(
                _COHORT_QUERY, {"now": now, "since": now - COHORT_LOOKBACK}
            ).data()
            for hire in cohort:
                observations += self._record_hire(session, hire, now)
                hires += 1
        self._info("Hire cohort: %d hires, %d milestone observations", hires, observations)
        return {"hires": hires, "observations": observations, "computed_at": now.isoformat()}

    def _record_hire(self, session: Any, hire: dict, now: datetime) -> int:
        org_id, engineer_id = hire["org_id"], hire["engineer_id"]
        hired_at = _to_native(hire["hired_at"])
        left_at = _to_native(hire["left_at"])
        assert hired_at is not None

        until = min(now, hired_at + timedelta(weeks=WEEKS_TRACKED))
        stamps = [
            _to_native(r["ts"])
            for r in session.run(
                _HIRE_EVENTS_QUERY,
                {
                    "org_id": org_id,
                    "engineer_id": engineer_id,
                    "hired_at": hired_at,
                    "until": until,
                    "coef": AFFINITY_COEFFICIENTS,
                },
            )
        ]
        weekly = weekly_counts(hired_at, [s for s in stamps if s is not None], now)

        rows = []
        for days, as_of in due_milestones(hired_at, now):
            members = [
                r["id"]
                for r in session.run(
                    _MEMBERS_QUERY, {"org_id": org_id, "team": hire["team"], "as_of": as_of}
                )
            ]
            records = session.run(
                _EDGES_QUERY,
                {
                    "org_id": org_id,
                    "as_of": as_of,
                    "tau_days": self.tau_days,
                    "coef": AFFINITY_COEFFICIENTS,
                    "ids": members,
                },
            ).data()
            edges = [(r["source"], r["target"], float(r["strength"])) for r in records]
            own = sum(int(r["n"]) for r in records if engineer_id in (r["source"], r["target"]))
            obs = observe_milestone(
                engineer_id, days, as_of, members, edges, self.alpha, hire_interactions=own
            )
            rows.append(
                {
                    "milestone_days": obs.milestone_days,
                    "as_of": obs.as_of,
                    "closeness": obs.closeness,
                    "degree": obs.degree,
                    "hire_interactions": obs.hire_interactions,
                    "team_size": obs.team_size,
                    "team_edges": obs.team_edges,
                    "w_ref": obs.w_ref,
                    "employed": engineer_id in members,
                }
            )

        session.run(
            _WRITE_QUERY,
            {
                "org_id": org_id,
                "engineer_id": engineer_id,
                "team": hire["team"],
                "hired_at": hired_at,
                "left_at": left_at,
                "predicted_result_id": hire["predicted_result_id"],
                "weekly": weekly,
                "tau_days": self.tau_days,
                "alpha": self.alpha,
                "metric_version": METRIC_VERSION,
                "computed_at": now,
                "observations": rows,
            },
        ).consume()
        return len(rows)
