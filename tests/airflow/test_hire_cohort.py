"""ADR-008 §4: new-hire cohort tracking (stas_hire_cohort)."""

from __future__ import annotations

import os
import random
import uuid
from datetime import UTC, datetime, timedelta

import networkx as nx
import pytest
from hire_cohort import (
    MILESTONES_DAYS,
    HireCohortOperator,
    due_milestones,
    observe_milestone,
    weekly_counts,
    weighted_closeness,
)

from simulation import metrics

HIRED = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


# ── Metric equivalence with the simulation reference ─────────────────────────


def _reference(nodes, edges, v, alpha):
    G = nx.Graph()
    G.add_nodes_from(nodes)
    for s, t, w in edges:
        if s == t:
            continue
        if G.has_edge(s, t):
            G[s][t]["weight"] += w
        else:
            G.add_edge(s, t, weight=w)
    if G.number_of_edges() == 0:
        return 0.0
    H = metrics.with_distances(G, alpha=alpha)
    return metrics.closeness_centrality(H, v, distance=metrics.DISTANCE_ATTR)


@pytest.mark.parametrize("seed", range(25))
@pytest.mark.parametrize("alpha", [0.0, 0.5, 1.0])
def test_weighted_closeness_matches_simulation_metrics(seed: int, alpha: float) -> None:
    rng = random.Random(seed)
    nodes = [f"e{i}" for i in range(rng.randint(2, 12))]
    edges = [
        (rng.choice(nodes), rng.choice(nodes), float(rng.randint(1, 20)))
        for _ in range(rng.randint(0, 30))
    ]
    for v in nodes:
        assert weighted_closeness(nodes, edges, v, alpha) == pytest.approx(
            _reference(nodes, edges, v, alpha), rel=1e-12, abs=1e-12
        )


def test_default_alpha_matches_adr006() -> None:
    assert metrics.DEFAULT_ALPHA == 0.5


def test_isolated_and_unknown_nodes_score_zero() -> None:
    nodes = ["a", "b", "c"]
    edges = [("a", "b", 3.0)]
    assert weighted_closeness(nodes, edges, "c") == 0.0
    assert weighted_closeness(nodes, edges, "zz") == 0.0
    assert weighted_closeness(["a"], [], "a") == 0.0


def test_edges_to_non_members_are_ignored() -> None:
    assert weighted_closeness(["a", "b"], [("a", "b", 1.0), ("a", "x", 50.0)], "a") == 1.0


# ── Milestones and weekly counts ─────────────────────────────────────────────


def test_due_milestones_only_past_ones() -> None:
    now = HIRED + timedelta(days=95)
    assert [d for d, _ in due_milestones(HIRED, now)] == [30, 60, 90]
    assert due_milestones(HIRED, now)[0][1] == HIRED + timedelta(days=30)
    assert [d for d, _ in due_milestones(HIRED, HIRED + timedelta(days=400))] == list(
        MILESTONES_DAYS
    )


def test_weekly_counts_buckets_completed_weeks() -> None:
    now = HIRED + timedelta(days=22)  # three completed weeks
    stamps = [
        HIRED - timedelta(days=1),  # before hire: ignored
        HIRED + timedelta(hours=1),
        HIRED + timedelta(days=6, hours=23),
        HIRED + timedelta(days=15),
        HIRED + timedelta(days=21, hours=12),  # week 3 is not complete
    ]
    assert weekly_counts(HIRED, stamps, now) == [2, 0, 1]


def test_weekly_counts_capped_at_52_weeks() -> None:
    assert len(weekly_counts(HIRED, [], HIRED + timedelta(days=500))) == 52
    assert weekly_counts(HIRED, [], HIRED) == []


def test_observe_milestone_counts() -> None:
    obs = observe_milestone(
        "new",
        30,
        HIRED + timedelta(days=30),
        ["a", "b", "new"],
        [("new", "a", 2.0), ("a", "new", 1.0), ("a", "b", 6.0)],
        hire_interactions=3,
    )
    assert obs.degree == 1
    assert obs.hire_interactions == 3
    assert obs.team_size == 3 and obs.team_edges == 2
    assert obs.w_ref == 6.0
    assert obs.closeness == pytest.approx(
        _reference(["a", "b", "new"], [("new", "a", 3.0), ("a", "b", 6.0)], "new", 0.5),
        abs=1e-6,
    )


def test_tau_must_be_positive() -> None:
    with pytest.raises(ValueError):
        HireCohortOperator(task_id="cohort", tau_days=0)


# ── Integration with Neo4j ────────────────────────────────────────────────────


@pytest.fixture
def driver():
    uri = os.environ.get("NEO4J_URI")
    if not uri:
        pytest.skip("NEO4J_URI not set")
    from neo4j import GraphDatabase

    drv = GraphDatabase.driver(
        uri,
        auth=(
            os.environ.get("NEO4J_USER", "neo4j"),
            os.environ.get("NEO4J_PASSWORD", "testpassword"),
        ),
    )
    yield drv
    drv.close()


@pytest.fixture
def org(driver):
    org_id = f"org_cohort_{uuid.uuid4().hex[:8]}"
    yield org_id
    with driver.session() as s:
        s.run("MATCH (n {org_id: $org}) DETACH DELETE n", {"org": org_id}).consume()


def _seed(driver, org: str) -> None:
    def ev(src: str, tgt: str, when: datetime) -> dict:
        return {"id": f"{org}:{uuid.uuid4().hex}", "s": src, "t": tgt, "ts": when}

    events = []
    # Veterans collaborate steadily before and after the hire
    for k in range(40):
        when = HIRED - timedelta(days=60) + timedelta(days=4 * k)
        events.append(ev("vet-a", "vet-b", when))
        events.append(ev("vet-b", "vet-c", when + timedelta(hours=1)))
    # The new hire ramps up with vet-a, then vet-b
    for k in range(10):
        events.append(ev("new", "vet-a", HIRED + timedelta(days=2 + 2 * k)))
    for k in range(10):
        events.append(ev("vet-b", "new", HIRED + timedelta(days=35 + 2 * k)))
    # Another org's identical ids must not leak in
    with driver.session() as s:
        s.run(
            """
            UNWIND $engs AS e
            CREATE (:Engineer {id: e.id, org_id: $org, team: 'platform',
                               hired_at: e.hired_at, predicted_result_id: e.pred})
            """,
            {
                "org": org,
                "engs": [
                    {"id": "vet-a", "hired_at": None, "pred": None},
                    {"id": "vet-b", "hired_at": None, "pred": None},
                    {"id": "vet-c", "hired_at": None, "pred": None},
                    {"id": "new", "hired_at": HIRED, "pred": "res-123"},
                ],
            },
        ).consume()
        s.run(
            """
            UNWIND $events AS ev
            CREATE (:Interaction:ProcessedEvent {
                id: ev.id, org_id: $org, type: 'REVIEWS_PR_OF',
                source_id: ev.s, target_id: ev.t, ts: ev.ts, recorded_at: datetime()})
            """,
            {"org": org, "events": events},
        ).consume()


def _observations(driver, org: str) -> dict[int, dict]:
    with driver.session() as s:
        rows = s.run(
            """
            MATCH (c:HireCohort {org_id: $org, engineer_id: 'new'})
                  -[:OBSERVED_AT]->(o:HireCohortObservation)
            RETURN o.milestone_days AS days, o {.*} AS o
            """,
            {"org": org},
        ).data()
    return {r["days"]: r["o"] for r in rows}


def test_operator_records_cohort(driver, org) -> None:
    _seed(driver, org)
    now = HIRED + timedelta(days=100)
    summary = HireCohortOperator(task_id="cohort").record(driver, now=now)
    assert summary["observations"] >= 3

    obs = _observations(driver, org)
    assert sorted(obs) == [30, 60, 90]
    # At +30 the hire only knows vet-a; by +60 they also work with vet-b
    assert obs[30]["degree"] == 1 and obs[60]["degree"] == 2
    assert obs[60]["closeness"] > obs[30]["closeness"] > 0
    assert obs[30]["hire_interactions"] == 10
    assert obs[30]["team_size"] == 4
    assert all(o["predicted_result_id"] == "res-123" for o in obs.values())
    assert all(o["employed"] for o in obs.values())

    with driver.session() as s:
        cohort = s.run(
            "MATCH (c:HireCohort {org_id: $org}) RETURN c {.*} AS c", {"org": org}
        ).single()["c"]
    assert cohort["predicted_result_id"] == "res-123"
    assert cohort["weeks_observed"] == 14
    assert sum(cohort["weekly_interactions"]) == 20
    assert cohort["weekly_interactions"][0] == 3


def test_operator_is_idempotent(driver, org) -> None:
    _seed(driver, org)
    now = HIRED + timedelta(days=100)
    op = HireCohortOperator(task_id="cohort")
    op.record(driver, now=now)
    first = _observations(driver, org)
    op.record(driver, now=now)
    second = _observations(driver, org)
    assert first == second
    with driver.session() as s:
        n = s.run(
            "MATCH (o:HireCohortObservation {org_id: $org}) RETURN count(o) AS n", {"org": org}
        ).single()["n"]
    assert n == 3


def test_departed_hire_scores_zero_after_leaving(driver, org) -> None:
    _seed(driver, org)
    with driver.session() as s:
        s.run(
            "MATCH (e:Engineer {org_id: $org, id: 'new'}) SET e.left_at = $left",
            {"org": org, "left": HIRED + timedelta(days=45)},
        ).consume()
    HireCohortOperator(task_id="cohort").record(driver, now=HIRED + timedelta(days=100))
    obs = _observations(driver, org)
    assert obs[30]["employed"] is True
    assert obs[60]["employed"] is False and obs[60]["closeness"] == 0.0


def test_blocks_do_not_change_cohort_closeness(driver, org) -> None:
    _seed(driver, org)
    now = HIRED + timedelta(days=100)
    op = HireCohortOperator(task_id="cohort")
    op.record(driver, now=now)
    before = _observations(driver, org)
    with driver.session() as s:
        s.run(
            """
            UNWIND range(1, 15) AS k
            CREATE (:Interaction:ProcessedEvent {
                id: $org + ':block:' + toString(k), org_id: $org, type: 'BLOCKS_TICKET_OF',
                source_id: 'vet-c', target_id: 'new',
                ts: $hired + duration({days: k}), recorded_at: datetime()})
            """,
            {"org": org, "hired": HIRED},
        ).consume()
    op.record(driver, now=now)
    after = _observations(driver, org)
    for days in before:
        assert after[days]["closeness"] == before[days]["closeness"]
        assert after[days]["degree"] == before[days]["degree"]
        assert after[days]["hire_interactions"] == before[days]["hire_interactions"]


def test_old_ties_fade(driver, org) -> None:
    _seed(driver, org)
    HireCohortOperator(task_id="cohort").record(driver, now=HIRED + timedelta(days=370))
    obs = _observations(driver, org)
    assert sorted(obs) == [30, 60, 90, 180, 365]
    # All interactions stop by day ~96: ties persist but fade at every later milestone
    assert obs[365]["degree"] == 2
    assert obs[365]["w_ref"] < obs[180]["w_ref"] < obs[90]["w_ref"]


def test_old_hires_leave_the_cohort(driver, org) -> None:
    _seed(driver, org)
    HireCohortOperator(task_id="cohort").record(driver, now=HIRED + timedelta(days=500))
    with driver.session() as s:
        n = s.run(
            "MATCH (c:HireCohort {org_id: $org}) RETURN count(c) AS n", {"org": org}
        ).single()["n"]
    assert n == 0
