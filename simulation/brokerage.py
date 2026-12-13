"""Brokerage and diffusion metrics (ADR-010) — NetworkX reference implementations.

Pure functions, no I/O.  The Monte Carlo loop uses the vectorised equivalents in
``simulation/kernels.py``; ``simulation/tests/test_kernels.py`` keeps them equal.

Weights
-------
All functions here take *strengths* (never lengths), and use them the way each
metric is defined:

* Burt's constraint / effective size use **proportional tie strength**
  p_ij = w_ij / Σ_k w_ik, so they are scale-invariant.
* Modularity uses strengths as the adjacency weights.
* Current-flow metrics treat a strength as an electrical **conductance**: a strong
  tie is a low resistance.  This is not a path algorithm (CLAUDE.md forbids strengths
  as ``weight=`` only for shortest-path algorithms); conductance is the correct role.
  With ``w_norm = min(w, w_ref)/w_ref`` as conductance the resistance of an edge is
  ``1/w_norm``, i.e. the ADR-006 length at alpha = 1.  On a tree the effective
  resistance therefore equals the alpha = 1 path length.

Graphs passed in are the ADR-009 affinity graph (``simulation.multiplex``), so the
dependency layer is never a tie here either.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping

import networkx as nx
import numpy as np

# The partition used by Δmodularity is frozen per snapshot: Louvain with this seed on
# the base (unperturbed) team graph, nodes in canonical order.
PARTITION_SEED = 0
NEW_COMMUNITY = -1


# ── Burt's structural holes ────────────────────────────────────────────────────


def burt_constraint(G: nx.Graph, v: Hashable, weight: str | None = "weight") -> float:
    """Burt's constraint of v, C_v = Σ_j (p_vj + Σ_q p_vq p_qj)².

    Lower = more brokerage (v's contacts are not connected to each other).  1 for a
    node with a single contact.  An isolated node has no contacts; constraint is
    undefined there and we return 1.0 (no brokerage opportunity at all).
    """
    if v not in G or not any(u != v for u in G[v]):
        return 1.0
    return float(nx.constraint(G, nodes=[v], weight=weight)[v])


def effective_size(G: nx.Graph, v: Hashable, weight: str | None = "weight") -> float:
    """Burt's effective size of v's ego network: non-redundant contacts.

    Equals the degree when no two contacts are tied; lower when they are.  0 for an
    isolated node (NetworkX returns NaN there).
    """
    if v not in G or not any(u != v for u in G[v]):
        return 0.0
    return float(nx.effective_size(G, nodes=[v], weight=weight)[v])


# ── Modularity of a frozen partition ───────────────────────────────────────────


def freeze_partition(
    G: nx.Graph, weight: str | None = "weight", seed: int = PARTITION_SEED
) -> dict[Hashable, int]:
    """Louvain communities of G, as node → label (labels ordered by smallest node).

    Deterministic for a given graph: nodes and edges are inserted in sorted order
    before Louvain runs, so the order Neo4j returned them in does not matter.
    """
    H = nx.Graph()
    H.add_nodes_from(sorted(G.nodes, key=str))
    H.add_edges_from(
        sorted(
            ((min(u, v, key=str), max(u, v, key=str), d) for u, v, d in G.edges(data=True)),
            key=lambda e: (str(e[0]), str(e[1])),
        )
    )
    if H.number_of_edges() == 0:
        return {node: i for i, node in enumerate(H.nodes)}
    communities = nx.community.louvain_communities(H, weight=weight, seed=seed)
    ordered = sorted((sorted(c, key=str) for c in communities), key=lambda c: str(c[0]))
    return {node: label for label, members in enumerate(ordered) for node in members}


def modularity(
    G: nx.Graph, partition: Mapping[Hashable, int], weight: str | None = "weight"
) -> float:
    """Newman modularity of ``partition`` (node → label) on weighted G (0 without edges)."""
    if G.number_of_edges() == 0:
        return 0.0
    groups: dict[int, set[Hashable]] = {}
    for node in G.nodes:
        groups.setdefault(partition[node], set()).add(node)
    return float(nx.community.modularity(G, groups.values(), weight=weight))


def candidate_community(
    G_with: nx.Graph,
    v: Hashable,
    partition: Mapping[Hashable, int],
    weight: str | None = "weight",
) -> int:
    """The community v joins: the one that maximises modularity (a Louvain move).

    Options are every existing label and a new singleton community
    (``NEW_COMMUNITY``); ties go to the singleton, then to the smallest label.
    """
    labels = sorted({partition[u] for u in G_with.nodes if u != v})
    best_label, best_q = NEW_COMMUNITY, modularity(G_with, {**partition, v: NEW_COMMUNITY}, weight)
    for label in labels:
        q = modularity(G_with, {**partition, v: label}, weight)
        if q > best_q + 1e-12:
            best_label, best_q = label, q
    return best_label


def modularity_delta(
    G_with: nx.Graph,
    v: Hashable,
    partition: Mapping[Hashable, int],
    weight: str | None = "weight",
) -> float:
    """Change in modularity of the frozen team partition when v joins.

    v joins the community that maximises modularity (``candidate_community``).

      positive → v strengthens the existing group structure (reinforces silos)
      negative → v's ties cross groups (bridges silos)
      0        → v is isolated

    The partition is fixed: only v's own membership is chosen, nobody else moves.
    """
    if v not in G_with:
        return 0.0
    G_without = G_with.copy()
    G_without.remove_node(v)
    label = candidate_community(G_with, v, partition, weight)
    after = modularity(G_with, {**partition, v: label}, weight)
    return after - modularity(G_without, partition, weight)


# ── Current-flow (random-walk) centrality ──────────────────────────────────────


def current_flow_closeness(
    G: nx.Graph, v: Hashable, conductance: str | None = "weight"
) -> float:
    """Information (current-flow) closeness of v, Wasserman-Faust style.

        CFC(v) = (r / (n − 1)) · (r / Σ_u R(u, v))

    R is the effective resistance with the given conductances, the sum runs over the
    r nodes of v's component other than v, and n = |V|.  On a connected graph this
    is (n − 1) times NetworkX's ``current_flow_closeness_centrality``.  Unlike geodesic
    closeness it rewards *redundant* paths: two parallel unit ties halve R.
    """
    if v not in G or G.number_of_nodes() <= 1:
        return 0.0
    comp = G.subgraph(nx.node_connected_component(G, v)).copy()
    r = comp.number_of_nodes() - 1
    if r == 0:
        return 0.0
    raw = nx.current_flow_closeness_centrality(comp, weight=conductance)[v]  # 1 / Σ R
    return float((r / (G.number_of_nodes() - 1)) * r * raw)


def current_flow_betweenness(
    G: nx.Graph, conductance: str | None = "weight"
) -> dict[Hashable, float]:
    """Unnormalised current-flow (random-walk) betweenness of every node.

    For every unordered pair s, t in the same component, a unit current enters at s
    and leaves at t; a node's throughput is ½ Σ_j c_vj |p_v − p_j|.  Endpoints are
    excluded and pairs in different components carry nothing.  Equals NetworkX's
    ``current_flow_betweenness_centrality(normalized=False)`` per component.
    """
    out = dict.fromkeys(G.nodes, 0.0)
    for nodes in nx.connected_components(G):
        if len(nodes) < 3:
            continue
        comp = G.subgraph(nodes).copy()
        cfb = nx.current_flow_betweenness_centrality(comp, normalized=False, weight=conductance)
        out.update(cfb)
    return {u: float(b) for u, b in out.items()}


def current_flow_betweenness_delta(
    G_with: nx.Graph, v: Hashable, conductance: str | None = "weight"
) -> float:
    """Change in mean current-flow betweenness of the existing nodes when v joins.

    Normalised over the pairs of the n0 existing nodes, (n0−1)(n0−2)/2, exactly like
    the geodesic ``metrics.betweenness_centrality_delta``; an isolated v gives 0.
    Negative = v adds alternative routes, relieving the team's brokers.
    """
    if v not in G_with:
        return 0.0
    G_without = G_with.copy()
    G_without.remove_node(v)
    n0 = G_without.number_of_nodes()
    if n0 < 3:
        return 0.0
    before = current_flow_betweenness(G_without, conductance)
    after = current_flow_betweenness(G_with, conductance)
    norm = (n0 - 1) * (n0 - 2) / 2.0
    return float(np.mean([after[u] - before[u] for u in G_without.nodes]) / norm)


# ── Group closeness (multi-hire scenarios, ADR-012) ────────────────────────────


def group_closeness(G: nx.Graph, group: Iterable[Hashable], distance: str | None = None) -> float:
    """Wasserman-Faust closeness of a node set S.

        GC(S) = (r / (n − |S|)) · (r / Σ_{u ∉ S} d(S, u)),   d(S, u) = min_{s ∈ S} d(s, u)

    with r the number of nodes outside S reachable from S.  For |S| = 1 this is
    ``metrics.closeness_centrality``.  ``distance`` names a length attribute (≥ 1 per
    hop, see ``metrics.with_distances``); None means hop count.
    """
    S = [s for s in group if s in G]
    outside = G.number_of_nodes() - len(S)
    if not S or outside <= 0:
        return 0.0
    if distance is None:
        lengths = nx.multi_source_dijkstra_path_length(G, S, weight=lambda *_: 1)
    else:
        lengths = nx.multi_source_dijkstra_path_length(G, S, weight=distance)
    reached = [d for u, d in lengths.items() if u not in set(S)]
    total = float(sum(reached))
    if not reached or total <= 0:
        return 0.0
    r = len(reached)
    return (r / outside) * (r / total)
