"""ADR-012 — candidate edge predictor: fitting, training scheme, heuristic, engine use."""

from __future__ import annotations

import itertools

import networkx as nx
import numpy as np
import pytest

from apps.api.models.graph_models import CandidateInsert, EngineerNode, GraphEdge, GraphSnapshot
from simulation.edge_model import (
    FEATURES,
    EdgeModelConfig,
    _water_fill,
    build_team_edge_model,
    fit_logistic,
    heuristic_probabilities,
    team_features,
    training_set,
)
from simulation.monte_carlo import SimulationEngine

_SKILLS = ("python", "go", "kafka", "neo4j", "react", "typescript", "docker", "rust", "sql")


def _graph(n: int, tie_prob, seed: int = 0) -> nx.Graph:
    """Random team: tie_prob(i, j, skills_i, skills_j) gives each pair's tie probability."""
    rng = np.random.default_rng(seed)
    G = nx.Graph()
    skills = [
        sorted(rng.choice(_SKILLS, size=int(rng.integers(2, 5)), replace=False))
        for _ in range(n)
    ]
    for i in range(n):
        G.add_node(f"e{i:03d}", skills=skills[i], seniority="mid")
    for i, j in itertools.combinations(range(n), 2):
        if rng.random() < tie_prob(i, j, set(skills[i]), set(skills[j])):
            G.add_edge(f"e{i:03d}", f"e{j:03d}", weight=float(rng.integers(1, 8)))
    return G


def _coef(model, name: str) -> float:
    return float(model.coef[FEATURES.index(name)])


# ── Logistic regression ───────────────────────────────────────────────────────


class TestFitLogistic:
    def test_recovers_known_coefficients(self) -> None:
        rng = np.random.default_rng(0)
        X = rng.normal(size=(20_000, 2))
        logit = -0.5 + 1.2 * X[:, 0] - 0.8 * X[:, 1]
        y = (rng.random(20_000) < 1 / (1 + np.exp(-logit))).astype(float)
        coef, intercept, mean, scale, converged = fit_logistic(X, y, l2=0.0)
        assert converged
        assert coef / scale == pytest.approx([1.2, -0.8], abs=0.06)
        assert intercept - (coef / scale) @ mean == pytest.approx(-0.5, abs=0.06)

    def test_weights_equal_duplication(self) -> None:
        rng = np.random.default_rng(1)
        X = rng.normal(size=(400, 1))
        y = (rng.random(400) < 1 / (1 + np.exp(-X[:, 0]))).astype(float)
        w = np.where(np.arange(400) % 2 == 0, 2.0, 1.0)
        dup = np.r_[np.arange(400), np.arange(0, 400, 2)]
        weighted = fit_logistic(X, y, w, l2=0.0)
        duplicated = fit_logistic(X[dup], y[dup], l2=0.0)
        assert weighted[0] / weighted[3] == pytest.approx(duplicated[0] / duplicated[3], rel=1e-6)


# ── Training scheme ───────────────────────────────────────────────────────────


class TestTrainingScheme:
    def test_no_spurious_degree_effect(self) -> None:
        """Ties depend only on shared skills → structure must get ~0 weight.

        Regression: leaving a whole node out made positives see their partner's
        degree minus one, which produced a strongly negative degree coefficient.
        """
        G = _graph(40, lambda i, j, a, b: 0.1 + 0.15 * len(a & b), seed=3)
        tem = build_team_edge_model(G, EdgeModelConfig(kind="learned"))
        assert tem.kind == "learned"
        assert _coef(tem.model, "shared_skills") + _coef(tem.model, "skill_jaccard") > 0.3
        assert abs(_coef(tem.model, "log_degree")) < 0.25
        assert abs(_coef(tem.model, "log_strength")) < 0.25

    def test_learns_preferential_attachment_when_present(self) -> None:
        hub = np.r_[np.full(8, 0.9), np.full(32, 0.1)]  # 8 hubs
        G = _graph(40, lambda i, j, a, b: 1 - (1 - hub[i]) * (1 - hub[j]) * 0.95, seed=4)
        tem = build_team_edge_model(G, EdgeModelConfig(kind="learned"))
        # degree, strength and closeness are collinear; their joint effect is what counts
        structure = sum(_coef(tem.model, f) for f in ("log_degree", "log_strength", "closeness"))
        assert structure > 0.5

    def test_every_tie_is_a_positive_once_per_side(self) -> None:
        G = _graph(15, lambda i, j, a, b: 0.3, seed=5)
        X, y, w = training_set(team_features(G))
        assert y.sum() == 2 * G.number_of_edges()
        n_pairs = 15 * 14 // 2
        negatives_weight = w[y == 0].sum()
        assert negatives_weight == pytest.approx(2 * (n_pairs - G.number_of_edges()))

    def test_negative_subsampling_keeps_total_weight(self) -> None:
        G = _graph(60, lambda i, j, a, b: 0.03, seed=6)
        team = team_features(G)
        full = training_set(team, EdgeModelConfig(max_negatives_per_positive=10_000))
        sub = training_set(team, EdgeModelConfig(max_negatives_per_positive=2))
        assert sub[1].size < full[1].size
        assert sub[2][sub[1] == 0].sum() == pytest.approx(full[2][full[1] == 0].sum())

    def test_deterministic(self) -> None:
        G = _graph(20, lambda i, j, a, b: 0.3, seed=7)
        a = build_team_edge_model(G, EdgeModelConfig(kind="learned"))
        b = build_team_edge_model(G, EdgeModelConfig(kind="learned"))
        assert np.array_equal(a.model.coef, b.model.coef)


# ── Model selection and heuristic ─────────────────────────────────────────────


class TestSelection:
    def test_auto_uses_heuristic_below_threshold(self) -> None:
        G = _graph(10, lambda i, j, a, b: 0.3, seed=8)
        assert G.number_of_edges() < 50
        assert build_team_edge_model(G, EdgeModelConfig(kind="auto")).kind == "heuristic"

    def test_auto_learns_above_threshold(self) -> None:
        G = _graph(30, lambda i, j, a, b: 0.3, seed=9)
        assert G.number_of_edges() >= 50
        assert build_team_edge_model(G, EdgeModelConfig(kind="auto")).kind == "learned"

    def test_complete_graph_cannot_be_learned(self) -> None:
        """No negatives to learn from (e.g. the demo seed teams) → heuristic."""
        G = _graph(12, lambda i, j, a, b: 1.0, seed=10)
        assert build_team_edge_model(G, EdgeModelConfig(kind="learned")).kind == "heuristic"


class TestHeuristic:
    def test_members_as_candidates_average_the_median_degree(self) -> None:
        """One scale per team: a typical member as candidate gets the median degree."""
        G = _graph(20, lambda i, j, a, b: 0.25, seed=11)
        team = team_features(G)
        degrees = []
        for u in range(len(team.ids)):
            p, _ = heuristic_probabilities(team.skills[u], team)
            degrees.append(p.sum() - p[u])  # a member is not its own candidate tie
        assert np.mean(degrees) == pytest.approx(float(np.median(team.degree)), rel=0.15)

    def test_expected_degree_grows_with_overlap(self) -> None:
        """Unlike per-candidate scaling, a better-matched candidate gets more ties."""
        G = _graph(20, lambda i, j, a, b: 0.25, seed=11)
        team = team_features(G)
        narrow, _ = heuristic_probabilities({"cobol"}, team)
        broad, _ = heuristic_probabilities(set(_SKILLS), team)
        assert broad.sum() > narrow.sum()
        assert ((broad >= 0) & (broad <= 1)).all()

    def test_degree_is_capped(self) -> None:
        G = _graph(30, lambda i, j, a, b: 0.9, seed=12)
        p, _ = heuristic_probabilities(set(_SKILLS), team_features(G), max_degree=4)
        assert p.sum() == pytest.approx(4.0)

    def test_more_shared_skills_more_likely(self) -> None:
        G = nx.cycle_graph(10)  # equal degree everywhere: only skills differ
        nx.relabel_nodes(G, {i: f"e{i}" for i in range(10)}, copy=False)
        for i, v in enumerate(G.nodes):
            G.nodes[v]["skills"] = [f"s{i}"]
        nx.set_edge_attributes(G, 1.0, "weight")
        G.nodes["e0"]["skills"] = ["python", "go", "kafka"]
        G.nodes["e1"]["skills"] = ["python"]
        p, _ = heuristic_probabilities({"python", "go", "kafka"}, team_features(G))
        assert p[0] > p[1] > p[2]

    def test_water_fill(self) -> None:
        p = _water_fill(np.array([100.0, 1.0, 1.0, 1.0]), 2.0)
        assert p[0] == 1.0
        assert p.sum() == pytest.approx(2.0)
        assert p[1] == pytest.approx(p[2]) == pytest.approx(1 / 3)


# ── In the engine ─────────────────────────────────────────────────────────────


def _snapshot(n: int = 30, seed: int = 13) -> GraphSnapshot:
    G = _graph(n, lambda i, j, a, b: 0.1 + 0.12 * len(a & b), seed=seed)
    nodes = [
        EngineerNode(id=v, name=v, skills=list(d["skills"]), seniority="mid", team="t")
        for v, d in G.nodes(data=True)
    ]
    edges = [
        GraphEdge(source_id=u, target_id=v, relationship="REVIEWS_PR_OF", weight=d["weight"])
        for u, v, d in G.edges(data=True)
    ]
    return GraphSnapshot(team_id="t", snapshot_id="s", nodes=nodes, edges=edges)


def _cand(cid: str, skills: list[str]) -> CandidateInsert:
    return CandidateInsert(id=cid, name=cid, skills=skills, team_id="t")


_AUTO = SimulationEngine(edge_model=EdgeModelConfig(kind="auto"))


class TestEngine:
    def test_provenance_and_explanations(self) -> None:
        result = _AUTO.run(_snapshot(), _cand("c1", ["python", "kafka"]), n_iterations=50)
        assert result.edge_model["kind"] == "learned"
        assert set(result.edge_model["model"]["coefficients"]) == set(FEATURES)
        assert result.candidate_edges
        for edge in result.candidate_edges:
            assert 0.01 <= edge.probability <= 1
            assert len(edge.top_features) == 3
            assert {f.feature for f in edge.top_features} <= set(FEATURES)

    def test_presence_matches_probability(self) -> None:
        result = _AUTO.run(_snapshot(), _cand("c1", ["python"]), n_iterations=4_000, seed=3)
        for edge in result.candidate_edges:
            presence = result.edge_presence[f"c1->{edge.peer_id}"]
            assert presence == pytest.approx(edge.probability, abs=0.03)

    def test_deterministic_per_seed(self) -> None:
        snap, cand = _snapshot(), _cand("c1", ["go", "sql"])
        a = _AUTO.run(snap, cand, n_iterations=200, seed=9).model_dump()
        b = _AUTO.run(snap, cand, n_iterations=200, seed=9).model_dump()
        a.pop("result_id"), b.pop("result_id")
        assert a == b

    def test_compare_marginal_equals_run(self) -> None:
        """Common random numbers still hold with Bernoulli candidate edges (ADR-007)."""
        snap = _snapshot()
        c1, c2 = _cand("c1", ["python"]), _cand("c2", ["react", "typescript"])
        joint = _AUTO.compare(snap, [c1, c2], n_iterations=150, seed=4)
        alone = _AUTO.run(snap, c2, n_iterations=150, seed=4)
        x, y = joint.results[1].model_dump(), alone.model_dump()
        x.pop("result_id"), y.pop("result_id")
        assert x == y

    def test_candidate_degree_is_not_everyone(self) -> None:
        """The legacy rule ties a broad candidate to nearly everyone; the model doesn't."""
        snap = _snapshot()
        broad = _cand("c1", list(_SKILLS))
        legacy = SimulationEngine().run(snap, broad, n_iterations=300, seed=0)
        learned = _AUTO.run(snap, broad, n_iterations=300, seed=0)
        assert sum(learned.edge_presence.values()) < sum(legacy.edge_presence.values())
