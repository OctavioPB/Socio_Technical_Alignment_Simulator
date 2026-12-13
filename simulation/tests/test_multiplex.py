"""ADR-009: multiplex layers, decay, versatility, temporal reachability, τ backtest."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import networkx as nx
import pytest

from apps.api.models.graph_models import CandidateInsert, EngineerNode, GraphEdge, GraphSnapshot
from simulation import metrics as m
from simulation.monte_carlo import SimulationEngine
from simulation.multiplex import (
    DEFAULT_CONFIG,
    MultiplexConfig,
    affinity_graph,
    decay_factor,
    decayed_weight,
    layer_graphs,
    layer_weights,
    multiplex_pagerank,
    ranks,
    tau_backtest,
    temporal_reachability,
)

T0 = datetime(2026, 6, 1, tzinfo=UTC)


def _node(i: str, skills: list[str] | None = None) -> EngineerNode:
    return EngineerNode(
        id=i, name=i.upper(), skills=skills or ["python"], seniority="mid", team="core"
    )


def _edge(s: str, t: str, rel: str, w: float, decayed: float | None = None) -> GraphEdge:
    return GraphEdge(
        source_id=s, target_id=t, relationship=rel, weight=w, decayed_weight=decayed
    )


def _snapshot(edges: list[GraphEdge], ids: str = "abcde") -> GraphSnapshot:
    return GraphSnapshot(
        team_id="core",
        snapshot_id="snap",
        captured_at=T0,
        nodes=[_node(i, ["python", "go"] if i in "ab" else ["kafka"]) for i in ids],
        edges=edges,
    )


BASE = [
    _edge("a", "b", "REVIEWS_PR_OF", 6),
    _edge("b", "c", "RESOLVES_DOUBT_FOR", 3),
    _edge("c", "d", "PAIR_PROGRAMS_WITH", 2),
    _edge("d", "e", "REVIEWS_PR_OF", 1),
    _edge("e", "a", "RESOLVES_DOUBT_FOR", 4),
]
BLOCKS = [
    _edge("a", "c", "BLOCKS_TICKET_OF", 9),
    _edge("b", "e", "BLOCKS_TICKET_OF", 5),
    _edge("d", "a", "BLOCKS_TICKET_OF", 1),
]


# ── Acceptance: dependency is not affinity ────────────────────────────────────


def _closeness(G: nx.Graph) -> dict[str, float]:
    H = m.with_distances(G)
    return {v: m.closeness_centrality(H, v, distance=m.DISTANCE_ATTR) for v in G}


def test_blocks_edges_do_not_change_affinity_closeness() -> None:
    plain = affinity_graph(_snapshot(BASE))
    with_blocks = affinity_graph(_snapshot(BASE + BLOCKS))
    assert nx.utils.graphs_equal(plain, with_blocks)
    assert _closeness(plain) == _closeness(with_blocks)


def test_blocks_edges_do_not_change_simulation() -> None:
    engine = SimulationEngine()
    cand = CandidateInsert(id="cand", name="C", skills=["python"], team_id="core")
    r1 = engine.run(_snapshot(BASE), cand, n_iterations=200, seed=7)
    r2 = engine.run(_snapshot(BASE + BLOCKS), cand, n_iterations=200, seed=7)
    assert r1.closeness_centrality == r2.closeness_centrality
    assert r1.betweenness_delta == r2.betweenness_delta
    assert r1.silo_risk_score == r2.silo_risk_score


def test_dependency_only_pair_has_no_affinity_edge() -> None:
    G = affinity_graph(_snapshot([_edge("a", "b", "BLOCKS_TICKET_OF", 5)]))
    assert G.number_of_edges() == 0
    assert set(G.nodes) == set("abcde")


def test_dependency_layer_is_kept_for_diagnostics() -> None:
    layers = layer_weights(BASE + BLOCKS)
    assert layers["dependency"] == {("a", "c"): 9.0, ("b", "e"): 5.0, ("a", "d"): 1.0}


# ── Acceptance: decay ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("tau", [30.0, 90.0, 180.0])
def test_edge_two_tau_old_weighs_at_most_e_minus_2(tau: float) -> None:
    fresh = decayed_weight([T0], T0, tau)
    old = decayed_weight([T0 - timedelta(days=2 * tau)], T0, tau)
    assert fresh == 1.0
    assert old <= math.exp(-2) * fresh + 1e-15


def test_decay_sums_events_and_ignores_future() -> None:
    events = [T0, T0 - timedelta(days=90), T0 + timedelta(days=1)]
    assert decayed_weight(events, T0, 90) == pytest.approx(1 + math.exp(-1))
    assert decayed_weight(events[:2], T0, None) == 2.0
    assert decay_factor(-5, 90) == 1.0


def test_steady_rate_converges_to_rate_times_tau() -> None:
    events = [T0 - timedelta(days=d) for d in range(2000)]  # one per day
    assert decayed_weight(events, T0, 90) == pytest.approx(90, rel=0.01)


def test_decayed_weight_is_preferred_over_count() -> None:
    G = affinity_graph(_snapshot([_edge("a", "b", "REVIEWS_PR_OF", 10, decayed=0.5)]))
    assert G["a"]["b"]["weight"] == 0.5


def test_fully_decayed_edge_disappears() -> None:
    G = affinity_graph(_snapshot([_edge("a", "b", "REVIEWS_PR_OF", 10, decayed=0.0)]))
    assert G.number_of_edges() == 0


def test_engine_uses_decayed_weights() -> None:
    engine = SimulationEngine()
    cand = CandidateInsert(id="cand", name="C", skills=["python"], team_id="core")
    decayed = [
        _edge(e.source_id, e.target_id, e.relationship, 100, decayed=e.weight) for e in BASE
    ]
    a = engine.run(_snapshot(BASE), cand, n_iterations=200, seed=3)
    b = engine.run(_snapshot(decayed), cand, n_iterations=200, seed=3)
    assert a.closeness_centrality == b.closeness_centrality


def test_decay_provenance_recorded() -> None:
    snap = _snapshot([_edge("a", "b", "REVIEWS_PR_OF", 3, decayed=2.5)])
    snap.decay_tau_days = {
        "REVIEWS_PR_OF": 90.0,
        "RESOLVES_DOUBT_FOR": 90.0,
        "PAIR_PROGRAMS_WITH": 90.0,
        "BLOCKS_TICKET_OF": 90.0,
    }
    cand = CandidateInsert(id="cand", name="C", skills=["python"], team_id="core")
    r = SimulationEngine().run(snap, cand, n_iterations=50, seed=0)
    assert r.decay_tau_days == {"dependency": 90.0, "help": 90.0, "pair": 90.0, "review": 90.0}


# ── Layer coefficients and config ─────────────────────────────────────────────


def test_pair_layer_counts_double_and_layers_add() -> None:
    G = affinity_graph(
        _snapshot(
            [
                _edge("a", "b", "PAIR_PROGRAMS_WITH", 3),
                _edge("b", "a", "REVIEWS_PR_OF", 1),
                _edge("a", "b", "RESOLVES_DOUBT_FOR", 2),
            ]
        )
    )
    assert G["a"]["b"]["weight"] == 2 * 3 + 1 + 2


def test_custom_coefficients() -> None:
    cfg = MultiplexConfig(coefficients={"review": 1.0, "help": 0.0, "pair": 1.0})
    G = affinity_graph(_snapshot(BASE), cfg)
    assert not G.has_edge("b", "c")  # help layer switched off
    assert G["c"]["d"]["weight"] == 2.0


def test_edges_outside_the_team_are_dropped() -> None:
    G = affinity_graph(_snapshot([_edge("a", "zz", "REVIEWS_PR_OF", 3)]))
    assert "zz" not in G


@pytest.mark.parametrize(
    "kwargs",
    [
        {"coefficients": {"dependency": 1.0}},
        {"coefficients": {"review": -1.0}},
        {"tau_days": {"review": 0.0}},
        {"tau_days": {"bogus": 10.0}},
    ],
)
def test_invalid_config(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        MultiplexConfig(**kwargs)


def test_with_tau() -> None:
    assert not MultiplexConfig.with_tau(0).decays
    assert MultiplexConfig.with_tau(30).tau_by_relationship()["BLOCKS_TICKET_OF"] == 30
    assert DEFAULT_CONFIG.decays


def test_layer_graphs_keep_all_nodes() -> None:
    graphs = layer_graphs(_snapshot(BASE + BLOCKS))
    assert set(graphs) == {"review", "help", "pair", "dependency"}
    assert all(set(G.nodes) == set("abcde") for G in graphs.values())
    assert graphs["dependency"].number_of_edges() == 3


# ── Versatility ───────────────────────────────────────────────────────────────


def _random_layers(seed: int, n: int = 8) -> tuple[list[str], dict]:
    rng = random.Random(seed)
    nodes = [f"n{i}" for i in range(n)]
    layers = {}
    for layer in ("review", "help", "pair"):
        w = {}
        for _ in range(rng.randint(3, 12)):
            u, v = sorted(rng.sample(nodes, 2))
            w[(u, v)] = w.get((u, v), 0) + rng.randint(1, 9)
        layers[layer] = w
    return nodes, layers


@pytest.mark.parametrize("seed", range(5))
def test_single_layer_versatility_equals_networkx_pagerank(seed: int) -> None:
    nodes, layers = _random_layers(seed)
    one = {"review": layers["review"]}
    G = nx.Graph()
    G.add_nodes_from(nodes)
    for (u, v), w in one["review"].items():
        G.add_edge(u, v, weight=w)
    ref = nx.pagerank(G, alpha=0.85, weight="weight", tol=1e-12, max_iter=10_000)
    v = multiplex_pagerank(nodes, one)
    for node in nodes:
        assert v.versatility[node] == pytest.approx(ref[node], abs=1e-8)
        assert v.aggregate[node] == pytest.approx(ref[node], abs=1e-8)


@pytest.mark.parametrize("seed", range(5))
def test_versatility_is_a_distribution_and_scale_invariant(seed: int) -> None:
    nodes, layers = _random_layers(seed)
    v = multiplex_pagerank(nodes, layers)
    assert sum(v.versatility.values()) == pytest.approx(1.0)
    assert sum(v.aggregate.values()) == pytest.approx(1.0)
    scaled = {k: {p: 7.5 * w for p, w in lw.items()} for k, lw in layers.items()}
    v2 = multiplex_pagerank(nodes, scaled)
    for node in nodes:
        assert v2.versatility[node] == pytest.approx(v.versatility[node], abs=1e-10)


def test_versatility_does_not_depend_on_layer_names_or_order() -> None:
    nodes, layers = _random_layers(1)
    renamed = {"z": layers["review"], "y": layers["pair"], "x": layers["help"]}
    a = multiplex_pagerank(nodes, layers)
    b = multiplex_pagerank(nodes, renamed)
    for node in nodes:
        assert a.versatility[node] == pytest.approx(b.versatility[node], abs=1e-12)
    assert ranks(a.aggregate) == ranks(b.aggregate)


def test_versatility_without_edges_is_uniform() -> None:
    v = multiplex_pagerank(["a", "b"], {"review": {}})
    assert v.versatility == {"a": 0.5, "b": 0.5}
    assert v.layers == []


# ── Temporal reachability ─────────────────────────────────────────────────────


def _t(days: float) -> datetime:
    return T0 + timedelta(days=days)


def test_time_respecting_paths_only() -> None:
    contacts = [("a", "b", _t(5)), ("b", "c", _t(2)), ("c", "d", _t(6)), ("b", "d", _t(9))]
    arrival = temporal_reachability(contacts, "a", T0)
    assert arrival["b"] == _t(5)
    assert "c" not in arrival  # b–c happened before a reached b
    assert arrival["d"] == _t(9)


def test_contacts_are_symmetric_and_same_instant_chains() -> None:
    contacts = [("b", "a", _t(1)), ("c", "b", _t(1)), ("d", "c", _t(1))]
    arrival = temporal_reachability(contacts, "a", T0)
    assert arrival == {"a": T0, "b": _t(1), "c": _t(1), "d": _t(1)}


def test_reachability_window() -> None:
    contacts = [("a", "b", _t(-1)), ("a", "c", _t(3)), ("a", "d", _t(20))]
    arrival = temporal_reachability(contacts, "a", T0, end=_t(10))
    assert set(arrival) == {"a", "c"}


# ── τ backtest ────────────────────────────────────────────────────────────────


def test_tau_backtest_prefers_recency_when_ties_churn() -> None:
    contacts = []
    # Old ties (a–b, c–d) were very active a year ago and then stopped
    for k in range(30):
        contacts += [("a", "b", _t(-400 + k)), ("c", "d", _t(-400 + k))]
    # Recent ties (a–c, b–d) are light but current, and continue after the cutoff
    for k in range(3):
        contacts += [("a", "c", _t(-10 - k)), ("b", "d", _t(-10 - k))]
        contacts += [("a", "c", _t(20 + k)), ("b", "d", _t(20 + k))]
    report = tau_backtest(contacts, "abcd", cutoff=T0, horizon_days=90)
    assert set(report) == {"30", "90", "180", "inf"}
    assert report["30"] == 1.0
    assert report["inf"] < report["30"]


def test_tau_backtest_degenerate_horizon() -> None:
    report = tau_backtest([("a", "b", _t(-5))], "ab", cutoff=T0)
    assert report == {"30": None, "90": None, "180": None, "inf": None}
