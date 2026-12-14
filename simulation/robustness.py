"""Robustness curve under targeted removal (ADR-010).

Replaces the single "15 % closeness drop" bus-factor threshold with the whole curve.
Engineers are removed one by one, each time the one with the highest weighted
betweenness in the *current* graph (adaptive targeted attack; ties: higher strength,
then id).  After each removal we record

* ``lcc``       — size of the largest connected component / N (original N);
* ``closeness`` — Σ over remaining nodes of Wasserman-Faust closeness / N, divided by
  its value before any removal.

The scores are the Schneider et al. (2011) robustness measure, the area under each
curve:  R = (1/N) Σ_{q=1..N} s(q).  R ∈ [0, ½); a complete graph gives (N−1)/(2N), a
star (N−1)/N².  ``collapse_at`` is the first q with lcc(q) ≤ ½.

    C. M. Schneider et al.  "Mitigation of malicious attacks on networks."
    PNAS 108(10), 2011.

Deterministic (no Monte Carlo): a structural fact about the observed graph.
"""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from simulation.metrics import DISTANCE_ATTR


@dataclass(frozen=True)
class RobustnessCurve:
    order: list[str]  # removal order
    lcc: list[float]  # lcc[q] after q removals, q = 0..N
    closeness: list[float]  # relative mean closeness after q removals, q = 0..N
    auc_lcc: float
    auc_closeness: float
    collapse_at: int | None


def _mean_closeness_sum(G: nx.Graph, distance: str | None) -> float:
    if G.number_of_nodes() <= 1:
        return 0.0
    return float(sum(nx.closeness_centrality(G, distance=distance).values()))


def _next_target(G: nx.Graph, distance: str | None, weight: str) -> object:
    bc = nx.betweenness_centrality(G, normalized=False, weight=distance)
    strength = dict(G.degree(weight=weight))
    return min(G.nodes, key=lambda u: (-round(bc[u], 12), -strength[u], str(u)))


def robustness_curve(
    G: nx.Graph, distance: str | None = DISTANCE_ATTR, weight: str = "weight"
) -> RobustnessCurve:
    """Adaptive betweenness-targeted removal curve of G (see module docstring)."""
    n = G.number_of_nodes()
    if n == 0:
        return RobustnessCurve([], [0.0], [0.0], 0.0, 0.0, None)
    H = G.copy()
    base = _mean_closeness_sum(H, distance)
    order: list[str] = []
    lcc = [max(len(c) for c in nx.connected_components(H)) / n]
    close = [1.0 if base > 0 else 0.0]
    while H.number_of_nodes():
        target = _next_target(H, distance, weight)
        order.append(str(target))
        H.remove_node(target)
        comps = list(nx.connected_components(H))
        lcc.append(max((len(c) for c in comps), default=0) / n)
        close.append(_mean_closeness_sum(H, distance) / base if base > 0 else 0.0)
    collapse = next((q for q, s in enumerate(lcc) if s <= 0.5), None)
    return RobustnessCurve(
        order=order,
        lcc=[round(x, 6) for x in lcc],
        closeness=[round(x, 6) for x in close],
        auc_lcc=round(sum(lcc[1:]) / n, 6),
        auc_closeness=round(sum(close[1:]) / n, 6),
        collapse_at=collapse,
    )
