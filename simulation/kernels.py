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
    finite = np.isfinite(dist) & (dist > 0)
    rows, cols = np.nonzero(finite)
    n = dist.shape[0]
    return csr_matrix((dist[rows, cols], (rows, cols)), shape=(n, n))


def shortest_paths(dist: np.ndarray, source: int | None = None) -> np.ndarray:
    """Weighted shortest-path lengths (Dijkstra).  All pairs if ``source`` is None."""
    graph = _to_csr(dist)
    if source is None:
        return dijkstra(graph, directed=False)
    return dijkstra(graph, directed=False, indices=source)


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
