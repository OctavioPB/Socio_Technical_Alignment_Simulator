"""Async service layer wrapping the Monte Carlo simulation engine.

Responsibilities:
  - Fetch a frozen GraphSnapshot from Neo4j via GraphService.
  - Build the run manifest (ADR-014). Its input hash is the cache key and the result id,
    so a cached result is served only when every input matches: snapshot content,
    candidate, seed, iterations, engine and code version, model parameters.
  - Execute the run:
    - ``SIMULATION_EXECUTOR=inline``: in a thread of this process (the default);
    - ``queue``: on a worker process (``python -m apps.api.worker``). The API then
      only waits on Redis, so simulations don't compete with request handling.
  - Cache results in Redis (TTL 24 h) by tenant and result id, and return them by
    result id for GET /simulation/results/{id}.

A service instance is bound to one tenant (ADR-005): it reads only that tenant's
teams, cached results and jobs.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from collections.abc import Callable
from typing import Any, Literal

from neo4j import AsyncDriver

from apps.api.core.config import settings
from apps.api.core.metrics import SIM_CACHE, SIM_DURATION, SIM_QUEUE_DEPTH
from apps.api.models.graph_models import CandidateInsert, GraphSnapshot
from apps.api.services import sim_jobs
from apps.api.services.graph_service import GraphService, TeamNotFoundError
from apps.api.services.sim_jobs import SimulationJob, engine_for
from apps.api.services.socio_technical_service import attach_required_coordination
from simulation import manifest as mf
from simulation.edge_model import EdgeModelKind
from simulation.models import ComparisonResult, RunManifest, SimulationResult
from simulation.monte_carlo import ENGINE_VERSION

logger = logging.getLogger(__name__)

Progress = Callable[[float, int], None]


class JobFailedError(RuntimeError):
    """A queued simulation failed or did not finish in time."""


class QueueUnavailableError(RuntimeError):
    """Queue mode needs Redis, and Redis is not reachable."""


@functools.cache
def _nlp_provenance() -> tuple[str | None, str | None]:
    """The candidate extractor's model and prompt hash (recorded, not keyed)."""
    try:
        from apps.api.services.nlp_agent import (
            CANDIDATE_EXTRACTION_PROMPT,
            SKILL_VOCABULARY_BLOCK,
        )
    except Exception:  # pragma: no cover - the API image always has the agent
        return settings.nlp_model_id, None
    prompt = CANDIDATE_EXTRACTION_PROMPT + "\n" + SKILL_VOCABULARY_BLOCK
    return settings.nlp_model_id, mf.sha256_text(prompt)


class SimulationService:
    """Async façade over the synchronous SimulationEngine."""

    def __init__(self, driver: AsyncDriver, org_id: str, requested_by: str | None = None) -> None:
        self._graph = GraphService(driver, org_id)
        self._org_id = org_id
        self._requested_by = requested_by

    # ── Public API ────────────────────────────────────────────────────────────

    async def run(
        self,
        team_id: str,
        candidate: CandidateInsert,
        n_iterations: int = 1_000,
        seed: int = 42,
        progress_callback: Progress | None = None,
        mcse_tolerance: float | None = None,
        edge_model: EdgeModelKind | None = None,
    ) -> SimulationResult:
        """Run a simulation (or reuse the cached result of identical inputs)."""
        job = await self._job(
            "run", team_id, [candidate], n_iterations, seed, mcse_tolerance, edge_model
        )
        result = await self._execute(job, progress_callback)
        assert isinstance(result, SimulationResult)
        return result

    async def compare(
        self,
        team_id: str,
        candidates: list[CandidateInsert],
        n_iterations: int = 1_000,
        seed: int = 42,
        edge_model: EdgeModelKind | None = None,
    ) -> ComparisonResult:
        """Paired simulation of several candidates (common random numbers, ADR-007).

        Each candidate's marginal result is cached under the id of the stand-alone run
        it equals, so it can be fetched or shared by result_id.
        """
        job = await self._job("compare", team_id, candidates, n_iterations, seed, None, edge_model)
        result = await self._execute(job, None)
        assert isinstance(result, ComparisonResult)
        return result

    async def submit(
        self,
        kind: Literal["run", "compare"],
        team_id: str,
        candidates: list[CandidateInsert],
        n_iterations: int = 1_000,
        seed: int = 42,
        mcse_tolerance: float | None = None,
        edge_model: EdgeModelKind | None = None,
    ) -> dict[str, Any]:
        """Queue a run without waiting (POST /simulation/jobs); return its status.

        In inline mode the run starts as a background task of this process instead.
        """
        job = await self._job(kind, team_id, candidates, n_iterations, seed, mcse_tolerance,
                              edge_model)
        client = await _get_redis()
        if client is None:
            raise QueueUnavailableError("Redis is unavailable")
        try:
            current = await sim_jobs.job_status(client, self._org_id, job.run_id)
            if current is not None and current["status"] in ("queued", "running"):
                return current  # the same inputs are already in flight
            if await sim_jobs.load_result(client, self._org_id, job.run_id, kind) is not None:
                SIM_CACHE.labels(outcome="hit").inc()
                await client.hset(
                    sim_jobs.job_key(self._org_id, job.run_id),
                    mapping={"status": "done", "kind": kind, "pct": 1},
                )
                await client.expire(sim_jobs.job_key(self._org_id, job.run_id), sim_jobs.JOB_TTL_S)
            elif settings.simulation_executor == "queue":
                await sim_jobs.enqueue(client, job)
                SIM_QUEUE_DEPTH.set(await client.llen(sim_jobs.PENDING))
            else:
                await client.hset(
                    sim_jobs.job_key(self._org_id, job.run_id),
                    mapping={"status": "running", "kind": kind, "pct": 0},
                )
                # Expires if this process dies mid-run, so the same inputs can run again.
                await client.expire(
                    sim_jobs.job_key(self._org_id, job.run_id),
                    int(settings.simulation_job_timeout_s),
                )
                _BACKGROUND.add(task := asyncio.create_task(self._inline_job(job)))
                task.add_done_callback(_BACKGROUND.discard)
            status = await sim_jobs.job_status(client, self._org_id, job.run_id)
        finally:
            await client.aclose()
        return status or {"run_id": job.run_id, "kind": kind, "status": "queued"}

    async def job_status(self, run_id: str) -> dict[str, Any] | None:
        client = await _get_redis()
        if client is None:
            return None
        try:
            status = await sim_jobs.job_status(client, self._org_id, run_id)
        finally:
            await client.aclose()
        if status is not None and status["status"] == "done":
            status["result_path"] = (
                f"/simulation/comparisons/{run_id}"
                if status["kind"] == "compare"
                else f"/simulation/results/{run_id}"
            )
        return status

    async def get_result(self, result_id: str) -> SimulationResult | None:
        """Retrieve a previously cached SimulationResult by result_id."""
        result = await _load(self._org_id, result_id, "run")
        return result if isinstance(result, SimulationResult) else None

    async def get_comparison(self, comparison_id: str) -> ComparisonResult | None:
        result = await _load(self._org_id, comparison_id, "compare")
        return result if isinstance(result, ComparisonResult) else None

    # ── Internals ─────────────────────────────────────────────────────────────

    async def _snapshot(self, team_id: str) -> GraphSnapshot:
        snapshot = await self._graph.get_team_graph(team_id)
        if not snapshot.nodes:
            raise TeamNotFoundError(team_id)
        return await attach_required_coordination(self._graph, snapshot)

    async def _job(
        self,
        kind: Literal["run", "compare"],
        team_id: str,
        candidates: list[CandidateInsert],
        n_iterations: int,
        seed: int,
        mcse_tolerance: float | None,
        edge_model: EdgeModelKind | None,
    ) -> SimulationJob:
        snapshot = await self._snapshot(team_id)
        engine = engine_for(edge_model)
        nlp_model_id, prompt_sha = _nlp_provenance()
        edges_sha = mf.snapshot_digest(snapshot)

        def manifest(
            candidate: CandidateInsert,
            manifest_kind: Literal["run", "compare"],
            co: list[CandidateInsert] | None = None,
            tolerance: float | None = None,
        ) -> RunManifest:
            return mf.build_manifest(
                engine=engine,
                engine_version=ENGINE_VERSION,
                snapshot=snapshot,
                candidate=candidate,
                seed=seed,
                n_iterations=n_iterations,
                mcse_tolerance=tolerance,
                kind=manifest_kind,
                co_candidates=co,
                nlp_model_id=nlp_model_id,
                prompt_sha256=prompt_sha,
                executor=settings.simulation_executor,
                requested_by=self._requested_by,
                edge_list_sha256=edges_sha,
            )

        if kind == "run":
            manifests = [manifest(candidates[0], "run", tolerance=mcse_tolerance)]
        else:
            manifests = [manifest(candidates[0], "compare", co=candidates[1:])]
            manifests += [manifest(c, "run") for c in candidates]
        return SimulationJob(
            run_id=manifests[0].run_id,
            org_id=self._org_id,
            kind=kind,
            snapshot=snapshot,
            candidates=candidates,
            n_iterations=n_iterations,
            seed=seed,
            mcse_tolerance=mcse_tolerance,
            edge_model=edge_model,
            manifests=manifests,
        )

    async def _execute(
        self, job: SimulationJob, progress: Progress | None
    ) -> SimulationResult | ComparisonResult:
        cached = await _load(self._org_id, job.run_id, job.kind)
        if cached is not None:
            SIM_CACHE.labels(outcome="hit").inc()
            if progress is not None:
                progress(1.0, cached.n_iterations)
            return cached
        SIM_CACHE.labels(outcome="miss").inc()

        if settings.simulation_executor == "queue":
            return await self._via_queue(job, progress)

        with SIM_DURATION.labels(team_id=job.snapshot.team_id).time():
            result = await asyncio.to_thread(sim_jobs.execute, job, progress)
        await _store(self._org_id, result)
        return result

    async def _inline_job(self, job: SimulationJob) -> None:
        """Background run for POST /simulation/jobs in inline mode."""
        key = sim_jobs.job_key(self._org_id, job.run_id)
        try:
            result = await asyncio.to_thread(sim_jobs.execute, job, None)
            await _store(self._org_id, result)
            outcome: dict[str, Any] = {"status": "done", "pct": 1}
        except Exception as exc:  # reported through the job status
            logger.exception("Background simulation %s failed", job.run_id)
            outcome = {"status": "failed", "error": str(exc)}
        client = await _get_redis()
        if client is not None:
            try:
                await client.hset(key, mapping=outcome)
                await client.expire(key, sim_jobs.JOB_TTL_S)
            finally:
                await client.aclose()

    async def _via_queue(
        self, job: SimulationJob, progress: Progress | None
    ) -> SimulationResult | ComparisonResult:
        client = await _get_redis()
        if client is None:
            raise QueueUnavailableError("Redis is unavailable")
        pubsub = client.pubsub()
        try:
            # Subscribe before enqueueing so no event is missed; the status is also
            # polled, which covers a message lost while reconnecting.
            await pubsub.subscribe(sim_jobs.channel(job.run_id))
            await sim_jobs.enqueue(client, job)
            SIM_QUEUE_DEPTH.set(await client.llen(sim_jobs.PENDING))
            deadline = time.monotonic() + settings.simulation_job_timeout_s
            key = sim_jobs.job_key(self._org_id, job.run_id)
            while True:
                status, error = await client.hmget(key, "status", "error")
                if status == "done":
                    result = await sim_jobs.load_result(client, self._org_id, job.run_id, job.kind)
                    if result is None:
                        raise JobFailedError(f"result of {job.run_id} missing")
                    return result
                if status == "failed" or status is None:
                    raise JobFailedError(error or f"job {job.run_id} lost")
                if time.monotonic() > deadline:
                    raise JobFailedError(
                        f"job {job.run_id} still {status} after "
                        f"{settings.simulation_job_timeout_s:.0f} s"
                    )
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message and progress is not None:
                    event = json.loads(message["data"])
                    if event.get("type") == "progress":
                        progress(float(event["pct"]), int(event["n"]))
        finally:
            await pubsub.aclose()
            await client.aclose()


_BACKGROUND: set[asyncio.Task[None]] = set()


# ── Redis helpers ─────────────────────────────────────────────────────────────


async def _get_redis():  # type: ignore[no-untyped-def]
    """Return a redis.asyncio client, or None if Redis is unavailable."""
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(settings.redis_url, decode_responses=True)
        await client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable — simulation results will not be cached.")
        return None


def result_key(org_id: str, result_id: str) -> str:
    return sim_jobs.result_key(org_id, result_id)


async def _store(org_id: str, result: SimulationResult | ComparisonResult) -> None:
    client = await _get_redis()
    if client is None:
        return
    try:
        await sim_jobs.store_result(client, org_id, result)
    except Exception as exc:
        logger.warning("Failed to cache simulation result: %s", exc)
    finally:
        await client.aclose()


async def _load(
    org_id: str, run_id: str, kind: Literal["run", "compare"]
) -> SimulationResult | ComparisonResult | None:
    client = await _get_redis()
    if client is None:
        return None
    try:
        return await sim_jobs.load_result(client, org_id, run_id, kind)
    except Exception as exc:
        logger.warning("Failed to load simulation result %s: %s", run_id, exc)
        return None
    finally:
        await client.aclose()
