"""Simulation jobs: one execution path for the API process and the worker (ADR-014).

A ``SimulationJob`` carries everything a run needs (the frozen snapshot, the
candidates, the parameters and the manifest the API built), so the worker reads
neither Neo4j nor the request.  ``execute`` runs it on the engine and stamps the
manifest on the result.  The API calls ``execute`` in a thread when
``SIMULATION_EXECUTOR=inline``; with ``queue`` it enqueues the job and a worker
process (``python -m apps.api.worker``) runs it.

The queue lives on the existing Redis, with no new dependency:

* ``stas:simq:pending``: job references waiting to run (LPUSH, then BLMOVE to
  ``stas:simq:processing`` when a worker takes one);
* ``stas:sim:{org}:job:{run_id}``: a hash with the job's status (queued, running,
  done or failed), payload, progress, heartbeat, attempts and result reference.  It sits
  under the tenant's ``stas:sim:{org}:*`` prefix, so the tenant purge (seeder) removes it;
* ``sim:{run_id}:progress``: a pub/sub channel with progress, result and error events;
  the SSE endpoint relays it;
* results are cached where the API has always cached them
  (``stas:sim:{org}:{result_id}``), and comparisons at ``stas:sim:{org}:cmp:{run_id}``.

A worker that dies leaves its job in ``processing`` with a stale heartbeat; any worker
re-queues such jobs (``requeue_stale``), up to ``MAX_ATTEMPTS`` runs.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Literal

from pydantic import BaseModel

from apps.api.models.graph_models import CandidateInsert, GraphSnapshot
from apps.api.services.graph_service import edge_model_config, multiplex_config
from simulation.edge_model import EdgeModelKind
from simulation.models import ComparisonResult, RunManifest, SimulationResult
from simulation.monte_carlo import SimulationEngine

PENDING = "stas:simq:pending"
PROCESSING = "stas:simq:processing"
MAX_ATTEMPTS = 3
STALE_AFTER_S = 120.0  # a running job without a heartbeat for this long is re-queued
JOB_TTL_S = 86_400
RESULT_TTL_S = 86_400

JobStatus = Literal["queued", "running", "done", "failed"]
Progress = Callable[[float, int], None]

# ── Engines ───────────────────────────────────────────────────────────────────

_engine = SimulationEngine(multiplex_config(), edge_model_config())
_engines: dict[str, SimulationEngine] = {}


def default_engine() -> SimulationEngine:
    return _engine


def engine_for(edge_model: EdgeModelKind | None) -> SimulationEngine:
    """The engine for a requested edge model (ADR-012); None = deployment default."""
    if edge_model is None or edge_model == _engine.edge_model.kind:
        return _engine
    if edge_model not in _engines:
        _engines[edge_model] = SimulationEngine(
            _engine.multiplex, replace(_engine.edge_model, kind=edge_model)
        )
    return _engines[edge_model]


# ── Jobs ──────────────────────────────────────────────────────────────────────


class SimulationJob(BaseModel):
    """A self-contained simulation request (what the queue carries)."""

    run_id: str
    org_id: str
    kind: Literal["run", "compare"]
    snapshot: GraphSnapshot
    candidates: list[CandidateInsert]
    n_iterations: int
    seed: int
    mcse_tolerance: float | None = None
    edge_model: EdgeModelKind | None = None
    # kind=run: the run's manifest.  kind=compare: the comparison's manifest first,
    # then one stand-alone-run manifest per candidate (their marginals share its key).
    manifests: list[RunManifest]


def execute(
    job: SimulationJob, progress: Progress | None = None
) -> SimulationResult | ComparisonResult:
    """Run the job on the engine; result ids and manifests come from the job."""
    engine = engine_for(job.edge_model)
    if job.kind == "run":
        result = engine.run(
            job.snapshot,
            job.candidates[0],
            n_iterations=job.n_iterations,
            seed=job.seed,
            progress_callback=progress,
            mcse_tolerance=job.mcse_tolerance,
        )
        return stamp(result, job.manifests[0])

    comparison = engine.compare(
        job.snapshot, job.candidates, n_iterations=job.n_iterations, seed=job.seed
    )
    results = [stamp(r, m) for r, m in zip(comparison.results, job.manifests[1:], strict=True)]
    head = job.manifests[0].model_copy(update={"n_iterations_used": comparison.n_iterations})
    return comparison.model_copy(
        update={"comparison_id": head.run_id, "results": results, "manifest": head}
    )


def stamp(result: SimulationResult, manifest: RunManifest) -> SimulationResult:
    """The result under its content-derived id, with its manifest."""
    m = manifest.model_copy(update={"n_iterations_used": result.n_iterations})
    return result.model_copy(update={"result_id": m.run_id, "manifest": m})


# ── Redis keys ────────────────────────────────────────────────────────────────


def result_key(org_id: str, result_id: str) -> str:
    return f"stas:sim:{org_id}:{result_id}"


def comparison_key(org_id: str, run_id: str) -> str:
    return f"stas:sim:{org_id}:cmp:{run_id}"


def job_key(org_id: str, run_id: str) -> str:
    return f"stas:sim:{org_id}:job:{run_id}"


def channel(run_id: str) -> str:
    return f"sim:{run_id}:progress"


def job_ref(org_id: str, run_id: str) -> str:
    return json.dumps([org_id, run_id])


def parse_ref(ref: str) -> tuple[str, str]:
    org_id, run_id = json.loads(ref)
    return org_id, run_id


# ── Redis operations (client: redis.asyncio, decode_responses=True) ───────────


async def store_result(
    client: Any, org_id: str, result: SimulationResult | ComparisonResult
) -> None:
    if isinstance(result, ComparisonResult):
        for r in result.results:
            await client.setex(result_key(org_id, r.result_id), RESULT_TTL_S, r.model_dump_json())
        await client.setex(
            comparison_key(org_id, result.comparison_id), RESULT_TTL_S, result.model_dump_json()
        )
    else:
        await client.setex(
            result_key(org_id, result.result_id), RESULT_TTL_S, result.model_dump_json()
        )


async def load_result(
    client: Any, org_id: str, run_id: str, kind: Literal["run", "compare"]
) -> SimulationResult | ComparisonResult | None:
    if kind == "compare":
        raw = await client.get(comparison_key(org_id, run_id))
        return ComparisonResult.model_validate_json(raw) if raw else None
    raw = await client.get(result_key(org_id, run_id))
    return SimulationResult.model_validate_json(raw) if raw else None


async def enqueue(client: Any, job: SimulationJob) -> bool:
    """Queue the job unless the same run is already queued or running.

    Returns False when it was already in flight (same run_id = same inputs).
    """
    key = job_key(job.org_id, job.run_id)
    status = await client.hget(key, "status")
    if status in ("queued", "running"):
        return False
    await client.hset(
        key,
        mapping={
            "status": "queued",
            "kind": job.kind,
            "payload": job.model_dump_json(),
            "attempts": 0,
            "pct": 0,
            "enqueued_at": time.time(),
        },
    )
    await client.hdel(key, "error")
    await client.expire(key, JOB_TTL_S)
    await client.lpush(PENDING, job_ref(job.org_id, job.run_id))
    return True


async def job_status(client: Any, org_id: str, run_id: str) -> dict[str, Any] | None:
    raw = await client.hgetall(job_key(org_id, run_id))
    if not raw:
        return None
    return {
        "run_id": run_id,
        "kind": raw.get("kind"),
        "status": raw.get("status"),
        "progress": float(raw.get("pct") or 0),
        "attempts": int(raw.get("attempts") or 0),
        "error": raw.get("error"),
    }


async def publish(client: Any, run_id: str, event: dict[str, Any]) -> None:
    await client.publish(channel(run_id), json.dumps(event))


async def requeue_stale(client: Any, now: float | None = None) -> int:
    """Put jobs whose worker stopped heart-beating back in the queue; return how many."""
    now = time.time() if now is None else now
    moved = 0
    for ref in await client.lrange(PROCESSING, 0, -1):
        org_id, run_id = parse_ref(ref)
        key = job_key(org_id, run_id)
        info = await client.hmget(key, "status", "heartbeat", "attempts")
        status, heartbeat, attempts = info
        if status != "running":
            # finished (or expired) but not removed: the worker died after finishing
            await client.lrem(PROCESSING, 1, ref)
            continue
        if heartbeat is not None and now - float(heartbeat) < STALE_AFTER_S:
            continue
        if await client.lrem(PROCESSING, 1, ref) == 0:
            continue  # another worker got there first
        moved += 1
        if int(attempts or 0) >= MAX_ATTEMPTS:
            await client.hset(key, mapping={"status": "failed", "error": "worker lost"})
            await publish(client, run_id, {"type": "error", "detail": "worker lost"})
        else:
            await client.hset(key, "status", "queued")
            await client.rpush(PENDING, ref)
    return moved
