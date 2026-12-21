"""Tests for the Monte Carlo engine (simulation/monte_carlo.py).

Verifies:
  - Determinism: same seed + input → identical SimulationResult
  - Correctness invariants: C_C ∈ [0,1], CI ordering, ttv > 0
  - Performance baseline: 1 000 iterations on 50-node graph < 2 s
  - Skill gap coverage logic
"""

from __future__ import annotations

import os
import time
from datetime import datetime

import pytest

from apps.api.models.graph_models import (
    CandidateInsert,
    EngineerNode,
    GraphEdge,
    GraphSnapshot,
)
from simulation.monte_carlo import SimulationEngine

_engine = SimulationEngine()

# ── Fixtures ──────────────────────────────────────────────────────────────────


def _make_snapshot(
    n_engineers: int = 10,
    edge_density: float = 0.4,
    seed: int = 0,
) -> GraphSnapshot:
    import numpy as np

    rng = np.random.default_rng(seed)
    skills_pool = ["python", "go", "kafka", "neo4j", "react", "typescript", "docker"]

    nodes = [
        EngineerNode(
            id=f"eng_{i:03d}",
            name=f"Engineer {i}",
            skills=list(rng.choice(skills_pool, size=3, replace=False)),
            seniority="mid",
            team="platform",
        )
        for i in range(n_engineers)
    ]

    edges: list[GraphEdge] = []
    for i in range(n_engineers):
        for j in range(i + 1, n_engineers):
            if rng.random() < edge_density:
                edges.append(
                    GraphEdge(
                        source_id=nodes[i].id,
                        target_id=nodes[j].id,
                        relationship="REVIEWS_PR_OF",
                        weight=float(rng.integers(1, 10)),
                    )
                )

    return GraphSnapshot(
        team_id="platform",
        snapshot_id="test-snapshot-001",
        captured_at=datetime(2026, 1, 1),
        nodes=nodes,
        edges=edges,
    )


def _make_candidate(skills: list[str] | None = None) -> CandidateInsert:
    return CandidateInsert(
        id="cand_test_001",
        name="Test Candidate",
        skills=skills or ["python", "kafka", "docker"],
        team_id="platform",
    )


# ── Determinism ───────────────────────────────────────────────────────────────


class TestDeterminism:
    def test_same_seed_produces_identical_mean_cc(self) -> None:
        snapshot = _make_snapshot()
        candidate = _make_candidate()
        r1 = _engine.run(snapshot, candidate, n_iterations=200, seed=42)
        r2 = _engine.run(snapshot, candidate, n_iterations=200, seed=42)
        assert r1.closeness_centrality.mean == r2.closeness_centrality.mean

    def test_same_seed_produces_identical_result_structure(self) -> None:
        snapshot = _make_snapshot()
        candidate = _make_candidate()
        r1 = _engine.run(snapshot, candidate, n_iterations=100, seed=7)
        r2 = _engine.run(snapshot, candidate, n_iterations=100, seed=7)
        assert r1.closeness_centrality == r2.closeness_centrality
        assert r1.silo_risk_score == r2.silo_risk_score

    def test_different_seeds_produce_different_distributions(self) -> None:
        snapshot = _make_snapshot(n_engineers=15)
        candidate = _make_candidate()
        r1 = _engine.run(snapshot, candidate, n_iterations=500, seed=1)
        r2 = _engine.run(snapshot, candidate, n_iterations=500, seed=2)
        # Different seeds → different samples → different means (with overwhelming prob)
        assert r1.closeness_centrality.mean != r2.closeness_centrality.mean

    def test_snapshot_id_preserved_in_result(self) -> None:
        snapshot = _make_snapshot()
        candidate = _make_candidate()
        result = _engine.run(snapshot, candidate, seed=0)
        assert result.snapshot_id == snapshot.snapshot_id

    def test_candidate_id_preserved_in_result(self) -> None:
        snapshot = _make_snapshot()
        candidate = _make_candidate()
        result = _engine.run(snapshot, candidate, seed=0)
        assert result.candidate_id == candidate.id


# ── Metric invariants ─────────────────────────────────────────────────────────


class TestMetricInvariants:
    def test_closeness_mean_in_unit_interval(self) -> None:
        result = _engine.run(_make_snapshot(20), _make_candidate(), n_iterations=200, seed=0)
        assert 0.0 <= result.closeness_centrality.mean <= 1.0

    def test_ci_is_ordered(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=500, seed=0)
        lo, hi = result.closeness_centrality.ci_95
        assert lo <= result.closeness_centrality.mean <= hi

    def test_percentiles_are_monotone(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=200, seed=0)
        p = result.closeness_centrality.percentiles
        assert p["p5"] <= p["p25"] <= p["p50"] <= p["p75"] <= p["p95"]

    def test_time_to_value_is_positive(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=100, seed=0)
        assert result.time_to_value_weeks.mean > 0

    def test_n_iterations_stored_correctly(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=150, seed=0)
        assert result.n_iterations == 150

    def test_seed_stored_correctly(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), seed=99)
        assert result.seed == 99

    def test_isolated_candidate_has_low_centrality(self) -> None:
        """Candidate with no overlapping skills → no edges → C_C ≈ 0."""
        snapshot = _make_snapshot(n_engineers=8)
        isolated = CandidateInsert(
            id="cand_isolated",
            name="Isolated",
            skills=["cobol", "fortran"],  # no overlap with team
            team_id="platform",
        )
        result = _engine.run(snapshot, isolated, n_iterations=200, seed=0)
        assert result.closeness_centrality.mean == pytest.approx(0.0)


# ── Skill gap coverage ────────────────────────────────────────────────────────


class TestSkillGapCoverage:
    def test_candidate_skills_flagged(self) -> None:
        snapshot = _make_snapshot(n_engineers=5, seed=0)
        candidate = _make_candidate(skills=["cobol"])  # unique skill
        result = _engine.run(snapshot, candidate, n_iterations=50, seed=0)
        cobol_entry = next(
            (g for g in result.knowledge_gap_coverage if g.skill == "cobol"), None
        )
        assert cobol_entry is not None
        assert cobol_entry.candidate_has_skill is True

    def test_coverage_delta_positive_for_new_skill(self) -> None:
        snapshot = _make_snapshot(n_engineers=5, seed=0)
        candidate = _make_candidate(skills=["cobol"])
        result = _engine.run(snapshot, candidate, n_iterations=50, seed=0)
        cobol_entry = next(
            g for g in result.knowledge_gap_coverage if g.skill == "cobol"
        )
        assert cobol_entry.coverage_delta > 0

    def test_topology_change_map_keys_reference_candidate(self) -> None:
        snapshot = _make_snapshot(n_engineers=8, seed=0)
        candidate = _make_candidate()
        result = _engine.run(snapshot, candidate, n_iterations=50, seed=0)
        # All keys in topology_change_map should reference the candidate
        for key in result.topology_change_map:
            assert key.startswith(candidate.id + "->")


# ── Progress callback ─────────────────────────────────────────────────────────


class TestProgressCallback:
    def test_callback_fires_at_expected_intervals(self) -> None:
        events: list[tuple[float, int]] = []

        def cb(pct: float, n: int) -> None:
            events.append((pct, n))

        _engine.run(
            _make_snapshot(),
            _make_candidate(),
            n_iterations=300,
            seed=0,
            progress_callback=cb,
        )
        # Callback fires every 100 iterations → 3 events for 300 iters
        assert len(events) == 3
        assert events[-1] == pytest.approx((1.0, 300))

    def test_no_callback_does_not_raise(self) -> None:
        # Sanity: None callback must not cause any error
        _engine.run(_make_snapshot(), _make_candidate(), n_iterations=50, seed=0)


# ── Performance baseline ──────────────────────────────────────────────────────


class TestPerformance:
    @pytest.mark.slow
    def test_1000_iterations_50_nodes_under_2_seconds(self) -> None:
        """Performance contract: 1 000 iterations on 50 nodes in < 2 s.

        Warm-up run first (imports, caches), then the best of 3 runs, so one slow
        moment on a shared machine doesn't fail the test. Shared CI runners are slower
        and noisier than a developer machine: CI sets ``STAS_PERF_LIMIT_S`` to give
        them headroom; locally the limit stays 2 s.
        """
        limit = float(os.environ.get("STAS_PERF_LIMIT_S", "2.0"))
        snapshot = _make_snapshot(n_engineers=50, edge_density=0.4, seed=99)
        candidate = _make_candidate()
        _engine.run(snapshot, candidate, n_iterations=50, seed=1)  # warm-up

        timings: list[float] = []
        for _ in range(3):
            start = time.perf_counter()
            _engine.run(snapshot, candidate, n_iterations=1_000, seed=42)
            timings.append(time.perf_counter() - start)
        best = min(timings)

        assert best < limit, (
            f"Performance regression: 1 000 iters on 50-node graph took {best:.2f}s "
            f"(best of 3; runs {', '.join(f'{x:.2f}' for x in timings)}; limit {limit:.2f}s)"
        )


# ── Stochastic topology (ADR-006) ─────────────────────────────────────────────

_METRICS = ("closeness_centrality", "silo_risk_score", "betweenness_delta", "time_to_value_weeks")


def _without_result_id(result: object) -> dict:
    dump = result.model_dump()  # type: ignore[attr-defined]
    dump.pop("result_id")
    return dump


class TestStochasticTopology:
    def test_every_metric_has_nonzero_spread(self) -> None:
        """Regression: before ADR-006 every metric had std = 0 (degenerate CIs)."""
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=500, seed=7)
        for name in _METRICS:
            dist = getattr(result, name)
            assert dist.std > 0, f"{name} has zero spread"
            assert dist.percentiles["p5"] < dist.percentiles["p95"], name

    def test_hop_count_mode_still_varies(self) -> None:
        """alpha=0 ignores weights, but edges can still vanish → spread remains."""
        result = _engine.run(
            _make_snapshot(), _make_candidate(), n_iterations=300, seed=7, alpha=0.0
        )
        assert result.closeness_centrality.std > 0

    def test_closeness_samples_within_unit_interval(self) -> None:
        result = _engine.run(_make_snapshot(20), _make_candidate(), n_iterations=300, seed=3)
        p = result.closeness_centrality.percentiles
        assert p["p5"] >= 0.0
        assert p["p95"] <= 1.0

    def test_full_result_is_deterministic(self) -> None:
        r1 = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=200, seed=11)
        r2 = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=200, seed=11)
        assert _without_result_id(r1) == _without_result_id(r2)

    def test_result_does_not_depend_on_neo4j_return_order(self) -> None:
        snapshot = _make_snapshot()
        shuffled = snapshot.model_copy(
            update={
                "nodes": list(reversed(snapshot.nodes)),
                "edges": list(reversed(snapshot.edges)),
            }
        )
        r1 = _engine.run(snapshot, _make_candidate(), n_iterations=200, seed=5)
        r2 = _engine.run(shuffled, _make_candidate(), n_iterations=200, seed=5)
        assert _without_result_id(r1) == _without_result_id(r2)

    def test_sample_counts_are_reported(self) -> None:
        result = _engine.run(
            _make_snapshot(), _make_candidate(), n_iterations=300, seed=0, betweenness_samples=40
        )
        assert result.closeness_centrality.n_samples == 300
        assert result.time_to_value_weeks.n_samples == 300
        # every ceil(300/40) = 8th iteration → iterations 0, 8, …, 296
        assert result.betweenness_delta.n_samples == 38

    def test_provenance_recorded(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=50, seed=0)
        assert result.engine_version == "2.4.0"
        assert result.edge_model is not None
        assert result.edge_model["kind"] == "skill_overlap"  # default until switched
        assert result.distance_alpha == pytest.approx(0.5)
        assert result.layer_coefficients == {"help": 1.0, "pair": 2.0, "review": 1.0}
        assert result.decay_tau_days is None  # test snapshots carry no decayed weights

    def test_isolated_candidate_has_zero_betweenness_delta(self) -> None:
        isolated = CandidateInsert(
            id="cand_isolated", name="Isolated", skills=["cobol"], team_id="platform"
        )
        result = _engine.run(_make_snapshot(), isolated, n_iterations=100, seed=0)
        assert result.betweenness_delta.mean == pytest.approx(0.0)
        assert result.topology_change_map == {}
        assert result.edge_presence == {}

    def test_edge_presence_matches_poisson_zero_probability(self) -> None:
        """A candidate edge with λ = shared skills = 1 is absent with prob e^-1."""
        import math

        snapshot = _make_snapshot(n_engineers=10, seed=0)
        candidate = _make_candidate(skills=["python"])  # every overlap is exactly 1
        result = _engine.run(snapshot, candidate, n_iterations=4_000, seed=1)
        for presence in result.edge_presence.values():
            assert presence == pytest.approx(1 - math.exp(-1), abs=0.03)


# ── ADR-010 metrics in the engine ─────────────────────────────────────────────

_ADR010 = (
    "constraint",
    "effective_size",
    "modularity_delta",
    "current_flow_closeness",
    "current_flow_betweenness_delta",
)


class TestAdr010Metrics:
    def test_distributions_reported(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=200, seed=1)
        for name in _ADR010:
            dist = getattr(result, name)
            assert dist is not None and dist.n_samples, name
        assert result.constraint.n_samples == 200
        assert result.current_flow_betweenness_delta.n_samples == result.betweenness_delta.n_samples
        assert 0.0 < result.constraint.mean <= 1.0
        assert result.effective_size.mean > 0

    def test_no_coordination_data_means_no_congruence(self) -> None:
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=50, seed=1)
        assert result.congruence_coverage is None
        assert result.team_congruence is None and result.n_coordination_gaps is None

    def test_isolated_candidate(self) -> None:
        isolated = CandidateInsert(id="iso", name="Iso", skills=["cobol"], team_id="platform")
        result = _engine.run(_make_snapshot(), isolated, n_iterations=50, seed=0)
        assert result.constraint.mean == 1.0
        assert result.effective_size.mean == 0.0
        assert result.modularity_delta.mean == 0.0
        assert result.current_flow_closeness.mean == 0.0
        assert result.current_flow_betweenness_delta.mean == 0.0

    def test_congruence_coverage(self) -> None:
        from apps.api.models.graph_models import RequiredCoordination

        snapshot = _make_snapshot(n_engineers=6, edge_density=0.0, seed=2)
        snapshot = snapshot.model_copy(
            update={
                "required_coordination": [
                    RequiredCoordination(
                        source_id=a, target_id=b, strength=1.0, via_files=True, via_tickets=False
                    )
                    for a, b in [("eng_000", "eng_001"), ("eng_002", "eng_003")]
                ]
            }
        )
        everyone = sorted({s for n in snapshot.nodes for s in n.skills})
        cand = CandidateInsert(id="c", name="C", skills=everyone, team_id="platform")
        result = _engine.run(snapshot, cand, n_iterations=300, seed=0)
        assert result.team_congruence == 0.0  # no ties at all
        assert result.n_coordination_gaps == 2
        # the candidate is tied to everybody with P(Poisson(λ ≥ 1) > 0) each
        assert 0.3 < result.congruence_coverage.mean <= 1.0

    def test_bridge_candidate_lowers_modularity_more(self) -> None:
        """Two skill-separated cliques: a candidate with both skill sets bridges."""
        nodes, edges = [], []
        for side, skill in (("a", "go"), ("b", "react")):
            ids = [f"{side}{i}" for i in range(4)]
            nodes += [
                EngineerNode(id=i, name=i, skills=[skill], seniority="mid", team="t") for i in ids
            ]
            edges += [
                GraphEdge(source_id=u, target_id=v, relationship="REVIEWS_PR_OF", weight=5.0)
                for j, u in enumerate(ids)
                for v in ids[j + 1 :]
            ]
        snap = GraphSnapshot(team_id="t", snapshot_id="s", nodes=nodes, edges=edges)
        bridge = CandidateInsert(id="x", name="x", skills=["go", "react"], team_id="t")
        inside = CandidateInsert(id="y", name="y", skills=["go"], team_id="t")
        cmp = _engine.compare(snap, [bridge, inside], n_iterations=200, seed=0)
        by_id = {r.candidate_id: r for r in cmp.results}
        assert by_id["x"].modularity_delta.mean < by_id["y"].modularity_delta.mean
        assert by_id["x"].constraint.mean < by_id["y"].constraint.mean
        assert cmp.prob_best["modularity_delta"]["x"] > 0.9
