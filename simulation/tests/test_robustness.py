"""ADR-010 robustness curve: Schneider R on graphs with hand-computed curves."""

from __future__ import annotations

import networkx as nx
import pytest

from simulation import metrics as m
from simulation.robustness import robustness_curve


def _unit(G: nx.Graph) -> nx.Graph:
    for _, _, d in G.edges(data=True):
        d["weight"] = 1.0
    return m.with_distances(G)


class TestRobustnessCurve:
    def test_complete_graph(self) -> None:
        r = robustness_curve(_unit(nx.complete_graph(5)))
        assert r.lcc == pytest.approx([1.0, 0.8, 0.6, 0.4, 0.2, 0.0])
        assert r.auc_lcc == pytest.approx((5 - 1) / (2 * 5))
        assert r.collapse_at == 3

    def test_star_collapses_with_its_centre(self) -> None:
        r = robustness_curve(_unit(nx.star_graph(4)))
        assert r.order[0] == "0"
        assert r.lcc[1] == pytest.approx(0.2)
        assert r.auc_lcc == pytest.approx(4 / 25)  # (N−1)/N²
        assert r.auc_closeness == 0.0  # no ties left after the first removal
        assert r.collapse_at == 1

    def test_path_targets_the_middle_first(self) -> None:
        r = robustness_curve(_unit(nx.path_graph(5)))
        assert r.order[0] == "2"
        assert r.lcc == pytest.approx([1.0, 0.4, 0.4, 0.2, 0.2, 0.0])
        assert r.auc_lcc == pytest.approx(1.2 / 5)

    def test_two_clique_bridge_is_removed_first(self) -> None:
        G = nx.Graph()
        for side in "ab":
            nodes = [f"{side}{i}" for i in range(4)]
            G.add_edges_from((u, v) for i, u in enumerate(nodes) for v in nodes[i + 1 :])
        G.add_edges_from([("x", "a0"), ("x", "b0")])
        r = robustness_curve(_unit(G))
        assert r.order[0] == "x"
        assert r.lcc[1] == pytest.approx(4 / 9)
        assert r.collapse_at == 1

    def test_closeness_curve_starts_at_one_and_ends_at_zero(self) -> None:
        r = robustness_curve(_unit(nx.cycle_graph(6)))
        assert r.closeness[0] == 1.0 and r.closeness[-1] == 0.0
        assert len(r.lcc) == len(r.closeness) == 7

    def test_more_connected_team_is_more_robust(self) -> None:
        dense = robustness_curve(_unit(nx.complete_graph(6)))
        sparse = robustness_curve(_unit(nx.path_graph(6)))
        assert dense.auc_lcc > sparse.auc_lcc
        assert dense.auc_closeness > sparse.auc_closeness

    def test_deterministic_under_relabelled_insertion(self) -> None:
        G = _unit(nx.les_miserables_graph())
        H = nx.Graph()
        H.add_nodes_from(sorted(G.nodes, reverse=True))
        H.add_edges_from(reversed(list(G.edges(data=True))))
        assert robustness_curve(G) == robustness_curve(H)

    def test_empty_graph(self) -> None:
        assert robustness_curve(nx.Graph()).auc_lcc == 0.0
