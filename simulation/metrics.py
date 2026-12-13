"""Graph-theoretic metrics for the STAS simulation engine (reference implementations).

All functions are pure — they take a NetworkX graph and return a scalar.
No I/O, no side effects, no global state.  The Monte Carlo inner loop uses the
vectorised equivalents in ``simulation/kernels.py``; tests assert both agree.

Edge weights are collaboration *strength* (event counts).  Path-based metrics need
*lengths*, so strengths are converted with the Opsahl-Agneessens-Skvoretz (2010)
generalisation, normalised so that every hop costs at least 1 (ADR-006):

    d(e) = (w_ref / min(w_e, w_ref)) ** alpha

* alpha = 0 → plain hop count (weights ignored)
* alpha = 1 → Dijkstra on inverse weight
* w_ref    → reference strength; ties at or above it cost exactly 1.

Closeness centrality (Wasserman-Faust, docs/math/closeness_centrality.tex):

    C_C(v) = ((n_r - 1) / (n - 1)) · ((n_r - 1) / Σ_u d(u, v))

where n = |V|, n_r = number of nodes reachable from v (including v), and the sum is
over all u ≠ v reachable from v.  Because d ≥ 1 per hop, Σ d ≥ n_r - 1, hence
C_C ∈ [0, 1]; an isolated node scores exactly 0.
"""

from __future__ import annotations

import networkx as nx
import numpy as np

DEFAULT_ALPHA = 0.5
DISTANCE_ATTR = "dist"
NORM_WEIGHT_ATTR = "w_norm"

# ── Weight → distance conversion ──────────────────────────────────────────────


def edge_distance(weight: float, w_ref: float, alpha: float = DEFAULT_ALPHA) -> float:
    """Length of an edge with collaboration strength ``weight`` (≥ 1 per hop)."""
    if weight <= 0:
        raise ValueError("edge weight must be positive; absent edges are removed, not zeroed")
    return float((w_ref / min(weight, w_ref)) ** alpha)


def with_distances(
    G: nx.Graph,
    w_ref: float | None = None,
    alpha: float = DEFAULT_ALPHA,
    weight: str = "weight",
) -> nx.Graph:
    """Return a copy of G with ``dist`` and ``w_norm`` edge attributes.

    ``w_ref`` defaults to the largest weight in G.  Edges without a weight
    attribute count as weight 1.
    """
    H = G.copy()
    weights = [float(d.get(weight, 1.0)) for _, _, d in H.edges(data=True)]
    ref = w_ref if w_ref is not None else (max(weights) if weights else 1.0)
    for _, _, d in H.edges(data=True):
        w = float(d.get(weight, 1.0))
        d[DISTANCE_ATTR] = edge_distance(w, ref, alpha)
        d[NORM_WEIGHT_ATTR] = min(w, ref) / ref
    return H


# ── Closeness centrality ──────────────────────────────────────────────────────


def closeness_centrality(G: nx.Graph, v: object, distance: str | None = None) -> float:
    """Wasserman-Faust closeness of v, in [0, 1].

    ``distance`` names an edge attribute holding lengths ≥ 1 (see ``with_distances``);
    None means hop count.
      - 1.0 for a node at distance 1 from every other node
      - 0.0 for an isolated node
    """
    if v not in G:
        return 0.0

    if distance is None:
        lengths = nx.single_source_shortest_path_length(G, v)
    else:
        lengths = nx.single_source_dijkstra_path_length(G, v, weight=distance)
    reachable = [d for u, d in lengths.items() if u != v]

    n = G.number_of_nodes()
    if not reachable or n <= 1:
        return 0.0

    total = float(sum(reachable))
    if total <= 0.0:
        return 0.0

    r = len(reachable)  # = n_r - 1
    return (r / (n - 1)) * (r / total)


# ── Betweenness centrality delta ──────────────────────────────────────────────


def betweenness_centrality_delta(
    G_with: nx.Graph, v: object, distance: str | None = None
) -> float:
    """Change in mean betweenness of the existing nodes after v is inserted.

    Both graphs are normalised by the same factor — the number of pairs among the
    n0 existing nodes, (n0-1)(n0-2)/2 — so an isolated v gives exactly 0.

    negative → v relieves existing bottlenecks (knowledge flows more freely)
    positive → existing nodes carry more shortest paths (v adds load through them)
    """
    if v not in G_with:
        return 0.0

    G_without = G_with.copy()
    G_without.remove_node(v)
    n0 = G_without.number_of_nodes()
    if n0 < 3:
        return 0.0

    bc_without = nx.betweenness_centrality(G_without, normalized=False, weight=distance)
    bc_with = nx.betweenness_centrality(G_with, normalized=False, weight=distance)

    peers = list(G_without.nodes)
    norm = (n0 - 1) * (n0 - 2) / 2.0
    delta = np.mean([bc_with[u] - bc_without[u] for u in peers]) / norm
    return float(delta)


# ── Silo risk score ───────────────────────────────────────────────────────────


def average_weighted_clustering(G: nx.Graph, norm_weight: str | None = None) -> float:
    """Mean Onnela clustering, using pre-normalised weights in [0, 1].

    Unlike ``nx.average_clustering(weight=...)`` it does not rescale by the graph's
    own maximum weight, so two graphs normalised against the same ``w_ref`` are
    comparable.  ``norm_weight=None`` gives the unweighted coefficient.
    """
    nodes = list(G.nodes)
    if not nodes:
        return 0.0

    def w(a: object, b: object) -> float:
        return 1.0 if norm_weight is None else float(G[a][b].get(norm_weight, 1.0))

    total = 0.0
    for i in nodes:
        nbrs = [j for j in G.neighbors(i) if j != i]
        k = len(nbrs)
        if k < 2:
            continue
        tri = 0.0
        for a_idx, j in enumerate(nbrs):
            for l in nbrs[a_idx + 1 :]:  # noqa: E741
                if G.has_edge(j, l):
                    tri += (w(i, j) * w(j, l) * w(l, i)) ** (1.0 / 3.0)
        total += 2.0 * tri / (k * (k - 1))
    return total / len(nodes)


def silo_risk_score(G_with: nx.Graph, v: object, norm_weight: str | None = None) -> float:
    """Change in mean weighted clustering after inserting v.

    Adding a bridge node that spans clusters lowers the average (good — breaks
    silos).  Adding a node that only connects inside one cluster raises it.

      positive → candidate reinforces silos (risk)
      negative → candidate bridges clusters (benefit)
    """
    if v not in G_with:
        return 0.0

    G_without = G_with.copy()
    G_without.remove_node(v)
    if G_without.number_of_nodes() < 2:
        return 0.0

    before = average_weighted_clustering(G_without, norm_weight)
    after = average_weighted_clustering(G_with, norm_weight)
    return float(after - before)


# ── Time-to-value estimate ────────────────────────────────────────────────────


def time_to_value_estimate(closeness: float) -> float:
    """Heuristic: weeks before the candidate becomes a productive knowledge node.

    Applied per Monte Carlo sample (never to the mean: the function is convex,
    so TTV(mean C_C) underestimates mean TTV — Jensen's inequality).

      C_C = 1.0 → 2 weeks,  0.5 → 4 weeks,  0.1 → 20 weeks,  0.0 → 52 weeks (cap)

    Formula: ttv = 2.0 / max(C_C, 1/26).  Uncalibrated — see ADR-019.
    """
    clamped = max(float(closeness), 1.0 / 26.0)
    return round(2.0 / clamped, 1)


# ── Distribution helpers ──────────────────────────────────────────────────────


def make_distribution(samples: np.ndarray) -> dict:
    """Convert a 1-D numpy array of samples into a MetricDistribution dict.

    ``ci_95`` is the normal-approximation interval for the *mean* and ``mcse`` its
    Monte Carlo standard error; ``percentiles`` describe the spread of the outcome
    itself.  ``percentile_mcse`` are bootstrap standard errors of the p5 / p95
    estimates (fixed bootstrap seed, so the summary stays deterministic): the
    tails rest on few samples and are much noisier than the mean.
    """
    n = len(samples)
    if n == 0:
        return {
            "mean": 0.0,
            "std": 0.0,
            "ci_95": (0.0, 0.0),
            "percentiles": {"p5": 0.0, "p25": 0.0, "p50": 0.0, "p75": 0.0, "p95": 0.0},
            "n_samples": 0,
            "mcse": 0.0,
            "percentile_mcse": {"p5": 0.0, "p95": 0.0},
        }

    mean = float(np.mean(samples))
    std = float(np.std(samples, ddof=1)) if n > 1 else 0.0
    mcse = std / (n**0.5)
    margin = 1.96 * mcse
    p5, p25, p50, p75, p95 = np.percentile(samples, [5, 25, 50, 75, 95])
    pct_mcse = _bootstrap_percentile_se(samples) if n > 1 else (0.0, 0.0)

    return {
        "mean": round(mean, 6),
        "std": round(std, 6),
        "ci_95": (round(mean - margin, 6), round(mean + margin, 6)),
        "percentiles": {
            "p5": round(float(p5), 6),
            "p25": round(float(p25), 6),
            "p50": round(float(p50), 6),
            "p75": round(float(p75), 6),
            "p95": round(float(p95), 6),
        },
        "n_samples": n,
        "mcse": round(mcse, 6),
        "percentile_mcse": {"p5": round(pct_mcse[0], 6), "p95": round(pct_mcse[1], 6)},
    }


def _bootstrap_percentile_se(samples: np.ndarray, n_boot: int = 200) -> tuple[float, float]:
    """Bootstrap standard errors of the 5th and 95th percentile estimates."""
    rng = np.random.default_rng(0)  # fixed: summaries must be deterministic
    resampled = rng.choice(samples, size=(n_boot, samples.size), replace=True)
    p5, p95 = np.percentile(resampled, [5, 95], axis=1)
    return float(np.std(p5, ddof=1)), float(np.std(p95, ddof=1))
