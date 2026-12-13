"""ADR-010 brokerage, current-flow and group closeness: hand-computed values on
path, star and two-clique-bridge graphs (simulation/brokerage.py)."""

from __future__ import annotations

from fractions import Fraction

import networkx as nx
import pytest

from simulation import brokerage as b
from simulation import metrics as m


def _unit(G: nx.Graph) -> nx.Graph:
    for _, _, d in G.edges(data=True):
        d["weight"] = 1.0
    return G


def _two_cliques() -> nx.Graph:
    """K4 {a0..a3} and K4 {b0..b3}, no tie between them."""
    G = nx.Graph()
    for side in "ab":
        nodes = [f"{side}{i}" for i in range(4)]
        G.add_edges_from((u, v) for i, u in enumerate(nodes) for v in nodes[i + 1 :])
    return _unit(G)


def _bridged() -> nx.Graph:
    """The two cliques joined through x, tied to a0 and b0."""
    G = _two_cliques()
    G.add_edge("x", "a0", weight=1.0)
    G.add_edge("x", "b0", weight=1.0)
    return G


class TestConstraint:
    def test_star_centre_is_one_over_degree(self) -> None:
        G = _unit(nx.star_graph(4))
        assert b.burt_constraint(G, 0) == pytest.approx(1 / 4)

    def test_star_leaf_has_full_constraint(self) -> None:
        assert b.burt_constraint(_unit(nx.star_graph(4)), 1) == pytest.approx(1.0)

    def test_path_middle(self) -> None:
        # two unconnected contacts, p = 1/2 each: 2 · (1/2)²
        assert b.burt_constraint(_unit(nx.path_graph(3)), 1) == pytest.approx(0.5)

    def test_bridge_is_less_constrained_than_clique_member(self) -> None:
        G = _bridged()
        assert b.burt_constraint(G, "x") == pytest.approx(0.5)
        # a1 in K4: three contacts, all tied to each other → heavily constrained
        assert b.burt_constraint(G, "a1") > b.burt_constraint(G, "x")

    def test_clique_member_hand_computed(self) -> None:
        # p = 1/3 to each of 3 contacts, indirect 2 · (1/3)(1/3): 3 · (5/9)² = 25/27
        assert b.burt_constraint(_two_cliques(), "a1") == pytest.approx(25 / 27)

    def test_isolated_node_is_fully_constrained(self) -> None:
        G = nx.Graph()
        G.add_node("solo")
        assert b.burt_constraint(G, "solo") == 1.0

    def test_scale_invariant(self) -> None:
        G = _bridged()
        H = G.copy()
        for _, _, d in H.edges(data=True):
            d["weight"] = 7.0
        assert b.burt_constraint(H, "x") == pytest.approx(b.burt_constraint(G, "x"))


class TestEffectiveSize:
    def test_star_centre_has_all_contacts_non_redundant(self) -> None:
        assert b.effective_size(_unit(nx.star_graph(4)), 0) == pytest.approx(4.0)

    def test_triangle_borgatti(self) -> None:
        # n − 2t/n with n = 2 contacts, t = 1 tie between them
        assert b.effective_size(_unit(nx.complete_graph(3)), 0) == pytest.approx(1.0)

    def test_bridge(self) -> None:
        assert b.effective_size(_bridged(), "x") == pytest.approx(2.0)

    def test_isolated_is_zero(self) -> None:
        G = nx.Graph()
        G.add_node(0)
        assert b.effective_size(G, 0) == 0.0


class TestModularityDelta:
    def test_partition_finds_the_two_cliques(self) -> None:
        part = b.freeze_partition(_two_cliques())
        assert len(set(part.values())) == 2
        assert part["a0"] == part["a3"] != part["b0"] == part["b3"]

    def test_partition_independent_of_insertion_order(self) -> None:
        G = _bridged()
        H = nx.Graph()
        H.add_nodes_from(reversed(sorted(G.nodes)))
        H.add_edges_from(reversed(list(G.edges(data=True))))
        assert b.freeze_partition(G) == b.freeze_partition(H)

    def test_two_cliques_base_modularity(self) -> None:
        G = _two_cliques()
        assert b.modularity(G, b.freeze_partition(G)) == pytest.approx(0.5)

    def test_bridging_candidate_hand_computed(self) -> None:
        # m = 14: join A → 13/14 − (15² + 13²)/28²; base Q = 1/2 → −29/392
        G = _two_cliques()
        part = b.freeze_partition(G)
        G.add_edge("x", "a0", weight=1.0)
        G.add_edge("x", "b0", weight=1.0)
        assert b.modularity_delta(G, "x", part) == pytest.approx(float(Fraction(-29, 392)))

    def test_inside_candidate_hand_computed(self) -> None:
        # join A: 1 − (16² + 12²)/28² = 384/784; base 392/784 → −1/98
        G = _two_cliques()
        part = b.freeze_partition(G)
        G.add_edge("x", "a0", weight=1.0)
        G.add_edge("x", "a1", weight=1.0)
        assert b.modularity_delta(G, "x", part) == pytest.approx(float(Fraction(-1, 98)))

    def test_bridge_scores_lower_than_inside_tie(self) -> None:
        base = _two_cliques()
        part = b.freeze_partition(base)
        bridge, inside = base.copy(), base.copy()
        bridge.add_edges_from([("x", "a0"), ("x", "b0")], weight=1.0)
        inside.add_edges_from([("x", "a0"), ("x", "a1")], weight=1.0)
        assert b.modularity_delta(bridge, "x", part) < b.modularity_delta(inside, "x", part)

    def test_isolated_candidate_changes_nothing(self) -> None:
        G = _two_cliques()
        part = b.freeze_partition(G)
        G.add_node("x")
        assert b.modularity_delta(G, "x", part) == pytest.approx(0.0)

    def test_candidate_joins_the_clique_it_is_tied_to(self) -> None:
        G = _two_cliques()
        part = b.freeze_partition(G)
        G.add_edges_from([("x", "b0"), ("x", "b1")], weight=1.0)
        assert b.candidate_community(G, "x", part) == part["b0"]


class TestCurrentFlowCloseness:
    def test_path_equals_geodesic_on_a_tree(self) -> None:
        G = _unit(nx.path_graph(3))
        assert b.current_flow_closeness(G, 1) == pytest.approx(1.0)
        assert b.current_flow_closeness(G, 0) == pytest.approx(2 / 3)
        H = m.with_distances(G, alpha=1.0)
        for v in G:
            assert b.current_flow_closeness(G, v) == pytest.approx(
                m.closeness_centrality(H, v, distance=m.DISTANCE_ATTR)
            )

    def test_parallel_paths_count(self) -> None:
        # C4: R(adjacent) = 1 ∥ 3 = 3/4, R(opposite) = 2 ∥ 2 = 1 → 3 / 2.5
        assert b.current_flow_closeness(_unit(nx.cycle_graph(4)), 0) == pytest.approx(1.2)

    def test_star(self) -> None:
        G = _unit(nx.star_graph(4))
        assert b.current_flow_closeness(G, 0) == pytest.approx(1.0)
        # leaf: R = 1 to the centre, 2 to the other three leaves → 4/7
        assert b.current_flow_closeness(G, 1) == pytest.approx(4 / 7)

    def test_disconnected_uses_wasserman_faust_factor(self) -> None:
        G = _unit(nx.path_graph(3))
        G.add_node(99)
        # centre reaches 2 of 3 others: (2/3)·(2/2)
        assert b.current_flow_closeness(G, 1) == pytest.approx(2 / 3)
        assert b.current_flow_closeness(G, 99) == 0.0

    def test_matches_networkx_on_connected_graph(self) -> None:
        G = _bridged()
        ref = nx.current_flow_closeness_centrality(G, weight="weight")
        n = G.number_of_nodes()
        for v in G:
            assert b.current_flow_closeness(G, v) == pytest.approx((n - 1) * ref[v])


class TestCurrentFlowBetweenness:
    def test_star_centre_carries_every_leaf_pair(self) -> None:
        cfb = b.current_flow_betweenness(_unit(nx.star_graph(4)))
        assert cfb[0] == pytest.approx(6.0)  # C(4, 2) pairs, unit current each
        assert cfb[1] == pytest.approx(0.0)

    def test_path_middle(self) -> None:
        assert b.current_flow_betweenness(_unit(nx.path_graph(3)))[1] == pytest.approx(1.0)

    def test_bridge_carries_all_cross_clique_current(self) -> None:
        cfb = b.current_flow_betweenness(_bridged())
        assert cfb["x"] == pytest.approx(16.0)  # 4 × 4 cross pairs

    def test_delta_of_isolated_candidate_is_zero(self) -> None:
        G = _two_cliques()
        G.add_node("x")
        assert b.current_flow_betweenness_delta(G, "x") == 0.0

    def test_delta_hand_computed_on_closing_a_cycle(self) -> None:
        # path a-b-c (b carries a↔c: 1).  x tied to a and c makes C4:
        # b: ½ (a↔c) + ¼ (a↔x) + ¼ (c↔x) = 1;  a and c: 0 → 1 each.
        # Mean change over a, b, c = 2/3, normalised by (n0−1)(n0−2)/2 = 1.
        G = _unit(nx.path_graph(["a", "b", "c"]))
        G.add_edges_from([("x", "a"), ("x", "c")], weight=1.0)
        cfb = b.current_flow_betweenness(G)
        assert [cfb[u] for u in "abc"] == pytest.approx([1.0, 1.0, 1.0])
        assert b.current_flow_betweenness_delta(G, "x") == pytest.approx(2 / 3)


class TestGroupCloseness:
    def test_single_node_equals_closeness(self) -> None:
        G = m.with_distances(_bridged())
        for v in G:
            assert b.group_closeness(G, [v], m.DISTANCE_ATTR) == pytest.approx(
                m.closeness_centrality(G, v, m.DISTANCE_ATTR)
            )

    def test_path_two_hubs_reach_everyone_in_one_hop(self) -> None:
        assert b.group_closeness(nx.path_graph(5), [1, 3]) == pytest.approx(1.0)

    def test_star_centre(self) -> None:
        assert b.group_closeness(nx.star_graph(4), [0]) == pytest.approx(1.0)

    def test_bridge_pair_beats_single_side(self) -> None:
        G = _bridged()
        both = b.group_closeness(G, ["a0", "b0"])
        one = b.group_closeness(G, ["a0", "a1"])
        assert both > one

    def test_whole_graph_is_zero(self) -> None:
        G = nx.path_graph(3)
        assert b.group_closeness(G, list(G)) == 0.0
