"""The vectorised kernels (simulation/kernels.py) must agree with the NetworkX
reference implementations (simulation/metrics.py and NetworkX itself)."""

from __future__ import annotations

from fractions import Fraction

import networkx as nx
import numpy as np
import pytest
from hypothesis import given
from hypothesis import settings as h_settings
from hypothesis import strategies as st

from simulation import kernels as k
from simulation import metrics as m


def _random_weighted_graph(n: int, p: float, seed: int, tie_prone: bool) -> nx.Graph:
    rng = np.random.default_rng(seed)
    G = nx.gnp_random_graph(n, p, seed=seed)
    for u, v in G.edges:
        # tie_prone: few distinct weights → many equal-length shortest paths
        G[u][v]["weight"] = float(rng.integers(1, 4) if tie_prone else rng.integers(1, 20))
    return m.with_distances(G, alpha=1.0)


def _exact_lengths(G: nx.Graph) -> nx.Graph:
    """Copy of G whose alpha=1 lengths are exact Fractions w_ref / w."""
    w_ref = max((int(d["weight"]) for *_, d in G.edges(data=True)), default=1)
    H = nx.Graph()
    H.add_nodes_from(G.nodes)
    for u, v, d in G.edges(data=True):
        H.add_edge(u, v, **{m.DISTANCE_ATTR: Fraction(w_ref, int(d["weight"]))})
    return H


def _dense(G: nx.Graph, attr: str, empty: float) -> np.ndarray:
    n = G.number_of_nodes()
    out = np.full((n, n), empty)
    if empty == np.inf:
        np.fill_diagonal(out, 0.0)
    for u, v, d in G.edges(data=True):
        out[u, v] = out[v, u] = d[attr]
    return out


graph_params = st.tuples(
    st.integers(min_value=1, max_value=35),
    st.floats(min_value=0.05, max_value=0.7),
    st.integers(min_value=0, max_value=10_000),
    st.booleans(),
)


class TestKernelsMatchReference:
    @given(params=graph_params)
    @h_settings(max_examples=60, deadline=None)
    def test_betweenness(self, params: tuple[int, float, int, bool]) -> None:
        G = _random_weighted_graph(*params)
        # Reference on exact rational lengths: with floats, NetworkX compares path
        # lengths with ==, so mathematically tied paths (19/3 + 19/6 vs 19/2) can be
        # missed.  The kernel uses a tolerance and matches the exact answer.
        exact = _exact_lengths(G)
        ref = nx.betweenness_centrality(exact, weight=m.DISTANCE_ATTR, normalized=False)
        got = k.betweenness_raw(_dense(G, m.DISTANCE_ATTR, np.inf))
        expected = [float(ref[i]) for i in range(G.number_of_nodes())]
        assert got == pytest.approx(expected, abs=1e-9)

    @given(params=graph_params)
    @h_settings(max_examples=60, deadline=None)
    def test_closeness(self, params: tuple[int, float, int, bool]) -> None:
        G = _random_weighted_graph(*params)
        dist = _dense(G, m.DISTANCE_ATTR, np.inf)
        for v in range(min(G.number_of_nodes(), 5)):
            ref = m.closeness_centrality(G, v, distance=m.DISTANCE_ATTR)
            got = k.closeness_wf(k.shortest_paths(dist, source=v), v)
            assert got == pytest.approx(ref, abs=1e-12)

    @given(params=graph_params)
    @h_settings(max_examples=60, deadline=None)
    def test_clustering(self, params: tuple[int, float, int, bool]) -> None:
        G = _random_weighted_graph(*params)
        ref = m.average_weighted_clustering(G, m.NORM_WEIGHT_ATTR)
        got = k.average_weighted_clustering(_dense(G, m.NORM_WEIGHT_ATTR, 0.0))
        assert got == pytest.approx(ref, abs=1e-12)

    def test_clustering_matches_networkx_when_max_weight_is_reference(self) -> None:
        G = _random_weighted_graph(25, 0.4, seed=3, tie_prone=False)
        # w_ref = max weight → identical to NetworkX's own normalisation
        expected = nx.average_clustering(G, weight="weight")
        got = k.average_weighted_clustering(_dense(G, m.NORM_WEIGHT_ATTR, 0.0))
        assert got == pytest.approx(expected, abs=1e-12)

    def test_unreachable_nodes_are_ignored(self) -> None:
        dist = np.full((4, 4), np.inf)
        np.fill_diagonal(dist, 0.0)
        dist[0, 1] = dist[1, 0] = 1.0  # {0,1} and {2,3} are separate components
        dist[2, 3] = dist[3, 2] = 1.0
        assert k.closeness_wf(k.shortest_paths(dist, source=0), 0) == pytest.approx(1 / 3)
        assert k.betweenness_raw(dist) == pytest.approx([0.0, 0.0, 0.0, 0.0])
