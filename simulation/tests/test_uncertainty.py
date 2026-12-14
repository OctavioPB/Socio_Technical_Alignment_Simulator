"""ADR-007: Gamma-Poisson edge rates, Monte Carlo error, adaptive stopping and
paired multi-candidate comparison under common random numbers."""

from __future__ import annotations

import math

import numpy as np
import pytest

from apps.api.models.graph_models import CandidateInsert
from simulation.monte_carlo import METRIC_DIRECTIONS, SimulationEngine, fit_rate_prior
from simulation.tests.test_monte_carlo import _make_candidate, _make_snapshot

_engine = SimulationEngine()


def _candidate(cid: str, skills: list[str]) -> CandidateInsert:
    return CandidateInsert(id=cid, name=cid, skills=skills, team_id="platform")


def _dump(result: object) -> dict:
    d = result.model_dump()  # type: ignore[attr-defined]
    d.pop("result_id")
    return d


# ── Rate prior (empirical Bayes) ──────────────────────────────────────────────


class TestRatePrior:
    def test_recovers_gamma_parameters(self) -> None:
        rng = np.random.default_rng(0)
        shape, rate = 2.0, 0.4  # mean rate 5, strongly heterogeneous
        counts = rng.poisson(rng.gamma(shape, 1 / rate, size=20_000)).astype(float)
        prior = fit_rate_prior(counts)
        assert prior is not None
        assert prior.shape == pytest.approx(shape, rel=0.1)
        assert prior.rate == pytest.approx(rate, rel=0.1)
        assert prior.dispersion_index > 1

    def test_no_overdispersion_falls_back_to_poisson(self) -> None:
        counts = np.random.default_rng(1).poisson(5.0, size=5_000).astype(float)
        assert fit_rate_prior(counts * 0 + 5) is None  # zero variance
        prior = fit_rate_prior(counts)
        # pure Poisson data: either no prior, or a near-degenerate (huge-shape) one
        assert prior is None or prior.shape > 50

    def test_too_few_edges(self) -> None:
        assert fit_rate_prior(np.array([1.0, 9.0, 3.0])) is None

    def test_posterior_predictive_interval_coverage(self) -> None:
        """90% predictive intervals for next-window counts cover ≥ 90% of edges.

        Simulated truth: λ_e ~ Gamma(1.5, 0.3); one observed window y_e, one held-out
        window y'_e, both Poisson(λ_e).  The plug-in Poisson(y_e) interval ignores
        uncertainty in λ_e and under-covers; the Gamma-Poisson predictive does not.
        """
        rng = np.random.default_rng(42)
        lam = rng.gamma(1.5, 1 / 0.3, size=2_000)
        observed = rng.poisson(lam).astype(float)
        held_out = rng.poisson(lam)
        prior = fit_rate_prior(observed)
        assert prior is not None

        draws = 4_000
        post = rng.gamma(
            prior.shape + observed[:, None], 1 / (prior.rate + 1), size=(lam.size, draws)
        )
        nb = rng.poisson(post)
        plug_in = rng.poisson(observed[:, None], size=(lam.size, draws))

        def coverage(pred: np.ndarray) -> float:
            lo, hi = np.percentile(pred, [5, 95], axis=1)
            return float(((held_out >= lo) & (held_out <= hi)).mean())

        assert coverage(nb) >= 0.90
        assert coverage(plug_in) < coverage(nb)


class TestGammaPoissonInEngine:
    def test_overdispersed_team_uses_gamma_poisson(self) -> None:
        result = _engine.run(_make_snapshot(20), _make_candidate(), n_iterations=200, seed=0)
        assert result.rate_model == "gamma_poisson"
        assert result.rate_prior is not None
        assert result.rate_prior.dispersion_index > 1

    def test_underdispersed_team_reports_poisson_fallback(self) -> None:
        # the default 10-engineer fixture happens to have var < mean
        result = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=100, seed=0)
        assert result.rate_model == "poisson"
        assert result.rate_prior is None

    def test_team_draws_are_overdispersed_per_edge(self) -> None:
        """Gamma-Poisson predictive: var > mean for every edge; Poisson: var ≈ mean.

        Note: this is NOT the same as "wider outcomes".  Empirical Bayes also shrinks
        each edge's rate toward the team mean ((a + y) / (b + 1)), so strong ties can
        end up with *less* variance than Poisson(y) and metric means can shift.
        """
        snapshot = _make_snapshot(20)
        engine = SimulationEngine()
        gamma_team = engine._team(snapshot, "gamma_poisson")
        poisson_team = engine._team(snapshot, "poisson")
        rng = np.random.default_rng(0)
        g = np.stack([engine._draw_team(gamma_team, rng) for _ in range(20_000)])
        p = np.stack([engine._draw_team(poisson_team, rng) for _ in range(20_000)])
        assert np.all(g.var(axis=0) / g.mean(axis=0) > 1.05)
        assert np.allclose(p.var(axis=0) / p.mean(axis=0), 1.0, atol=0.1)

    def test_shrinkage_toward_team_mean(self) -> None:
        snapshot = _make_snapshot(20)
        engine = SimulationEngine()
        team = engine._team(snapshot, "gamma_poisson")
        assert team.prior is not None
        rng = np.random.default_rng(1)
        mean_draw = np.stack([engine._draw_team(team, rng) for _ in range(20_000)]).mean(axis=0)
        expected = (team.prior.shape + team.counts) / (team.prior.rate + 1)
        assert mean_draw == pytest.approx(expected, rel=0.03)
        team_mean = team.counts.mean()
        # every predicted mean lies between the observed count and the team mean
        lo = np.minimum(team.counts, team_mean) - 0.05
        hi = np.maximum(team.counts, team_mean) + 0.05
        assert np.all((mean_draw >= lo) & (mean_draw <= hi))


# ── Monte Carlo error ─────────────────────────────────────────────────────────


class TestMonteCarloError:
    def test_mcse_reported(self) -> None:
        r = _engine.run(_make_snapshot(), _make_candidate(), n_iterations=400, seed=0)
        d = r.closeness_centrality
        assert d.mcse == pytest.approx(d.std / math.sqrt(400), abs=1e-6)
        assert d.percentile_mcse is not None
        # tails rest on few samples: noisier than the mean
        assert d.percentile_mcse["p5"] > d.mcse
        assert d.percentile_mcse["p95"] > d.mcse

    def test_adaptive_stopping_stops_early(self) -> None:
        r = _engine.run(
            _make_snapshot(),
            _make_candidate(),
            n_iterations=2_000,
            seed=0,
            mcse_tolerance=0.01,
            min_iterations=200,
        )
        assert r.n_iterations_requested == 2_000
        assert 200 <= r.n_iterations < 2_000
        assert r.n_iterations % 100 == 0
        assert r.closeness_centrality.n_samples == r.n_iterations
        assert r.closeness_centrality.mcse < 0.01

    def test_adaptive_stopping_respects_minimum(self) -> None:
        r = _engine.run(
            _make_snapshot(),
            _make_candidate(),
            n_iterations=1_000,
            seed=0,
            mcse_tolerance=0.1,  # met immediately
            min_iterations=500,
        )
        assert r.n_iterations == 500

    def test_unreachable_tolerance_runs_to_maximum(self) -> None:
        r = _engine.run(
            _make_snapshot(), _make_candidate(), n_iterations=300, seed=0, mcse_tolerance=1e-9
        )
        assert r.n_iterations == 300

    def test_early_stop_is_a_prefix_of_the_full_run(self) -> None:
        """Stopping early must not change the samples it did draw."""
        early = _engine.run(
            _make_snapshot(),
            _make_candidate(),
            n_iterations=2_000,
            seed=5,
            mcse_tolerance=0.01,
            min_iterations=200,
        )
        full = _engine.run(
            _make_snapshot(), _make_candidate(), n_iterations=early.n_iterations, seed=5
        )
        assert early.closeness_centrality.mean == full.closeness_centrality.mean


# ── Paired comparison (common random numbers) ─────────────────────────────────


class TestPairedComparison:
    def test_identical_candidates_differ_by_exactly_zero(self) -> None:
        a = _candidate("a", ["python", "kafka", "docker"])
        b = _candidate("b", ["python", "kafka", "docker"])
        cmp = _engine.compare(_make_snapshot(), [a, b], n_iterations=300, seed=1)
        (pair,) = cmp.pairwise
        for diff in pair.metrics:
            assert diff.difference.std == 0.0, diff.metric
            assert diff.difference.mean == 0.0, diff.metric
            assert diff.prob_a_better == 0.0
            assert diff.prob_tie == 1.0
        for shares in cmp.prob_best.values():
            assert shares == {"a": 0.5, "b": 0.5}

    def test_marginal_equals_standalone_run(self) -> None:
        snapshot = _make_snapshot(15)
        a = _candidate("a", ["python", "kafka"])
        b = _candidate("b", ["go", "react", "typescript"])
        cmp = _engine.compare(snapshot, [a, b], n_iterations=200, seed=9)
        for cand, marginal in zip([a, b], cmp.results, strict=True):
            alone = _engine.run(snapshot, cand, n_iterations=200, seed=9)
            assert _dump(marginal) == _dump(alone)

    def test_common_random_numbers_reduce_variance(self) -> None:
        """var(A − B) under CRN < var(A) + var(B), the variance of independent runs."""
        a = _candidate("a", ["python", "kafka", "docker"])
        b = _candidate("b", ["python", "go", "neo4j"])
        cmp = _engine.compare(_make_snapshot(20), [a, b], n_iterations=1_000, seed=2)
        (pair,) = cmp.pairwise
        closeness = next(d for d in pair.metrics if d.metric == "closeness_centrality")
        var_a = cmp.results[0].closeness_centrality.std ** 2
        var_b = cmp.results[1].closeness_centrality.std ** 2
        assert closeness.difference.std**2 < var_a + var_b

    def test_clearly_better_candidate_wins(self) -> None:
        strong = _candidate("strong", ["python", "go", "kafka", "neo4j", "react", "docker"])
        weak = _candidate("weak", ["python"])
        cmp = _engine.compare(_make_snapshot(15), [strong, weak], n_iterations=500, seed=4)
        (pair,) = cmp.pairwise
        closeness = next(d for d in pair.metrics if d.metric == "closeness_centrality")
        assert closeness.better == "higher"
        assert closeness.prob_a_better > 0.95
        assert cmp.prob_best["closeness_centrality"]["strong"] > 0.95

    def test_prob_best_sums_to_one(self) -> None:
        cands = [
            _candidate("a", ["python"]),
            _candidate("b", ["go", "react"]),
            _candidate("c", ["kafka", "docker", "neo4j"]),
        ]
        cmp = _engine.compare(_make_snapshot(15), cands, n_iterations=300, seed=0)
        assert len(cmp.pairwise) == 3
        # congruence_coverage needs coordination data, which this snapshot lacks
        assert set(cmp.prob_best) == set(METRIC_DIRECTIONS) - {"congruence_coverage"}
        for shares in cmp.prob_best.values():
            assert sum(shares.values()) == pytest.approx(1.0)

    def test_paired_samples_share_betweenness_iterations(self) -> None:
        a = _candidate("a", ["python"])
        b = _candidate("b", ["go"])
        cmp = _engine.compare(
            _make_snapshot(), [a, b], n_iterations=200, seed=0, betweenness_samples=20
        )
        bd = next(d for d in cmp.pairwise[0].metrics if d.metric == "betweenness_delta")
        assert bd.difference.n_samples == cmp.results[0].betweenness_delta.n_samples == 20

    def test_input_validation(self) -> None:
        with pytest.raises(ValueError):
            _engine.compare(_make_snapshot(), [], n_iterations=10)
        with pytest.raises(ValueError):
            _engine.compare(
                _make_snapshot(),
                [_candidate("x", ["python"]), _candidate("x", ["go"])],
                n_iterations=10,
            )
