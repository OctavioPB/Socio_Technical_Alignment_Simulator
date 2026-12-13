"""Monte Carlo simulation engine — the core value of STAS.

Treat this file like financial modelling code: determinism and correctness
come before cleverness.

Simulation invariants (all enforced by tests in simulation/tests/):
  1. Same snapshot + candidate + seed (+ parameters, engine version) → identical
     result (apart from the random ``result_id``).  Nodes and edges are put in
     canonical order, so the order in which Neo4j returns them does not matter.
  2. Every metric output is a distribution with a 95% CI of the mean, its Monte
     Carlo standard error, and outcome percentiles.
  3. Candidates are added to a COPY of the graph.  The live Neo4j graph is never
     touched by the engine.
  4. Edge counts are re-sampled every iteration and a count of 0 REMOVES the edge,
     so the topology — not only the weights — varies (ADR-006).
       * Team edges (observed): Gamma-Poisson posterior predictive (ADR-007).  The
         Gamma prior is fitted by empirical Bayes on the team's own edge counts;
         without overdispersion the engine falls back to Poisson.
       * Candidate edges (projected, not observed): Poisson(λ = projected weight).
  5. Path metrics use lengths d = (w_ref / min(w, w_ref)) ** alpha ≥ 1 (strong
     collaboration = short path), with w_ref the largest base weight of the run.
     The base graph is the ADR-009 affinity graph (simulation.multiplex): review,
     help and pair layers with per-layer coefficients, time-decayed strengths when
     the snapshot carries them; BLOCKS_TICKET_OF (a dependency) is not a tie.
  6. Common random numbers: iteration i has its own generator spawned from
     SeedSequence(seed).  Team edges are drawn first; every candidate then draws its
     own edges from the same post-team generator state.  Hence all candidates of a
     ``compare`` see the identical team perturbation in each iteration, and each
     candidate's marginal result equals a standalone ``run`` with the same seed.

  7. ADR-010 metrics per iteration, on the same matrices: Burt constraint and
     effective size of the candidate, Δmodularity of the team partition frozen per
     snapshot (Louvain, seed 0, on the base graph), current-flow closeness (strength
     as conductance) and — on the betweenness stride — current-flow betweenness
     delta; when the snapshot carries coordination requirements, the share of
     uncovered required pairs the candidate brokers.  Strength-based metrics use
     the saturated weights ``w_norm`` = min(w, w_ref)/w_ref, like clustering.

Performance contract: 1,000 iterations on a 50-node graph < 2 seconds
(simulation/tests/test_monte_carlo.py::TestPerformance).  Exact betweenness is the
most expensive metric, so it is computed on every ``stride``-th iteration
(about ``betweenness_samples`` of them, reported as ``n_samples``).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING, Literal

import networkx as nx
import numpy as np

from simulation import kernels as k
from simulation import metrics as m
from simulation.brokerage import freeze_partition
from simulation.models import (
    ComparisonResult,
    MetricDistribution,
    PairedDifference,
    PairwiseComparison,
    RatePrior,
    SimulationResult,
    SkillGapMatch,
)
from simulation.multiplex import DEFAULT_CONFIG, LAYER_OF, MultiplexConfig, affinity_graph

if TYPE_CHECKING:
    from apps.api.models.graph_models import CandidateInsert, GraphSnapshot

ENGINE_VERSION = "2.3.0"
DEFAULT_BETWEENNESS_SAMPLES = 100
DEFAULT_MIN_ITERATIONS = 500
_CHECK_EVERY = 100

RateModel = Literal["gamma_poisson", "poisson"]

# metric name → which direction is better for the team
METRIC_DIRECTIONS: dict[str, Literal["higher", "lower"]] = {
    "closeness_centrality": "higher",  # better integrated
    "silo_risk_score": "lower",  # negative = bridges silos
    "betweenness_delta": "lower",  # negative = relieves bottlenecks
    "time_to_value_weeks": "lower",  # productive sooner
    # ADR-010
    "constraint": "lower",  # less constrained = more brokerage
    "effective_size": "higher",  # more non-redundant contacts
    "modularity_delta": "lower",  # negative = ties cross groups
    "current_flow_closeness": "higher",
    "current_flow_betweenness_delta": "lower",
    "congruence_coverage": "higher",  # only when coordination data exists
}


# ── Internal structures ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Team:
    ids: list[str]
    index: dict[str, int]
    iu: np.ndarray
    iv: np.ndarray
    counts: np.ndarray  # observed edge counts (summed weights)
    prior: RatePrior | None  # None → plain Poisson
    labels: np.ndarray  # frozen community of each team node (ADR-010)
    gap_u: np.ndarray | None  # uncovered coordination requirements (None: no data)
    gap_v: np.ndarray | None
    congruence: float | None  # team congruence on the base graph


@dataclass(frozen=True)
class _Candidate:
    insert: CandidateInsert
    peers: list[str]
    iu: np.ndarray  # team-side endpoint index of each candidate edge
    lam: np.ndarray  # projected weight of each candidate edge


@dataclass
class _Samples:
    cc: np.ndarray
    silo: np.ndarray
    ttv: np.ndarray
    bd: list[float]
    constraint: np.ndarray
    eff_size: np.ndarray
    mod_delta: np.ndarray
    cf_close: np.ndarray
    cf_bd: list[float]
    congruence: np.ndarray | None
    edge_weight_sum: np.ndarray
    edge_present: np.ndarray


class SimulationEngine:
    """Stateless Monte Carlo engine.  Safe to share across async requests."""

    def __init__(self, multiplex: MultiplexConfig = DEFAULT_CONFIG) -> None:
        self._multiplex = multiplex

    @property
    def multiplex(self) -> MultiplexConfig:
        """The ADR-009 graph model this engine builds base graphs with."""
        return self._multiplex

    # ── Public API ────────────────────────────────────────────────────────────

    def run(
        self,
        snapshot: GraphSnapshot,
        candidate: CandidateInsert,
        n_iterations: int = 1_000,
        seed: int = 42,
        progress_callback: Callable[[float, int], None] | None = None,
        alpha: float = m.DEFAULT_ALPHA,
        betweenness_samples: int = DEFAULT_BETWEENNESS_SAMPLES,
        rate_model: RateModel = "gamma_poisson",
        mcse_tolerance: float | None = None,
        min_iterations: int = DEFAULT_MIN_ITERATIONS,
    ) -> SimulationResult:
        """Simulate inserting one candidate into the team.

        Args:
            snapshot:            Frozen team graph (from Neo4j, never modified).
            candidate:           Candidate to insert and evaluate.
            n_iterations:        Maximum number of Monte Carlo samples.
            seed:                RNG seed — same seed + inputs → identical output.
            progress_callback:   Optional fn(pct_of_max, iterations_done), every 100.
            alpha:               Weight→distance exponent (0 = hop count, 1 = 1/w).
            betweenness_samples: Approximate number of iterations with exact betweenness.
            rate_model:          "gamma_poisson" (default) or "poisson" for team edges.
            mcse_tolerance:      If set, stop early once the Monte Carlo standard error
                                 of mean closeness is below it (checked every 100
                                 iterations, never before ``min_iterations``).
        """
        return self.compare(
            snapshot,
            [candidate],
            n_iterations=n_iterations,
            seed=seed,
            progress_callback=progress_callback,
            alpha=alpha,
            betweenness_samples=betweenness_samples,
            rate_model=rate_model,
            mcse_tolerance=mcse_tolerance,
            min_iterations=min_iterations,
        ).results[0]

    def compare(
        self,
        snapshot: GraphSnapshot,
        candidates: Sequence[CandidateInsert],
        n_iterations: int = 1_000,
        seed: int = 42,
        progress_callback: Callable[[float, int], None] | None = None,
        alpha: float = m.DEFAULT_ALPHA,
        betweenness_samples: int = DEFAULT_BETWEENNESS_SAMPLES,
        rate_model: RateModel = "gamma_poisson",
        mcse_tolerance: float | None = None,
        min_iterations: int = DEFAULT_MIN_ITERATIONS,
    ) -> ComparisonResult:
        """Simulate several candidates under common random numbers (ADR-007).

        Each candidate is inserted on its own (not together).  Every iteration
        applies the same team perturbation to all of them, so per-iteration
        differences isolate the candidates themselves; the result reports the
        paired difference distribution, P(A better than B) and P(best).
        """
        if not candidates:
            raise ValueError("at least one candidate is required")
        ids = [c.id for c in candidates]
        if len(set(ids)) != len(ids):
            raise ValueError("candidate ids must be unique")

        team = self._team(snapshot, rate_model)
        plans = [self._candidate(team, snapshot, c) for c in candidates]
        # Length scale from the team's observed ties only, so a candidate's result
        # never depends on which other candidates it is compared with.  Projected
        # candidate ties stronger than the strongest observed tie saturate at length 1.
        w_ref = float(team.counts.max()) if team.counts.size else 1.0

        samples, n_used = self._simulate(
            team,
            plans,
            n_iterations=n_iterations,
            seed=seed,
            alpha=alpha,
            w_ref=w_ref,
            betweenness_samples=betweenness_samples,
            progress_callback=progress_callback,
            mcse_tolerance=mcse_tolerance,
            min_iterations=min_iterations,
        )

        results = [
            self._result(snapshot, plan, s, n_used, n_iterations, seed, alpha, rate_model, team)
            for plan, s in zip(plans, samples, strict=True)
        ]
        return ComparisonResult(
            snapshot_id=snapshot.snapshot_id,
            n_iterations=n_used,
            n_iterations_requested=n_iterations,
            seed=seed,
            engine_version=ENGINE_VERSION,
            distance_alpha=alpha,
            rate_model=rate_model,
            results=results,
            pairwise=[
                self._pairwise(plans[a].insert.id, plans[b].insert.id, samples[a], samples[b])
                for a, b in combinations(range(len(plans)), 2)
            ],
            prob_best={
                metric: _prob_best(ids, series, better)
                for metric, better in METRIC_DIRECTIONS.items()
                if (series := [_metric_samples(s, metric) for s in samples])
                and all(x is not None for x in series)
            },
        )

    # ── Monte Carlo loop ──────────────────────────────────────────────────────

    def _simulate(
        self,
        team: _Team,
        plans: list[_Candidate],
        *,
        n_iterations: int,
        seed: int,
        alpha: float,
        w_ref: float,
        betweenness_samples: int,
        progress_callback: Callable[[float, int], None] | None,
        mcse_tolerance: float | None,
        min_iterations: int,
    ) -> tuple[list[_Samples], int]:
        n0 = len(team.ids)
        children = np.random.SeedSequence(seed).spawn(n_iterations)
        stride = max(1, math.ceil(n_iterations / max(betweenness_samples, 1)))
        samples = [
            _Samples(
                cc=np.empty(n_iterations),
                silo=np.empty(n_iterations),
                ttv=np.empty(n_iterations),
                bd=[],
                constraint=np.empty(n_iterations),
                eff_size=np.empty(n_iterations),
                mod_delta=np.empty(n_iterations),
                cf_close=np.empty(n_iterations),
                cf_bd=[],
                congruence=np.empty(n_iterations) if team.gap_u is not None else None,
                edge_weight_sum=np.zeros(p.lam.size),
                edge_present=np.zeros(p.lam.size),
            )
            for p in plans
        ]

        n_used = n_iterations
        for i in range(n_iterations):
            rng = np.random.default_rng(children[i])
            team_counts = self._draw_team(team, rng)
            post_team_state = rng.bit_generator.state

            # Team-only quantities are identical for every candidate in iteration i.
            team_dist, team_wnorm = _matrices(n0 + 1, team.iu, team.iv, team_counts, w_ref, alpha)
            clustering_without = (
                k.average_weighted_clustering(team_wnorm[:n0, :n0]) if n0 >= 2 else 0.0
            )
            sample_bc = i % stride == 0
            bc_without = _team_betweenness(team_dist[:n0, :n0]) if sample_bc else None
            team_w = team_wnorm[:n0, :n0]
            q_without = k.modularity(team_w, team.labels)
            cfb_without = k.current_flow_betweenness(team_w) if sample_bc else None

            for plan, s in zip(plans, samples, strict=True):
                rng.bit_generator.state = post_team_state  # common random numbers
                cand_counts = rng.poisson(plan.lam).astype(float)
                dist, wnorm = _add_candidate(
                    team_dist, team_wnorm, plan.iu, cand_counts, w_ref, alpha
                )
                from_cand = k.shortest_paths(dist, source=n0)
                cc = k.closeness_wf(from_cand, n0)
                s.cc[i] = cc
                s.ttv[i] = m.time_to_value_estimate(cc)
                s.silo[i] = (
                    k.average_weighted_clustering(wnorm) - clustering_without
                    if n0 >= 2
                    else 0.0
                )
                if bc_without is not None:
                    s.bd.append(_betweenness_delta(dist, n0, bc_without))
                s.constraint[i], s.eff_size[i] = k.ego_brokerage(wnorm, n0)
                s.mod_delta[i] = k.modularity_delta(wnorm, team.labels, q_without)
                blocks = k.laplacian_blocks(wnorm, connected=bool(np.isfinite(from_cand).all()))
                s.cf_close[i] = k.current_flow_closeness(blocks, n0, n0 + 1)
                if cfb_without is not None:
                    s.cf_bd.append(_cf_betweenness_delta(wnorm, blocks, n0, cfb_without))
                if s.congruence is not None:
                    tied = np.zeros(n0, dtype=bool)
                    tied[plan.iu[cand_counts > 0]] = True
                    s.congruence[i] = (
                        float(np.mean(tied[team.gap_u] & tied[team.gap_v]))
                        if team.gap_u.size
                        else 0.0
                    )
                s.edge_weight_sum += cand_counts
                s.edge_present += cand_counts > 0

            done = i + 1
            if done % _CHECK_EVERY == 0:
                if progress_callback:
                    progress_callback(done / n_iterations, done)
                if (
                    mcse_tolerance is not None
                    and done >= min_iterations
                    and done < n_iterations
                    and all(_mcse(s.cc[:done]) < mcse_tolerance for s in samples)
                ):
                    n_used = done
                    break

        for s in samples:
            s.cc, s.silo, s.ttv = s.cc[:n_used], s.silo[:n_used], s.ttv[:n_used]
            s.constraint, s.eff_size = s.constraint[:n_used], s.eff_size[:n_used]
            s.mod_delta, s.cf_close = s.mod_delta[:n_used], s.cf_close[:n_used]
            if s.congruence is not None:
                s.congruence = s.congruence[:n_used]
        return samples, n_used

    @staticmethod
    def _draw_team(team: _Team, rng: np.random.Generator) -> np.ndarray:
        """Sample this iteration's team edge counts (always the first draws)."""
        if team.prior is None:
            return rng.poisson(team.counts).astype(float)
        # Gamma posterior of each edge's rate: shape a + y, rate b + 1 (one window)
        rates = rng.gamma(team.prior.shape + team.counts, 1.0 / (team.prior.rate + 1.0))
        return rng.poisson(rates).astype(float)

    # ── Setup ─────────────────────────────────────────────────────────────────

    def _team(self, snapshot: GraphSnapshot, rate_model: RateModel) -> _Team:
        G = self._build_base_graph(snapshot)
        ids = sorted(G.nodes, key=str)
        index = {node_id: i for i, node_id in enumerate(ids)}
        edges = sorted(
            (min(index[u], index[v]), max(index[u], index[v]), float(d["weight"]))
            for u, v, d in G.edges(data=True)
            if u != v and float(d["weight"]) > 0
        )
        counts = np.array([e[2] for e in edges])
        prior = fit_rate_prior(counts) if rate_model == "gamma_poisson" else None
        partition = freeze_partition(G)
        gap_u = gap_v = None
        team_congruence = None
        requirements = getattr(snapshot, "required_coordination", None)
        if requirements is not None:
            required = sorted(
                {
                    (min(index[r.source_id], index[r.target_id]),
                     max(index[r.source_id], index[r.target_id]))
                    for r in requirements
                    if r.source_id in index and r.target_id in index
                    and r.source_id != r.target_id
                }
            )
            gaps = [(a, b) for a, b in required if not G.has_edge(ids[a], ids[b])]
            gap_u = np.array([a for a, _ in gaps], dtype=int)
            gap_v = np.array([b for _, b in gaps], dtype=int)
            if required:
                team_congruence = round(1.0 - len(gaps) / len(required), 6)
        return _Team(
            ids=ids,
            index=index,
            iu=np.array([e[0] for e in edges], dtype=int),
            iv=np.array([e[1] for e in edges], dtype=int),
            counts=counts,
            prior=prior,
            labels=np.array([partition[u] for u in ids], dtype=int),
            gap_u=gap_u,
            gap_v=gap_v,
            congruence=team_congruence,
        )

    def _candidate(
        self, team: _Team, snapshot: GraphSnapshot, candidate: CandidateInsert
    ) -> _Candidate:
        G = self._build_base_graph(snapshot)
        projected = self._compute_candidate_edges(G, candidate)
        peers = sorted(projected, key=str)
        return _Candidate(
            insert=candidate,
            peers=peers,
            iu=np.array([team.index[p] for p in peers], dtype=int),
            lam=np.array([float(projected[p]) for p in peers]),
        )

    # ── Result assembly ───────────────────────────────────────────────────────

    def _result(
        self,
        snapshot: GraphSnapshot,
        plan: _Candidate,
        s: _Samples,
        n_used: int,
        n_requested: int,
        seed: int,
        alpha: float,
        rate_model: RateModel,
        team: _Team,
    ) -> SimulationResult:
        cid = plan.insert.id
        return SimulationResult(
            candidate_id=cid,
            snapshot_id=snapshot.snapshot_id,
            n_iterations=n_used,
            n_iterations_requested=n_requested,
            seed=seed,
            engine_version=ENGINE_VERSION,
            distance_alpha=alpha,
            rate_model=rate_model if team.prior is not None else "poisson",
            rate_prior=team.prior,
            layer_coefficients=dict(self._multiplex.as_dict()["coefficients"]),
            decay_tau_days=self._decay_provenance(snapshot),
            closeness_centrality=MetricDistribution(**m.make_distribution(s.cc)),
            betweenness_delta=MetricDistribution(**m.make_distribution(np.asarray(s.bd))),
            silo_risk_score=MetricDistribution(**m.make_distribution(s.silo)),
            time_to_value_weeks=MetricDistribution(**m.make_distribution(s.ttv)),
            constraint=_dist(s.constraint),
            effective_size=_dist(s.eff_size),
            modularity_delta=_dist(s.mod_delta),
            current_flow_closeness=_dist(s.cf_close),
            current_flow_betweenness_delta=_dist(np.asarray(s.cf_bd)),
            congruence_coverage=None if s.congruence is None else _dist(s.congruence),
            team_congruence=team.congruence,
            n_coordination_gaps=None if team.gap_u is None else int(team.gap_u.size),
            knowledge_gap_coverage=self._skill_gap_coverage(snapshot, plan.insert),
            topology_change_map={
                f"{cid}->{peer}": round(float(s.edge_weight_sum[j] / n_used), 6)
                for j, peer in enumerate(plan.peers)
            },
            edge_presence={
                f"{cid}->{peer}": round(float(s.edge_present[j] / n_used), 6)
                for j, peer in enumerate(plan.peers)
            },
        )

    @staticmethod
    def _pairwise(a_id: str, b_id: str, a: _Samples, b: _Samples) -> PairwiseComparison:
        diffs: list[PairedDifference] = []
        for metric, better in METRIC_DIRECTIONS.items():
            xa, xb = _metric_samples(a, metric), _metric_samples(b, metric)
            if xa is None or xb is None:
                continue
            delta = xa - xb
            a_wins = delta > 0 if better == "higher" else delta < 0
            ties = delta == 0
            diffs.append(
                PairedDifference(
                    metric=metric,
                    better=better,
                    difference=MetricDistribution(**m.make_distribution(delta)),
                    prob_a_better=round(float(a_wins.mean()), 6) if delta.size else 0.0,
                    prob_tie=round(float(ties.mean()), 6) if delta.size else 0.0,
                )
            )
        return PairwiseComparison(candidate_a=a_id, candidate_b=b_id, metrics=diffs)

    # ── Graph construction helpers ────────────────────────────────────────────

    @staticmethod
    def _decay_provenance(snapshot: GraphSnapshot) -> dict[str, float | None] | None:
        """τ per layer when the snapshot's edges were decayed, else None."""
        taus = getattr(snapshot, "decay_tau_days", None)
        if not taus or not any(
            getattr(e, "decayed_weight", None) is not None for e in snapshot.edges
        ):
            return None
        return {LAYER_OF[rel]: tau for rel, tau in sorted(taus.items()) if rel in LAYER_OF}

    def _build_base_graph(self, snapshot: GraphSnapshot) -> nx.Graph:
        """The snapshot's affinity graph (ADR-009): the one builder shared with analysis."""
        return affinity_graph(snapshot, self._multiplex)

    @staticmethod
    def _compute_candidate_edges(
        G: nx.Graph, candidate: CandidateInsert
    ) -> dict[str, int]:
        """Return {engineer_id: shared_skill_count} for all engineers with overlap.

        Known limitation: connects the candidate to everyone sharing any skill,
        which likely overstates integration.  Replaced by a learned model in ADR-012.
        """
        candidate_skills = set(candidate.skills)
        connections: dict[str, int] = {}
        for node_id, attrs in G.nodes(data=True):
            engineer_skills = set(attrs.get("skills") or [])
            overlap = len(candidate_skills & engineer_skills)
            if overlap > 0:
                connections[node_id] = overlap
        return connections

    @staticmethod
    def _skill_gap_coverage(
        snapshot: GraphSnapshot, candidate: CandidateInsert
    ) -> list[SkillGapMatch]:
        """Deterministic skill gap analysis — no Monte Carlo needed."""
        from collections import Counter

        all_skills: set[str] = set()
        for node in snapshot.nodes:
            all_skills.update(node.skills)
        all_skills.update(candidate.skills)

        skill_counts = Counter(skill for node in snapshot.nodes for skill in node.skills)
        n_engineers = len(snapshot.nodes)
        candidate_skills = set(candidate.skills)

        results: list[SkillGapMatch] = []
        for skill in sorted(all_skills):
            count_before = skill_counts[skill]
            count_after = count_before + (1 if skill in candidate_skills else 0)
            coverage_before = count_before / n_engineers if n_engineers else 0.0
            coverage_after = count_after / (n_engineers + 1) if n_engineers else 0.0
            results.append(
                SkillGapMatch(
                    skill=skill,
                    engineer_count_with_skill=count_before,
                    candidate_has_skill=skill in candidate_skills,
                    coverage_delta=round(coverage_after - coverage_before, 4),
                )
            )
        return results


# ── Rate model ────────────────────────────────────────────────────────────────


def fit_rate_prior(counts: np.ndarray, min_edges: int = 5) -> RatePrior | None:
    """Empirical-Bayes Gamma(shape, rate) prior for edge rates, by method of moments.

    If counts y_e ~ Poisson(λ_e) with λ_e ~ Gamma(a, b), the marginal is negative
    binomial with mean μ = a/b and variance μ + μ²/a, so

        a = μ² / (v − μ),   b = a / μ.

    Returns None (→ plain Poisson) when there are too few edges or no
    overdispersion (v ≤ μ), i.e. the data give no evidence of rate heterogeneity.
    """
    if counts.size < min_edges:
        return None
    mu = float(counts.mean())
    var = float(counts.var(ddof=1))
    if mu <= 0 or var <= mu:
        return None
    shape = mu * mu / (var - mu)
    return RatePrior(
        shape=round(shape, 6),
        rate=round(shape / mu, 6),
        dispersion_index=round(var / mu, 6),
        n_edges=int(counts.size),
    )


# ── Per-iteration helpers ─────────────────────────────────────────────────────


def _matrices(
    size: int,
    iu: np.ndarray,
    iv: np.ndarray,
    counts: np.ndarray,
    w_ref: float,
    alpha: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Dense distance and normalised-weight matrices for one iteration."""
    present = counts > 0
    u, v, c = iu[present], iv[present], np.minimum(counts[present], w_ref)

    dist = np.full((size, size), np.inf)
    np.fill_diagonal(dist, 0.0)
    lengths = (w_ref / c) ** alpha
    dist[u, v] = lengths
    dist[v, u] = lengths

    wnorm = np.zeros((size, size))
    wnorm[u, v] = c / w_ref
    wnorm[v, u] = c / w_ref
    return dist, wnorm


def _add_candidate(
    team_dist: np.ndarray,
    team_wnorm: np.ndarray,
    peers: np.ndarray,
    counts: np.ndarray,
    w_ref: float,
    alpha: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Copy the team matrices and fill in the candidate's (last) row and column."""
    dist, wnorm = team_dist.copy(), team_wnorm.copy()
    cand = dist.shape[0] - 1
    present = counts > 0
    p, c = peers[present], np.minimum(counts[present], w_ref)
    dist[cand, p] = dist[p, cand] = (w_ref / c) ** alpha
    wnorm[cand, p] = wnorm[p, cand] = c / w_ref
    return dist, wnorm


def _team_betweenness(dist: np.ndarray) -> np.ndarray:
    """Raw betweenness of every node (dense kernel, or NetworkX for large graphs)."""
    if dist.shape[0] < 3:
        return np.zeros(dist.shape[0])
    if dist.shape[0] <= k.VECTORISED_BETWEENNESS_MAX_NODES:
        return k.betweenness_raw(dist)
    # large graphs: NetworkX avoids the O(n³) memory of the dense kernel
    ref = nx.betweenness_centrality(_graph_from_dist(dist), normalized=False, weight="dist")
    return np.array([ref[i] for i in range(dist.shape[0])])


def _betweenness_delta(dist: np.ndarray, n0: int, bc_without: np.ndarray) -> float:
    """Mean betweenness change of team nodes, normalised over team pairs."""
    if n0 < 3:
        return 0.0
    bc_with = _team_betweenness(dist)[:n0]
    norm = (n0 - 1) * (n0 - 2) / 2.0
    return float(np.mean(bc_with - bc_without) / norm)


def _graph_from_dist(dist: np.ndarray) -> nx.Graph:
    G: nx.Graph = nx.Graph()
    G.add_nodes_from(range(dist.shape[0]))
    rows, cols = np.nonzero(np.isfinite(dist) & (dist > 0))
    for a, b in zip(rows, cols, strict=True):
        if a < b:
            G.add_edge(int(a), int(b), dist=float(dist[a, b]))
    return G


def _mcse(x: np.ndarray) -> float:
    return float(np.std(x, ddof=1) / math.sqrt(x.size)) if x.size > 1 else math.inf


def _metric_samples(s: _Samples, metric: str) -> np.ndarray | None:
    return {
        "closeness_centrality": s.cc,
        "silo_risk_score": s.silo,
        "betweenness_delta": np.asarray(s.bd),
        "time_to_value_weeks": s.ttv,
        "constraint": s.constraint,
        "effective_size": s.eff_size,
        "modularity_delta": s.mod_delta,
        "current_flow_closeness": s.cf_close,
        "current_flow_betweenness_delta": np.asarray(s.cf_bd),
        "congruence_coverage": s.congruence,
    }[metric]


def _dist(samples: np.ndarray) -> MetricDistribution:
    return MetricDistribution(**m.make_distribution(samples))


def _cf_betweenness_delta(
    wnorm: np.ndarray,
    blocks: list[tuple[np.ndarray, np.ndarray]],
    n0: int,
    cfb_without: np.ndarray,
) -> float:
    """Mean current-flow betweenness change of team nodes.

    Reference: ``brokerage.current_flow_betweenness_delta``.
    """
    if n0 < 3:
        return 0.0
    cfb_with = k.current_flow_betweenness(wnorm, blocks)[:n0]
    norm = (n0 - 1) * (n0 - 2) / 2.0
    return float(np.mean(cfb_with - cfb_without) / norm)


def _prob_best(
    ids: list[str], series: list[np.ndarray], better: Literal["higher", "lower"]
) -> dict[str, float]:
    """Share of iterations in which each candidate is best; ties split evenly."""
    stacked = np.vstack(series)  # (candidates, iterations)
    if stacked.shape[1] == 0:
        return dict.fromkeys(ids, 0.0)
    target = stacked.max(axis=0) if better == "higher" else stacked.min(axis=0)
    is_best = stacked == target
    share = (is_best / is_best.sum(axis=0)).mean(axis=1)
    return {cid: round(float(p), 6) for cid, p in zip(ids, share, strict=True)}
