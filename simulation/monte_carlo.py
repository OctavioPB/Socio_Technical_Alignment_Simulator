"""Monte Carlo simulation engine — the core value of STAS.

Treat this file like financial modelling code: determinism and correctness
come before cleverness.

Simulation invariants (all enforced by tests in simulation/tests/):
  1. Same snapshot + candidate + seed (+ engine version) → identical SimulationResult
     (apart from the random ``result_id``).  Nodes and edges are put in canonical
     order, so the order in which Neo4j returns them does not matter.
  2. Every metric output is a distribution with a 95% CI and percentiles.
  3. The candidate node is added to a COPY of the graph.  The live Neo4j graph is
     never touched by the engine.
  4. Each iteration samples every edge count from Poisson(λ = base weight).
     A sampled count of 0 REMOVES the edge for that iteration, so the topology —
     not only the weights — varies (ADR-006).  This is what gives closeness,
     silo risk and betweenness a real spread.
  5. Path metrics use lengths d = (w_ref / min(w, w_ref)) ** alpha ≥ 1 (strong
     collaboration = short path), with w_ref the largest base weight of the run.
  6. Iteration i draws from its own generator, spawned from SeedSequence(seed).
     Team edges are drawn before candidate edges, so the team's perturbation in
     iteration i does not depend on the candidate (needed for paired A/B, ADR-007).

Performance contract: 1,000 iterations on a 50-node graph < 2 seconds
(simulation/tests/test_monte_carlo.py::TestPerformance).  The inner loop uses the
vectorised kernels in simulation/kernels.py; exact betweenness is the most
expensive metric, so it is computed on an evenly spaced subsample of iterations
(``betweenness_samples``, reported as ``n_samples``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import networkx as nx
import numpy as np

from simulation import kernels as k
from simulation import metrics as m
from simulation.models import MetricDistribution, SimulationResult, SkillGapMatch

if TYPE_CHECKING:
    from apps.api.models.graph_models import CandidateInsert, GraphSnapshot

ENGINE_VERSION = "2.0.0"
DEFAULT_BETWEENNESS_SAMPLES = 100


class SimulationEngine:
    """Stateless Monte Carlo engine.  Safe to share across async requests."""

    def run(
        self,
        snapshot: GraphSnapshot,
        candidate: CandidateInsert,
        n_iterations: int = 1_000,
        seed: int = 42,
        progress_callback: Callable[[float, int], None] | None = None,
        alpha: float = m.DEFAULT_ALPHA,
        betweenness_samples: int = DEFAULT_BETWEENNESS_SAMPLES,
    ) -> SimulationResult:
        """Run the full Monte Carlo simulation.

        Args:
            snapshot:            Frozen team graph (from Neo4j, never modified).
            candidate:           Candidate to insert and evaluate.
            n_iterations:        How many Monte Carlo samples to draw.
            seed:                RNG seed — same seed + inputs → identical output.
            progress_callback:   Optional fn(pct_complete, iterations_done), called
                                 every 100 iterations.  Used by the SSE stream.
            alpha:               Weight→distance exponent (0 = hop count, 1 = 1/w).
            betweenness_samples: Max iterations on which exact betweenness is computed.
        """
        # ── Canonical structure ──────────────────────────────────────────────
        G_team = self._build_base_graph(snapshot)
        team_ids = sorted(G_team.nodes, key=str)
        n0 = len(team_ids)
        index = {node_id: i for i, node_id in enumerate(team_ids)}
        cand = n0  # candidate is always the last index
        size = n0 + 1

        team_edges = sorted(
            (min(index[u], index[v]), max(index[u], index[v]), float(d["weight"]))
            for u, v, d in G_team.edges(data=True)
            if u != v and float(d["weight"]) > 0
        )
        candidate_edges = self._compute_candidate_edges(G_team, candidate)
        cand_peers = sorted(candidate_edges, key=str)

        iu = np.array([e[0] for e in team_edges] + [index[p] for p in cand_peers], dtype=int)
        iv = np.array([e[1] for e in team_edges] + [cand] * len(cand_peers), dtype=int)
        lam = np.array(
            [e[2] for e in team_edges] + [float(candidate_edges[p]) for p in cand_peers]
        )
        n_team_edges = len(team_edges)
        w_ref = float(lam.max()) if lam.size else 1.0

        # ── Sampling plan ────────────────────────────────────────────────────
        children = np.random.SeedSequence(seed).spawn(n_iterations)
        if betweenness_samples >= n_iterations:
            bc_iters = set(range(n_iterations))
        else:
            bc_iters = set(
                np.linspace(0, n_iterations - 1, max(betweenness_samples, 1)).round().astype(int)
            )

        cc_samples = np.empty(n_iterations)
        silo_samples = np.empty(n_iterations)
        ttv_samples = np.empty(n_iterations)
        bd_samples: list[float] = []
        cand_weight_sum = np.zeros(len(cand_peers))
        cand_present_count = np.zeros(len(cand_peers))

        _report_every = 100

        # ── Monte Carlo loop ─────────────────────────────────────────────────
        for i in range(n_iterations):
            rng = np.random.default_rng(children[i])
            counts = rng.poisson(lam).astype(float)  # team edges first, then candidate
            dist, wnorm = self._matrices(size, iu, iv, counts, w_ref, alpha)

            cc = k.closeness_wf(k.shortest_paths(dist, source=cand), cand)
            cc_samples[i] = cc
            ttv_samples[i] = m.time_to_value_estimate(cc)
            silo_samples[i] = (
                k.average_weighted_clustering(wnorm)
                - k.average_weighted_clustering(wnorm[:n0, :n0])
                if n0 >= 2
                else 0.0
            )
            if i in bc_iters:
                bd_samples.append(self._betweenness_delta(dist, n0))

            cand_counts = counts[n_team_edges:]
            cand_weight_sum += cand_counts
            cand_present_count += cand_counts > 0

            if progress_callback and (i + 1) % _report_every == 0:
                progress_callback((i + 1) / n_iterations, i + 1)

        # ── Candidate edge summary ───────────────────────────────────────────
        topology_change_map = {
            f"{candidate.id}->{peer}": round(float(cand_weight_sum[j] / n_iterations), 6)
            for j, peer in enumerate(cand_peers)
        }
        edge_presence = {
            f"{candidate.id}->{peer}": round(float(cand_present_count[j] / n_iterations), 6)
            for j, peer in enumerate(cand_peers)
        }

        return SimulationResult(
            candidate_id=candidate.id,
            snapshot_id=snapshot.snapshot_id,
            n_iterations=n_iterations,
            seed=seed,
            engine_version=ENGINE_VERSION,
            distance_alpha=alpha,
            closeness_centrality=MetricDistribution(**m.make_distribution(cc_samples)),
            betweenness_delta=MetricDistribution(
                **m.make_distribution(np.asarray(bd_samples))
            ),
            silo_risk_score=MetricDistribution(**m.make_distribution(silo_samples)),
            time_to_value_weeks=MetricDistribution(**m.make_distribution(ttv_samples)),
            knowledge_gap_coverage=self._skill_gap_coverage(snapshot, candidate),
            topology_change_map=topology_change_map,
            edge_presence=edge_presence,
        )

    # ── Per-iteration helpers ─────────────────────────────────────────────────

    @staticmethod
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

    @staticmethod
    def _betweenness_delta(dist: np.ndarray, n0: int) -> float:
        """Mean betweenness change of team nodes, normalised over team pairs."""
        if n0 < 3:
            return 0.0
        if dist.shape[0] <= k.VECTORISED_BETWEENNESS_MAX_NODES:
            bc_with = k.betweenness_raw(dist)[:n0]
            bc_without = k.betweenness_raw(dist[:n0, :n0])
        else:  # large graphs: NetworkX avoids the O(n³) memory of the dense kernel
            G_with = _graph_from_dist(dist)
            G_without = G_with.subgraph(range(n0))
            ref_with = nx.betweenness_centrality(G_with, normalized=False, weight="dist")
            ref_without = nx.betweenness_centrality(G_without, normalized=False, weight="dist")
            bc_with = np.array([ref_with[i] for i in range(n0)])
            bc_without = np.array([ref_without[i] for i in range(n0)])
        norm = (n0 - 1) * (n0 - 2) / 2.0
        return float(np.mean(bc_with - bc_without) / norm)

    # ── Graph construction helpers ────────────────────────────────────────────

    @staticmethod
    def _build_base_graph(snapshot: GraphSnapshot) -> nx.Graph:
        """Convert a GraphSnapshot into an undirected NetworkX graph (summed weights)."""
        G: nx.Graph = nx.Graph()
        for node in snapshot.nodes:
            G.add_node(node.id, skills=node.skills, team=node.team)
        for edge in snapshot.edges:
            if G.has_edge(edge.source_id, edge.target_id):
                G[edge.source_id][edge.target_id]["weight"] += float(edge.weight)
            else:
                G.add_edge(edge.source_id, edge.target_id, weight=float(edge.weight))
        return G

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


def _graph_from_dist(dist: np.ndarray) -> nx.Graph:
    G: nx.Graph = nx.Graph()
    G.add_nodes_from(range(dist.shape[0]))
    rows, cols = np.nonzero(np.isfinite(dist) & (dist > 0))
    for a, b in zip(rows, cols, strict=True):
        if a < b:
            G.add_edge(int(a), int(b), dist=float(dist[a, b]))
    return G
