"""Simulation jobs (ADR-014): execution, reproducibility and the Redis queue.

The execution tests are pure.  The queue tests need a Redis given explicitly in
``STAS_TEST_REDIS_URL`` (CI points it at its service container) and are skipped
without one: a developer's default Redis may belong to something else.  They delete
only the keys they create.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from apps.api.models.graph_models import CandidateInsert
from apps.api.services import sim_jobs
from apps.api.services.sim_jobs import SimulationJob, engine_for
from simulation import manifest as mf
from simulation.models import ComparisonResult, SimulationResult
from simulation.monte_carlo import ENGINE_VERSION
from simulation.tests.test_monte_carlo import _make_snapshot

ORG = "org_jobs_test"
NOW = datetime(2026, 12, 14, tzinfo=UTC)


def _cand(cid: str, skills: list[str]) -> CandidateInsert:
    return CandidateInsert(id=cid, name=cid, skills=skills, team_id="platform")


def _job(kind: str = "run", n: int = 120, seed: int = 5) -> SimulationJob:
    snapshot = _make_snapshot()
    cands = [_cand("a", ["python", "kafka"])]
    if kind == "compare":
        cands.append(_cand("b", ["go"]))
    engine = engine_for(None)

    def manifest(c: CandidateInsert, k: str, co=None):  # noqa: ANN001, ANN202
        return mf.build_manifest(
            engine=engine, engine_version=ENGINE_VERSION, snapshot=snapshot, candidate=c,
            seed=seed, n_iterations=n, kind=k, co_candidates=co, now=NOW,
        )

    if kind == "run":
        manifests = [manifest(cands[0], "run")]
    else:
        manifests = [manifest(cands[0], "compare", cands[1:])] + [manifest(c, "run") for c in cands]
    return SimulationJob(
        run_id=manifests[0].run_id, org_id=ORG, kind=kind, snapshot=snapshot,
        candidates=cands, n_iterations=n, seed=seed, manifests=manifests,
    )


# ── Execution (pure) ──────────────────────────────────────────────────────────


class TestExecute:
    def test_run_is_stamped_with_its_manifest(self) -> None:
        job = _job()
        result = sim_jobs.execute(job)
        assert isinstance(result, SimulationResult)
        assert result.result_id == job.run_id
        assert result.manifest is not None
        assert result.manifest.n_iterations_used == result.n_iterations
        assert mf.verify(result.manifest)

    def test_rerunning_a_manifest_reproduces_the_result_byte_for_byte(self) -> None:
        first = sim_jobs.execute(_job())
        again = sim_jobs.execute(_job())
        assert first.model_dump_json() == again.model_dump_json()

    def test_comparison_marginal_shares_the_standalone_run_id(self) -> None:
        comparison = sim_jobs.execute(_job("compare"))
        single = sim_jobs.execute(_job("run"))
        assert isinstance(comparison, ComparisonResult)
        marginal = comparison.results[0]
        assert marginal.result_id == single.result_id
        assert marginal.closeness_centrality == single.closeness_centrality
        assert comparison.manifest is not None and comparison.manifest.kind == "compare"
        assert comparison.comparison_id == comparison.manifest.run_id


# ── Redis queue ───────────────────────────────────────────────────────────────


def _redis_url() -> str:
    return os.environ.get("STAS_TEST_REDIS_URL", "")


async def _delete_test_keys(client) -> None:  # noqa: ANN001
    """Remove the queue lists and this test tenant's keys, nothing else."""
    await client.delete(sim_jobs.PENDING, sim_jobs.PROCESSING)
    async for key in client.scan_iter(match=f"stas:sim:{ORG}:*"):
        await client.delete(key)


@pytest.fixture()
async def redis_client() -> AsyncIterator:  # type: ignore[type-arg]
    if not _redis_url():
        pytest.skip("STAS_TEST_REDIS_URL not set")
    import redis.asyncio as aioredis

    client = aioredis.from_url(_redis_url(), decode_responses=True)
    try:
        await asyncio.wait_for(client.ping(), timeout=2)
    except Exception:
        await client.aclose()
        pytest.skip("Redis not reachable")
    await _delete_test_keys(client)
    try:
        yield client
    finally:
        await _delete_test_keys(client)
        await client.aclose()


@pytest.mark.asyncio
class TestQueue:
    async def test_worker_runs_a_queued_job(self, redis_client) -> None:  # noqa: ANN001
        from apps.api import worker

        job = _job()
        pubsub = redis_client.pubsub()
        await pubsub.subscribe(sim_jobs.channel(job.run_id))
        assert await sim_jobs.enqueue(redis_client, job)
        assert not await sim_jobs.enqueue(redis_client, job)  # already in flight

        assert await worker.process_one(redis_client, "w-test", timeout=1)
        status = await sim_jobs.job_status(redis_client, ORG, job.run_id)
        assert status is not None and status["status"] == "done"
        assert status["attempts"] == 1
        assert await redis_client.llen(sim_jobs.PROCESSING) == 0
        assert await redis_client.hget(sim_jobs.job_key(ORG, job.run_id), "payload") is None

        stored = await sim_jobs.load_result(redis_client, ORG, job.run_id, "run")
        assert stored is not None
        assert stored.model_dump_json() == sim_jobs.execute(job).model_dump_json()

        events = []
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            if msg:
                events.append(json.loads(msg["data"])["type"])
                if events[-1] == "done":
                    break
        await pubsub.aclose()
        assert events[-1] == "done"

    async def test_empty_queue_returns_false(self, redis_client) -> None:  # noqa: ANN001
        from apps.api import worker

        assert not await worker.process_one(redis_client, "w-test", timeout=0.1)

    async def test_comparison_job_stores_every_result(self, redis_client) -> None:  # noqa: ANN001
        from apps.api import worker

        job = _job("compare")
        await sim_jobs.enqueue(redis_client, job)
        await worker.process_one(redis_client, "w-test", timeout=1)
        comparison = await sim_jobs.load_result(redis_client, ORG, job.run_id, "compare")
        assert isinstance(comparison, ComparisonResult)
        for r in comparison.results:
            assert await sim_jobs.load_result(redis_client, ORG, r.result_id, "run") is not None

    async def test_failed_job_is_reported(self, redis_client) -> None:  # noqa: ANN001
        from apps.api import worker

        job = _job()
        job = job.model_copy(update={"candidates": []})  # execute() will fail
        await sim_jobs.enqueue(redis_client, job)
        await worker.process_one(redis_client, "w-test", timeout=1)
        status = await sim_jobs.job_status(redis_client, ORG, job.run_id)
        assert status is not None and status["status"] == "failed"
        assert status["error"]

    async def test_stale_job_is_requeued_then_failed(self, redis_client) -> None:  # noqa: ANN001
        job = _job()
        await sim_jobs.enqueue(redis_client, job)
        ref = await redis_client.blmove(sim_jobs.PENDING, sim_jobs.PROCESSING, 1, "RIGHT", "LEFT")
        key = sim_jobs.job_key(ORG, job.run_id)
        old = time.time() - sim_jobs.STALE_AFTER_S - 5
        await redis_client.hset(key, mapping={"status": "running", "heartbeat": old, "attempts": 1})

        assert await sim_jobs.requeue_stale(redis_client) == 1
        assert await redis_client.lrange(sim_jobs.PENDING, 0, -1) == [ref]
        assert await redis_client.hget(key, "status") == "queued"

        await redis_client.blmove(sim_jobs.PENDING, sim_jobs.PROCESSING, 1, "RIGHT", "LEFT")
        await redis_client.hset(
            key, mapping={"status": "running", "heartbeat": old, "attempts": sim_jobs.MAX_ATTEMPTS}
        )
        assert await sim_jobs.requeue_stale(redis_client) == 1
        assert await redis_client.llen(sim_jobs.PENDING) == 0
        assert await redis_client.hget(key, "status") == "failed"

    async def test_live_job_is_left_alone(self, redis_client) -> None:  # noqa: ANN001
        job = _job()
        await sim_jobs.enqueue(redis_client, job)
        await redis_client.blmove(sim_jobs.PENDING, sim_jobs.PROCESSING, 1, "RIGHT", "LEFT")
        await redis_client.hset(
            sim_jobs.job_key(ORG, job.run_id),
            mapping={"status": "running", "heartbeat": time.time()},
        )
        assert await sim_jobs.requeue_stale(redis_client) == 0
        assert await redis_client.llen(sim_jobs.PROCESSING) == 1

    async def test_service_waits_on_the_worker(
        self, redis_client, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
    ) -> None:
        """Queue mode end to end: the API side waits while a worker runs the job."""
        from apps.api import worker
        from apps.api.core.config import settings
        from apps.api.services.simulation_engine import SimulationService

        monkeypatch.setattr(settings, "redis_url", _redis_url())
        monkeypatch.setattr(settings, "simulation_executor", "queue")
        job = _job(n=300)
        progress: list[float] = []
        service = SimulationService(None, ORG)  # type: ignore[arg-type]  # graph unused

        async def work() -> None:
            while not await worker.process_one(redis_client, "w-test", timeout=0.5):
                pass

        worker_task = asyncio.create_task(work())
        result = await asyncio.wait_for(
            service._execute(job, lambda pct, n: progress.append(pct)), timeout=60
        )
        await worker_task
        assert isinstance(result, SimulationResult)
        assert result.result_id == job.run_id
        assert result.manifest is not None and result.manifest.executor == "inline"  # job's own

        # Same inputs again: served from the cache, no job queued.
        again = await service._execute(job, None)
        assert again.model_dump_json() == result.model_dump_json()
        assert await redis_client.llen(sim_jobs.PENDING) == 0
