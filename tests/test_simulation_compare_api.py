"""POST /simulation/compare — request validation and response shape (ADR-007).

Neo4j and Redis are replaced by a fake service that runs the real engine on an
in-memory snapshot, so this test needs no external services.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.core.rate_limit import limiter
from apps.api.routers import simulation as simulation_router
from simulation.models import ComparisonResult
from simulation.monte_carlo import SimulationEngine
from simulation.tests.test_monte_carlo import _make_snapshot


class _FakeService:
    async def compare(self, team_id, candidates, n_iterations, seed) -> ComparisonResult:  # noqa: ANN001
        return SimulationEngine().compare(
            _make_snapshot(), candidates, n_iterations=n_iterations, seed=seed
        )


@pytest.fixture()
def client() -> Iterator[TestClient]:
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(simulation_router.router)
    app.dependency_overrides[simulation_router._get_service] = lambda: _FakeService()
    was_enabled = limiter.enabled
    limiter.enabled = False  # rate limits are not under test; avoids needing Redis
    try:
        yield TestClient(app)
    finally:
        limiter.enabled = was_enabled


def _cand(cid: str, skills: list[str]) -> dict:
    return {"id": cid, "name": cid, "skills": skills, "team_id": "platform"}


def test_compare_returns_paired_result(client: TestClient) -> None:
    resp = client.post(
        "/simulation/compare",
        json={
            "team_id": "platform",
            "candidates": [_cand("a", ["python", "kafka"]), _cand("b", ["go"])],
            "n_iterations": 200,
            "seed": 3,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["candidate_id"] for r in body["results"]] == ["a", "b"]
    assert body["pairwise"][0]["candidate_a"] == "a"
    metrics = {d["metric"]: d for d in body["pairwise"][0]["metrics"]}
    assert set(metrics) == {
        "closeness_centrality",
        "silo_risk_score",
        "betweenness_delta",
        "time_to_value_weeks",
        # ADR-010 (congruence_coverage is absent: no coordination data in the fixture)
        "constraint",
        "effective_size",
        "modularity_delta",
        "current_flow_closeness",
        "current_flow_betweenness_delta",
    }
    assert 0.0 <= metrics["closeness_centrality"]["prob_a_better"] <= 1.0
    assert sum(body["prob_best"]["closeness_centrality"].values()) == pytest.approx(1.0)


def test_compare_rejects_single_candidate(client: TestClient) -> None:
    resp = client.post(
        "/simulation/compare",
        json={"team_id": "platform", "candidates": [_cand("a", ["python"])]},
    )
    assert resp.status_code == 422


def test_compare_rejects_duplicate_ids(client: TestClient) -> None:
    resp = client.post(
        "/simulation/compare",
        json={
            "team_id": "platform",
            "candidates": [_cand("a", ["python"]), _cand("a", ["go"])],
        },
    )
    assert resp.status_code == 422
    assert "unique" in resp.json()["detail"]


def test_compare_enforces_sync_budget(client: TestClient) -> None:
    resp = client.post(
        "/simulation/compare",
        json={
            "team_id": "platform",
            "candidates": [_cand(c, ["python"]) for c in "abc"],
            "n_iterations": 1_000,
        },
    )
    assert resp.status_code == 422
    assert "budget" in resp.json()["detail"]
