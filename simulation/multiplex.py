"""Multiplex, time-decayed collaboration model (ADR-009).

The four collaboration relationship types are kept as separate *layers*:

    =============  ====================  ==========================================
    layer          relationship          role
    =============  ====================  ==========================================
    ``review``     REVIEWS_PR_OF         knowledge flow (affinity)
    ``help``       RESOLVES_DOUBT_FOR    knowledge flow (affinity)
    ``pair``       PAIR_PROGRAMS_WITH    strong affinity
    ``dependency`` BLOCKS_TICKET_OF      coordination requirement — NOT affinity
    =============  ====================  ==========================================

**Affinity graph.** The path and clustering metrics (closeness, betweenness, silo
risk; ADR-006) run on one undirected graph whose edge weight is

    w_ij = Σ_layer c_layer · s_ij^layer      over review, help, pair

with per-layer coefficients ``c`` (default 1 / 1 / 2). ``dependency`` never enters
it: being blocked by someone is not a tie. ``affinity_graph`` is the ONE builder of
that graph; the simulation engine, attrition / risk analysis and the centrality
endpoint all use it.

**Decay.** The strength of a relationship ``s_ij`` is its time-decayed event count

    s_ij(t) = Σ_events exp(−(t − t_e) / τ_layer)

(τ default 90 days per layer; ``None`` = no decay, plain count). For a steady
rate λ per day, s → λτ: a decayed strength is an *effective count* over a window of
about τ days, which is what the engine's Gamma-Poisson model (ADR-007) samples.
``GraphService`` computes it in Cypher from the ADR-008 interaction log and puts
it on ``GraphEdge.decayed_weight``; edges without it fall back to ``weight``.
τ is a hypothesis, to be tuned by backtest (``tau_backtest``; ADR-019).

Read-only diagnostics:

* ``multiplex_pagerank`` — versatility (De Domenico et al., Nature Comms 6:6868):
  PageRank on the supra-adjacency matrix, summed over each node's layer replicas,
  next to PageRank on the aggregated graph, to flag people whose importance the
  merged graph hides.
* ``temporal_reachability`` — earliest arrival over time-respecting paths (Holme &
  Saramäki): how long information from one engineer takes to reach each other one.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import networkx as nx
import numpy as np
from scipy import sparse
from scipy.stats import rankdata

LAYER_OF: dict[str, str] = {
    "REVIEWS_PR_OF": "review",
    "RESOLVES_DOUBT_FOR": "help",
    "PAIR_PROGRAMS_WITH": "pair",
    "BLOCKS_TICKET_OF": "dependency",
}
RELATIONSHIP_OF: dict[str, str] = {layer: rel for rel, layer in LAYER_OF.items()}
LAYERS: tuple[str, ...] = ("review", "help", "pair", "dependency")
AFFINITY_LAYERS: tuple[str, ...] = ("review", "help", "pair")
DEFAULT_TAU_DAYS = 90.0
_SECONDS_PER_DAY = 86_400.0

Pair = tuple[str, str]  # undirected pair, (min, max)


def _default_coefficients() -> dict[str, float]:
    return {"review": 1.0, "help": 1.0, "pair": 2.0}


def _default_taus() -> dict[str, float | None]:
    return dict.fromkeys(LAYERS, DEFAULT_TAU_DAYS)


@dataclass(frozen=True)
class MultiplexConfig:
    """Model parameters of the collaboration graph (versioned with each result)."""

    coefficients: Mapping[str, float] = field(default_factory=_default_coefficients)
    tau_days: Mapping[str, float | None] = field(default_factory=_default_taus)

    def __post_init__(self) -> None:
        unknown = set(self.coefficients) - set(AFFINITY_LAYERS)
        if unknown:
            raise ValueError(
                f"only affinity layers {AFFINITY_LAYERS} take coefficients, got {sorted(unknown)}"
            )
        if any(c < 0 for c in self.coefficients.values()):
            raise ValueError("layer coefficients must be ≥ 0")
        if set(self.tau_days) - set(LAYERS):
            raise ValueError(f"tau_days keys must be layers {LAYERS}")
        if any(t is not None and t <= 0 for t in self.tau_days.values()):
            raise ValueError("tau_days must be > 0, or None for no decay")

    @classmethod
    def with_tau(cls, tau_days: float | None, **kwargs: Any) -> MultiplexConfig:
        """One τ for every layer; ``None`` or ≤ 0 disables decay."""
        tau = tau_days if tau_days and tau_days > 0 else None
        return cls(tau_days=dict.fromkeys(LAYERS, tau), **kwargs)

    @property
    def decays(self) -> bool:
        return any(t is not None for t in self.tau_days.values())

    def coefficient(self, layer: str) -> float:
        return float(self.coefficients.get(layer, 0.0))

    def tau_by_relationship(self) -> dict[str, float | None]:
        """τ keyed by Neo4j relationship type (for the Cypher decay query)."""
        return {rel: self.tau_days.get(layer) for rel, layer in LAYER_OF.items()}

    def as_dict(self) -> dict[str, Any]:
        return {
            "coefficients": {k: float(v) for k, v in sorted(self.coefficients.items())},
            "tau_days": dict(sorted(self.tau_days.items())),
        }


DEFAULT_CONFIG = MultiplexConfig()


# ── Decay ─────────────────────────────────────────────────────────────────────


def decay_factor(age_days: float, tau_days: float | None) -> float:
    """exp(−age / τ); events in the future of the reference time count as fresh."""
    if tau_days is None:
        return 1.0
    return math.exp(-max(0.0, age_days) / tau_days)


def decayed_weight(
    event_times: Iterable[datetime], reference: datetime, tau_days: float | None
) -> float:
    """Σ exp(−(reference − t_e) / τ) over events at or before ``reference``."""
    return float(
        sum(
            decay_factor((reference - t).total_seconds() / _SECONDS_PER_DAY, tau_days)
            for t in event_times
            if t <= reference
        )
    )


# ── Layers and the affinity graph ─────────────────────────────────────────────


def _pair(u: str, v: str) -> Pair:
    return (u, v) if u <= v else (v, u)


def edge_strength(edge: Any) -> float:
    """Decayed strength when the snapshot carries it, else the raw weight."""
    decayed = getattr(edge, "decayed_weight", None)
    return float(decayed if decayed is not None else edge.weight)


def layer_weights(edges: Iterable[Any]) -> dict[str, dict[Pair, float]]:
    """Undirected per-layer strengths: {layer: {(u, v): Σ strength}} (both directions).

    Relationship types outside the four layers (e.g. SHARES_DOMAIN_WITH) are ignored.
    """
    layers: dict[str, dict[Pair, float]] = {layer: defaultdict(float) for layer in LAYERS}
    for e in edges:
        layer = LAYER_OF.get(e.relationship)
        if layer is None or e.source_id == e.target_id:
            continue
        s = edge_strength(e)
        if s > 0:
            layers[layer][_pair(e.source_id, e.target_id)] += s
    return {layer: dict(w) for layer, w in layers.items()}


_NODE_ATTRS = ("name", "skills", "seniority", "team")


def _add_nodes(G: nx.Graph, nodes: Iterable[Any]) -> None:
    for node in nodes:
        G.add_node(
            node.id, **{a: getattr(node, a) for a in _NODE_ATTRS if hasattr(node, a)}
        )


def affinity_graph(snapshot: Any, config: MultiplexConfig = DEFAULT_CONFIG) -> nx.Graph:
    """Undirected affinity graph of a snapshot: ``weight`` = Σ c_layer · strength.

    Edges with zero affinity (e.g. dependency-only pairs) are absent, never zero.
    Edges to engineers outside ``snapshot.nodes`` are dropped.
    """
    G: nx.Graph = nx.Graph()
    _add_nodes(G, snapshot.nodes)
    total: dict[Pair, float] = defaultdict(float)
    for layer, weights in layer_weights(snapshot.edges).items():
        c = config.coefficient(layer)
        if c <= 0:
            continue
        for pair, w in weights.items():
            total[pair] += c * w
    for (u, v), w in sorted(total.items()):
        if w > 0 and u in G and v in G:
            G.add_edge(u, v, weight=w)
    return G


def layer_graphs(snapshot: Any) -> dict[str, nx.Graph]:
    """One undirected graph per layer (all with the snapshot's nodes)."""
    graphs: dict[str, nx.Graph] = {}
    for layer, weights in layer_weights(snapshot.edges).items():
        G: nx.Graph = nx.Graph()
        _add_nodes(G, snapshot.nodes)
        for (u, v), w in sorted(weights.items()):
            if u in G and v in G:
                G.add_edge(u, v, weight=w)
        graphs[layer] = G
    return graphs


# ── Versatility (multiplex PageRank) ──────────────────────────────────────────


def _pagerank(M: sparse.csr_matrix, damping: float, tol: float = 1e-12) -> np.ndarray:
    """PageRank of a non-negative weighted adjacency matrix (dangling → uniform)."""
    n = M.shape[0]
    out = np.asarray(M.sum(axis=1), dtype=float).ravel()
    inv = np.divide(1.0, out, out=np.zeros_like(out), where=out > 0)
    P_t = (sparse.diags(inv) @ M).T.tocsr()  # column-stochastic transpose
    dangling = out == 0
    x = np.full(n, 1.0 / n)
    for _ in range(1000):
        x_new = damping * (P_t @ x + x[dangling].sum() / n) + (1.0 - damping) / n
        if np.abs(x_new - x).sum() < tol:
            x = x_new
            break
        x = x_new
    return x / x.sum()


@dataclass(frozen=True)
class Versatility:
    nodes: list[str]
    layers: list[str]  # layers with at least one edge
    coupling: float  # inter-layer weight ω
    versatility: dict[str, float]  # multiplex PageRank, summed over replicas
    aggregate: dict[str, float]  # PageRank on the summed (merged) graph


def multiplex_pagerank(
    nodes: list[str],
    layers: Mapping[str, Mapping[Pair, float]],
    damping: float = 0.85,
    coupling: float | None = None,
) -> Versatility:
    """Versatility of each node and, for contrast, PageRank of the merged graph.

    Supra-adjacency: each non-empty layer is a block on the diagonal; every node's
    replicas are connected across layers with weight ω (default: the mean
    intra-layer edge weight, so rescaling all weights changes nothing).
    """
    index = {v: i for i, v in enumerate(nodes)}
    n = len(nodes)
    active = [
        layer
        for layer in sorted(layers)
        if any(u in index and v in index and w > 0 for (u, v), w in layers[layer].items())
    ]
    if n == 0:
        return Versatility([], [], 0.0, {}, {})
    if not active:
        uniform = dict.fromkeys(nodes, 1.0 / n)
        return Versatility(list(nodes), [], 0.0, uniform, dict(uniform))

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    merged_rows: list[int] = []
    merged_cols: list[int] = []
    merged_vals: list[float] = []
    intra: list[float] = []
    for k, layer in enumerate(active):
        off = k * n
        for (u, v), w in layers[layer].items():
            if u not in index or v not in index or w <= 0:
                continue
            i, j = index[u], index[v]
            rows += [off + i, off + j]
            cols += [off + j, off + i]
            vals += [float(w), float(w)]
            merged_rows += [i, j]
            merged_cols += [j, i]
            merged_vals += [float(w), float(w)]
            intra.append(float(w))

    L = len(active)
    omega = float(coupling if coupling is not None else np.mean(intra))
    if L > 1 and omega > 0:
        for a in range(L):
            for b in range(L):
                if a != b:
                    rows += [a * n + i for i in range(n)]
                    cols += [b * n + i for i in range(n)]
                    vals += [omega] * n

    supra = sparse.csr_matrix((vals, (rows, cols)), shape=(L * n, L * n))
    x = _pagerank(supra, damping)
    vers = x.reshape(L, n).sum(axis=0)

    merged = sparse.csr_matrix((merged_vals, (merged_rows, merged_cols)), shape=(n, n))
    agg = _pagerank(merged, damping)
    return Versatility(
        nodes=list(nodes),
        layers=active,
        coupling=omega,
        versatility={v: float(vers[i]) for v, i in index.items()},
        aggregate={v: float(agg[i]) for v, i in index.items()},
    )


def ranks(scores: Mapping[str, float]) -> dict[str, int]:
    """1 = highest score; ties broken by id for determinism."""
    order = sorted(scores, key=lambda v: (-scores[v], v))
    return {v: i + 1 for i, v in enumerate(order)}


# ── Temporal reachability ─────────────────────────────────────────────────────


def temporal_reachability(
    contacts: Iterable[tuple[str, str, datetime]],
    source: str,
    start: datetime,
    end: datetime | None = None,
) -> dict[str, datetime]:
    """Earliest arrival time at each node of information leaving ``source`` at ``start``.

    A contact (u, v, t) is an interaction, usable in both directions, at time t.
    Paths must be time-respecting (non-decreasing times); contacts at the same
    instant can be chained.  Unreached nodes are absent.
    """
    by_time: dict[datetime, list[tuple[str, str]]] = defaultdict(list)
    for u, v, t in contacts:
        if t >= start and (end is None or t <= end) and u != v:
            by_time[t].append((u, v))

    arrival = {source: start}
    for t in sorted(by_time):
        changed = True
        while changed:  # chain contacts that share this instant
            changed = False
            for u, v in by_time[t]:
                for a, b in ((u, v), (v, u)):
                    if a in arrival and b not in arrival:
                        arrival[b] = t
                        changed = True
    return arrival


# ── τ backtest (ADR-019 harness input) ────────────────────────────────────────


def tau_backtest(
    contacts: Iterable[tuple[str, str, datetime]],
    nodes: Iterable[str],
    cutoff: datetime,
    horizon_days: float = 90.0,
    taus: Iterable[float | None] = (30.0, 90.0, 180.0, None),
) -> dict[str, float | None]:
    """How well decayed strength at ``cutoff`` predicts which pairs interact next.

    For each τ, every pair of ``nodes`` is scored by its decayed strength at
    ``cutoff`` and labelled by whether it has ≥ 1 contact in
    ``(cutoff, cutoff + horizon]``.  Returns the ROC AUC per τ (``"inf"`` for no
    decay), or None when the horizon has only positives or only negatives.
    """
    members = sorted(set(nodes))
    member_set = set(members)
    past: dict[Pair, list[datetime]] = defaultdict(list)
    future: set[Pair] = set()
    horizon_end = cutoff.timestamp() + horizon_days * _SECONDS_PER_DAY
    for u, v, t in contacts:
        if u == v or u not in member_set or v not in member_set:
            continue
        p = _pair(u, v)
        if t <= cutoff:
            past[p].append(t)
        elif t.timestamp() <= horizon_end:
            future.add(p)

    pairs = [(a, b) for i, a in enumerate(members) for b in members[i + 1 :]]
    labels = np.array([p in future for p in pairs])
    report: dict[str, float | None] = {}
    for tau in taus:
        key = "inf" if tau is None else f"{tau:g}"
        n_pos = int(labels.sum())
        n_neg = len(labels) - n_pos
        if n_pos == 0 or n_neg == 0:
            report[key] = None
            continue
        scores = np.array([decayed_weight(past.get(p, []), cutoff, tau) for p in pairs])
        r = rankdata(scores)  # ties get their average rank
        auc = (r[labels].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)
        report[key] = round(float(auc), 6)
    return report
