"""Vectorised metric kernels for the Monte Carlo inner loop (ADR-006).

The reference implementations live in ``simulation/metrics.py`` (NetworkX, readable,
used by unit tests and by callers outside the hot loop).  This module computes the
same quantities on dense NumPy matrices so that 1 000 iterations fit the performance
budget.  ``simulation/tests/test_kernels.py`` asserts equality with the reference
implementations on random graphs.

Conventions
-----------
Nodes are integer indices ``0..n-1``.  Matrices are dense ``(n, n)`` float arrays:

* ``dist``  – edge length, ``np.inf`` where there is no edge, ``0`` on the diagonal.
* ``wnorm`` – normalised weight in ``[0, 1]``, ``0`` where there is no edge.

All functions are pure.
"""

from __future__ import annotations

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

# Relative tolerance for "is this a shortest path" comparisons on float distances.
_TOL = 1e-9

# Above this many nodes the (n, n, n) tensors of `betweenness_raw` get too large
# (n=150 → 3.4M elements ≈ 27 MB per tensor); callers fall back to NetworkX.
VECTORISED_BETWEENNESS_MAX_NODES = 150


def _to_csr(dist: np.ndarray) -> csr_matrix:
    # Dense → CSR directly (much cheaper than via COO); zeros are not stored, so the
    # diagonal and absent edges (inf → 0) vanish.  Edge lengths are always > 0.
    return csr_matrix(np.where(np.isfinite(dist), dist, 0.0))


def shortest_paths(dist: np.ndarray, source: int | None = None) -> np.ndarray:
    """Weighted shortest-path lengths (Dijkstra).  All pairs if ``source`` is None.

    ``dist`` is symmetric (undirected graph), so it is passed as a directed graph:
    the same distances, without SciPy symmetrising a copy on every call.
    """
    graph = _to_csr(dist)
    if source is None:
        return dijkstra(graph, directed=True)
    return dijkstra(graph, directed=True, indices=source)


def closeness_wf(dist_from_v: np.ndarray, v: int) -> float:
    """Wasserman-Faust closeness from a single-source distance vector.

    C_C(v) = ((n_r - 1) / (n - 1)) · ((n_r - 1) / Σ_u d(u, v))

    with n_r the number of nodes reachable from v, including v.
    """
    n = dist_from_v.shape[0]
    if n <= 1:
        return 0.0
    mask = np.isfinite(dist_from_v)
    mask[v] = False
    reached = int(mask.sum())
    if reached == 0:
        return 0.0
    total = float(dist_from_v[mask].sum())
    if total <= 0.0:
        return 0.0
    return (reached / (n - 1)) * (reached / total)


def average_weighted_clustering(wnorm: np.ndarray) -> float:
    """Mean Onnela weighted clustering coefficient over all nodes.

    c_i = Σ_jk (ŵ_ij ŵ_jk ŵ_ki)^(1/3) / (k_i (k_i − 1)),  0 when k_i < 2.

    Matches ``nx.average_clustering(G, weight=...)`` when ``wnorm`` is the weight
    divided by the graph's maximum weight.
    """
    n = wnorm.shape[0]
    if n == 0:
        return 0.0
    c = np.cbrt(wnorm)
    triangles = ((c @ c) * c).sum(axis=1)  # diag(c³) for symmetric c
    degree = (wnorm > 0).sum(axis=1)
    denom = degree * (degree - 1)
    coeff = np.divide(triangles, denom, out=np.zeros(n), where=denom > 0)
    return float(coeff.mean())


def betweenness_raw(dist: np.ndarray, all_pairs: np.ndarray | None = None) -> np.ndarray:
    """Unnormalised betweenness of every node in an undirected weighted graph.

    Equivalent to ``nx.betweenness_centrality(G, weight=..., normalized=False)``.
    Brandes counts shortest paths with a BFS/Dijkstra DAG per source; here the DAG
    of every source is built at once from the all-pairs distance matrix and the
    path counts σ are obtained by solving (I − Mᵀ) σ_s = e_s for each source s.
    """
    n = dist.shape[0]
    if n < 3:
        return np.zeros(n)
    d_all = shortest_paths(dist) if all_pairs is None else all_pairs
    scale = _TOL * max(1.0, float(np.nanmax(np.where(np.isfinite(d_all), d_all, 0.0))))

    edge_len = np.where(np.eye(n, dtype=bool), np.inf, dist)
    with np.errstate(invalid="ignore"):
        # dag[s, u, v] = 1 if edge u→v lies on a shortest path from s
        reach_via = d_all[:, :, None] + edge_len[None, :, :]
        dag = np.abs(reach_via - d_all[:, None, :]) <= scale
    dag &= np.isfinite(reach_via)

    # σ[s, v] = number of shortest s→v paths:  σ_s = Mᵀ σ_s + e_s
    eye = np.eye(n)
    system = eye[None, :, :] - np.transpose(dag, (0, 2, 1)).astype(float)
    # batch s solves system[s] @ σ_s = e_s  (right-hand side eye[s] as a column)
    sigma = np.linalg.solve(system, eye[:, :, None])[:, :, 0]

    with np.errstate(invalid="ignore"):
        on_path = (
            np.abs(d_all[:, :, None] + d_all[None, :, :] - d_all[:, None, :]) <= scale
        )  # on_path[s, v, t]: v lies on a shortest s→t path
    on_path &= np.isfinite(d_all)[:, :, None] & np.isfinite(d_all)[None, :, :]
    idx = np.arange(n)
    on_path[idx, idx, :] = False  # v == s
    on_path[:, idx, idx] = False  # v == t
    on_path[idx, :, idx] = False  # s == t

    sigma_st = np.where(sigma > 0, sigma, 1.0)
    contrib = sigma[:, :, None] * sigma.T[None, :, :] / sigma_st[:, None, :]
    bc = np.where(on_path, contrib, 0.0).sum(axis=(0, 2))
    return bc / 2.0  # undirected: every pair counted from both endpoints


# ── Brokerage (ADR-010) ───────────────────────────────────────────────────────
# ``w`` below is a dense symmetric strength matrix (0 = no edge, zero diagonal);
# the engine passes ``wnorm``.  References: simulation/brokerage.py.


def ego_brokerage(w: np.ndarray, v: int) -> tuple[float, float]:
    """Burt's (constraint, effective size) of node v.

    p_ij = w_ij / Σ_k w_ik,  m_ij = w_ij / max_k w_ik
    constraint     = Σ_{j ∈ N(v)} (p_vj + Σ_q p_vq p_qj)²
    effective size = Σ_{j ∈ N(v)} (1 − Σ_q p_vq m_jq)

    An isolated v gives (1.0, 0.0), as ``brokerage.burt_constraint`` /
    ``brokerage.effective_size`` define it.
    """
    nbrs = np.flatnonzero(w[v] > 0)
    nbrs = nbrs[nbrs != v]
    if nbrs.size == 0:
        return 1.0, 0.0
    rowsum = w.sum(axis=1)
    rowmax = w.max(axis=1)
    p = np.divide(w, rowsum[:, None], out=np.zeros_like(w), where=rowsum[:, None] > 0)
    mx = np.divide(w, rowmax[:, None], out=np.zeros_like(w), where=rowmax[:, None] > 0)
    indirect = p[v] @ p  # Σ_q p_vq p_qj, for every j
    constraint = float(((p[v, nbrs] + indirect[nbrs]) ** 2).sum())
    eff = float(nbrs.size - (mx[nbrs] @ p[v]).sum())
    return constraint, eff


def modularity(w: np.ndarray, labels: np.ndarray) -> float:
    """Newman modularity Q = (1/2m) Σ_ij (w_ij − k_i k_j / 2m) δ(c_i, c_j)."""
    two_m = float(w.sum())
    if two_m <= 0:
        return 0.0
    _, groups = np.unique(labels, return_inverse=True)
    intra = float(w[groups[:, None] == groups[None, :]].sum())
    community_strength = np.bincount(groups, weights=w.sum(axis=1))
    return (intra - float(community_strength @ community_strength) / two_m) / two_m


def modularity_delta(w_with: np.ndarray, labels: np.ndarray, q_without: float) -> float:
    """Δ modularity when the last node joins the best community of the frozen ``labels``.

    ``labels`` holds the n0 = n − 1 team labels (non-negative); the candidate tries
    every label and a singleton of its own, and keeps the highest Q (ties: the
    singleton, then the smallest label), exactly like ``brokerage.candidate_community``.

    Closed form of the move: with 2m the total strength (candidate included), s the
    candidate's strength, k_c its strength into community c and D_c the strength of c
    (team side, candidate ties included),

        Q(join c) = Q(singleton) + (2 k_c − 2 s D_c / 2m) / 2m.
    """
    n0 = labels.size
    k_c = w_with[n0, :n0]
    s = float(k_c.sum())
    if s <= 0:
        return 0.0
    two_m = float(w_with.sum())
    _, groups = np.unique(labels, return_inverse=True)
    team = w_with[:n0, :n0]
    intra = float(team[groups[:, None] == groups[None, :]].sum())
    d = np.bincount(groups, weights=w_with[:n0].sum(axis=1))  # team-side strength per community
    q_single = (intra - (float(d @ d) + s * s) / two_m) / two_m
    gain = (2.0 * np.bincount(groups, weights=k_c) - 2.0 * s * d / two_m) / two_m
    best_gain = float(gain.max())
    return q_single + (best_gain if best_gain > 1e-12 else 0.0) - q_without


# ── Current flow (ADR-010) ────────────────────────────────────────────────────
# ``c`` is a conductance matrix (strength; the engine passes ``wnorm``).


def laplacian_blocks(
    c: np.ndarray, connected: bool = False
) -> list[tuple[np.ndarray, np.ndarray]]:
    """(node indices, Laplacian pseudo-inverse) of every connected component.

    L⁺ of a connected component is (L + J/n)⁻¹ − J/n.  Pairs in different components
    exchange no current, so each component is solved on its own.  ``connected=True``
    (the caller already knows, e.g. from a single-source Dijkstra) skips the search.
    """
    from scipy.sparse.csgraph import connected_components

    n = c.shape[0]
    if n == 0:
        return []
    if connected:
        comp = np.zeros(n, dtype=int)
    else:
        _, comp = connected_components(csr_matrix(c > 0), directed=False)
    blocks = []
    for label in np.unique(comp):
        idx = np.flatnonzero(comp == label)
        sub = c[np.ix_(idx, idx)]
        lap = np.diag(sub.sum(axis=1)) - sub
        j = np.full_like(lap, 1.0 / idx.size)
        blocks.append((idx, np.linalg.inv(lap + j) - j))
    return blocks


def current_flow_closeness(
    blocks: list[tuple[np.ndarray, np.ndarray]], v: int, n: int
) -> float:
    """(r / (n − 1)) · (r / Σ_u R(u, v)) over v's component.

    Reference: ``brokerage.current_flow_closeness``.
    """
    if n <= 1:
        return 0.0
    for idx, lp in blocks:
        hit = np.flatnonzero(idx == v)
        if hit.size == 0:
            continue
        r = idx.size - 1
        if r == 0:
            return 0.0
        i = int(hit[0])
        total = float((lp[i, i] + np.diag(lp) - 2.0 * lp[i]).sum())
        return (r / (n - 1)) * (r / total) if total > 0 else 0.0
    return 0.0


def current_flow_betweenness(
    c: np.ndarray, blocks: list[tuple[np.ndarray, np.ndarray]] | None = None
) -> np.ndarray:
    """Unnormalised current-flow betweenness of every node.

    For edge e = (a, b), the potential drop over e for source s and sink t is
    g_e[s] − g_e[t] with g_e = L⁺[a] − L⁺[b].  Summed over all pairs (a sorted
    pass), minus the pairs with an endpoint at the node itself, weighted by c_e,
    halved: node throughput as in ``brokerage.current_flow_betweenness``.
    """
    n = c.shape[0]
    out = np.zeros(n)
    for idx, lp in blocks if blocks is not None else laplacian_blocks(c):
        size = idx.size
        if size < 3:
            continue
        sub = c[np.ix_(idx, idx)]
        ea, eb = np.nonzero(np.triu(sub, 1) > 0)
        g = lp[ea] - lp[eb]  # (edges, size)
        ranks = 2.0 * np.arange(size) - (size - 1)
        all_pairs = np.sort(g, axis=1) @ ranks  # Σ_{s<t} |g[s] − g[t]|
        rows = np.arange(ea.size)
        own_a = np.abs(g[rows, ea][:, None] - g).sum(axis=1)
        own_b = np.abs(g[rows, eb][:, None] - g).sum(axis=1)
        cond = sub[ea, eb]
        local = np.zeros(size)
        np.add.at(local, ea, 0.5 * cond * (all_pairs - own_a))
        np.add.at(local, eb, 0.5 * cond * (all_pairs - own_b))
        out[idx] = local
    return out
