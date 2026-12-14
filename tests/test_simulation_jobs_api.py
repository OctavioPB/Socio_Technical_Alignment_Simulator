"""POST/GET /simulation/jobs and queue error mapping (ADR-014), without Neo4j or Redis."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.core.rate_limit import limiter
from apps.api.routers import simulation as simulation_router
from apps.api.services.simulation_engine import JobFailedError, QueueUnavailableError


class _FakeService:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.submitted: list[tuple[str, int]] = []

    async def submit(self, kind, team_id, candidates, **kw):  # noqa: ANN001, ANN003, ANN201
        if self.fail:
            raise self.fail
        self.submitted.append((kind, len(candidates)))
        return {"run_id": "r1", "kind": kind, "status": "queued", "progress": 0.0}

    async def job_status(self, run_id):  # noqa: ANN001, ANN201
        if run_id != "r1":
            return None
        return {
            "run_id": "r1", "kind": "run", "status": "done", "progress": 1.0,
            "result_path": "/simulation/results/r1",
        }

    async def run(self, **kw):  # noqa: ANN003, ANN201
        raise self.fail or JobFailedError("job r1 still queued after 300 s")

    async def get_comparison(self, comparison_id):  # noqa: ANN001, ANN201
        return None


def _client(service: _FakeService) -> TestClient:
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(simulation_router.router)
    app.dependency_overrides[simulation_router._get_service] = lambda: service
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_rate_limit() -> Iterator[None]:
    was = limiter.enabled
    limiter.enabled = False
    try:
        yield
    finally:
        limiter.enabled = was


def _cand(cid: str) -> dict:
    return {"id": cid, "name": cid, "skills": ["python"], "team_id": "platform"}


def test_submit_single_candidate_is_a_run() -> None:
    service = _FakeService()
    resp = _client(service).post(
        "/simulation/jobs", json={"team_id": "platform", "candidates": [_cand("a")]}
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "queued"
    assert service.submitted == [("run", 1)]


def test_submit_several_candidates_is_a_comparison() -> None:
    service = _FakeService()
    resp = _client(service).post(
        "/simulation/jobs",
        json={"team_id": "platform", "candidates": [_cand("a"), _cand("b")]},
    )
    assert resp.status_code == 202
    assert service.submitted == [("compare", 2)]


@pytest.mark.parametrize(
    "body",
    [
        {"team_id": "platform", "candidates": [_cand("a"), _cand("a")]},
        {"team_id": "platform", "candidates": [_cand("a"), _cand("b")], "mcse_tolerance": 0.01},
        {"team_id": "platform", "candidates": []},
    ],
)
def test_submit_rejects_invalid_requests(body: dict) -> None:
    assert _client(_FakeService()).post("/simulation/jobs", json=body).status_code == 422


def test_job_status() -> None:
    client = _client(_FakeService())
    resp = client.get("/simulation/jobs/r1")
    assert resp.status_code == 200
    assert resp.json()["result_path"] == "/simulation/results/r1"
    assert client.get("/simulation/jobs/nope").status_code == 404


def test_queue_unavailable_is_503() -> None:
    service = _FakeService(fail=QueueUnavailableError("Redis is unavailable"))
    resp = _client(service).post(
        "/simulation/jobs", json={"team_id": "platform", "candidates": [_cand("a")]}
    )
    assert resp.status_code == 503


def test_timed_out_job_is_504() -> None:
    resp = _client(_FakeService()).post(
        "/simulation/run", json={"team_id": "platform", "candidate": _cand("a")}
    )
    assert resp.status_code == 504
    assert "still queued" in resp.json()["detail"]


def test_unknown_comparison_is_404() -> None:
    assert _client(_FakeService()).get("/simulation/comparisons/x").status_code == 404
