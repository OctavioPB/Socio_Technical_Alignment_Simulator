"""FastAPI router — /simulation endpoints.

POST /simulation/run              — synchronous (≤ 200 nodes, ≤ 1 000 iterations)
POST /simulation/run-stream       — SSE stream with progress for large runs
POST /simulation/compare          — paired comparison of 2–5 candidates (ADR-007)
POST /simulation/jobs             — queue a run or comparison, return its run_id (ADR-014)
GET  /simulation/jobs/{run_id}    — job status and progress
GET  /simulation/results/{id}     — retrieve a cached result by result_id
GET  /simulation/comparisons/{id} — retrieve a cached comparison
POST /simulation/share/{id}       — create a shareable token for a result
GET  /simulation/report/{token}   — fetch a shared result by token (no auth)

Auth (ADR-005): ``router`` is mounted with ``require_auth`` in main.py; running
or sharing a simulation additionally needs the ``recruiter`` role.  The public
report lives on ``public_router``, the only route here mounted without auth.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from neo4j import AsyncDriver

from apps.api.core.auth import Claims, require_role
from apps.api.core.config import settings
from apps.api.core.rate_limit import SIM_RUN_LIMIT, limiter
from apps.api.services.graph_service import TeamNotFoundError
from apps.api.services.simulation_engine import (
    JobFailedError,
    QueueUnavailableError,
    SimulationService,
)
from simulation.models import (
    ComparisonRequest,
    ComparisonResult,
    JobRequest,
    JobStatus,
    SimulationRequest,
    SimulationResult,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/simulation", tags=["simulation"])
public_router = APIRouter(prefix="/simulation", tags=["simulation"])

_RECRUITER = [Depends(require_role("recruiter"))]

_SYNC_NODE_LIMIT = 200
_SYNC_ITER_LIMIT = 1_000


# ── Dependency ────────────────────────────────────────────────────────────────


def _get_driver(request: Request) -> AsyncDriver:
    return request.app.state.neo4j_driver


def _get_service(
    claims: Claims, driver: AsyncDriver = Depends(_get_driver)
) -> SimulationService:
    return SimulationService(driver, claims.tenant_id, requested_by=claims.sub)


def _team_not_found(exc: TeamNotFoundError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _job_error(exc: Exception) -> HTTPException:
    """Queue mode (ADR-014): Redis down → 503; failed or timed-out job → 504."""
    if isinstance(exc, QueueUnavailableError):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, detail=str(exc))


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.post(
    "/run",
    response_model=SimulationResult,
    summary="Run a synchronous simulation (small graphs)",
    status_code=status.HTTP_200_OK,
    dependencies=_RECRUITER,
)
@limiter.limit(SIM_RUN_LIMIT)
async def run_simulation(
    request: Request,
    body: SimulationRequest,
    service: SimulationService = Depends(_get_service),
) -> SimulationResult:
    """Synchronous endpoint for graphs ≤ 200 nodes and ≤ 1 000 iterations.

    For larger runs use POST /simulation/run-stream.
    """
    if body.n_iterations > _SYNC_ITER_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"n_iterations={body.n_iterations} exceeds the sync limit"
                f" ({_SYNC_ITER_LIMIT}).  Use /simulation/run-stream instead."
            ),
        )
    try:
        return await service.run(
            team_id=body.team_id,
            candidate=body.candidate,
            n_iterations=body.n_iterations,
            seed=body.seed,
            mcse_tolerance=body.mcse_tolerance,
            edge_model=body.edge_model,
        )
    except TeamNotFoundError as exc:
        raise _team_not_found(exc) from exc
    except (QueueUnavailableError, JobFailedError) as exc:
        raise _job_error(exc) from exc


@router.post(
    "/compare",
    response_model=ComparisonResult,
    summary="Paired comparison of 2–5 candidates under common random numbers",
    status_code=status.HTTP_200_OK,
    dependencies=_RECRUITER,
)
@limiter.limit(SIM_RUN_LIMIT)
async def compare_candidates(
    request: Request,
    body: ComparisonRequest,
    service: SimulationService = Depends(_get_service),
) -> ComparisonResult:
    """Simulate each candidate against the same team perturbations.

    Returns each candidate's marginal result plus, for every pair, the distribution
    of the per-iteration difference and P(A better than B), and P(best) per metric.
    The work grows linearly with the number of candidates, so the sync iteration
    limit applies to iterations × candidates.
    """
    ids = [c.id for c in body.candidates]
    if len(set(ids)) != len(ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Candidate ids must be unique.",
        )
    budget = body.n_iterations * len(body.candidates)
    if budget > _SYNC_ITER_LIMIT * 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"n_iterations × candidates = {budget} exceeds the sync budget"
                f" ({_SYNC_ITER_LIMIT * 2})."
            ),
        )
    try:
        return await service.compare(
            team_id=body.team_id,
            candidates=body.candidates,
            n_iterations=body.n_iterations,
            seed=body.seed,
            edge_model=body.edge_model,
        )
    except TeamNotFoundError as exc:
        raise _team_not_found(exc) from exc
    except (QueueUnavailableError, JobFailedError) as exc:
        raise _job_error(exc) from exc


@router.post(
    "/jobs",
    response_model=JobStatus,
    summary="Queue a simulation or comparison and return its run_id (ADR-014)",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=_RECRUITER,
)
@limiter.limit(SIM_RUN_LIMIT)
async def submit_job(
    request: Request,
    body: JobRequest,
    service: SimulationService = Depends(_get_service),
) -> JobStatus:
    """Return at once; poll GET /simulation/jobs/{run_id}, then fetch the result.

    The run_id is derived from the inputs, so the same request returns the same id,
    and a request whose result is already cached is ``done`` immediately.
    """
    ids = [c.id for c in body.candidates]
    if len(set(ids)) != len(ids):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Candidate ids must be unique.",
        )
    kind = "run" if len(body.candidates) == 1 else "compare"
    if kind == "compare" and body.mcse_tolerance is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="mcse_tolerance applies to single runs only.",
        )
    try:
        job = await service.submit(
            kind,
            team_id=body.team_id,
            candidates=body.candidates,
            n_iterations=body.n_iterations,
            seed=body.seed,
            mcse_tolerance=body.mcse_tolerance,
            edge_model=body.edge_model,
        )
    except TeamNotFoundError as exc:
        raise _team_not_found(exc) from exc
    except QueueUnavailableError as exc:
        raise _job_error(exc) from exc
    return JobStatus.model_validate(job)


@router.get(
    "/jobs/{run_id}",
    response_model=JobStatus,
    summary="Status and progress of a queued simulation",
)
async def get_job(
    run_id: str,
    service: SimulationService = Depends(_get_service),
) -> JobStatus:
    job = await service.job_status(run_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Simulation job '{run_id}' not found or expired.",
        )
    return JobStatus.model_validate(job)


@router.post(
    "/run-stream",
    summary="Stream a simulation (large graphs / many iterations)",
    response_class=StreamingResponse,
    dependencies=_RECRUITER,
)
@limiter.limit(SIM_RUN_LIMIT)
async def run_simulation_stream(
    request: Request,
    body: SimulationRequest,
    service: SimulationService = Depends(_get_service),
) -> StreamingResponse:
    """SSE stream that emits progress events every 100 iterations, then the result.

    Event types:
      {"type": "progress", "pct": 0.25, "n": 250}
      {"type": "result",   "data": { ...SimulationResult... }}
      {"type": "error",    "detail": "..."}
    """

    async def event_stream() -> AsyncGenerator[str, None]:
        queue: asyncio.Queue[dict] = asyncio.Queue()
        loop = asyncio.get_event_loop()

        def _on_progress(pct: float, n: int) -> None:
            loop.call_soon_threadsafe(
                queue.put_nowait,
                {"type": "progress", "pct": round(pct, 2), "n": n},
            )

        async def _run() -> None:
            try:
                result = await service.run(
                    team_id=body.team_id,
                    candidate=body.candidate,
                    n_iterations=body.n_iterations,
                    seed=body.seed,
                    progress_callback=_on_progress,
                    mcse_tolerance=body.mcse_tolerance,
                    edge_model=body.edge_model,
                )
                await queue.put({"type": "result", "data": result.model_dump()})
            except (TeamNotFoundError, QueueUnavailableError, JobFailedError) as exc:
                await queue.put({"type": "error", "detail": str(exc)})
            except Exception as exc:
                logger.exception("Simulation stream failed")
                await queue.put({"type": "error", "detail": str(exc)})

        sim_task = asyncio.create_task(_run())

        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.5)
            except TimeoutError:
                # Keep the connection alive while simulation runs
                yield ": keepalive\n\n"
                continue

            yield f"data: {json.dumps(event)}\n\n"

            if event["type"] in ("result", "error"):
                break

        await sim_task  # propagate any unhandled exception

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.get(
    "/results/{result_id}",
    response_model=SimulationResult,
    summary="Retrieve a cached simulation result",
)
async def get_result(
    result_id: str,
    service: SimulationService = Depends(_get_service),
) -> SimulationResult:
    """Fetch a previously completed simulation result from the Redis cache.

    Results are retained for 24 hours after the run completes.
    """
    result = await service.get_result(result_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Simulation result '{result_id}' not found or expired.",
        )
    return result


@router.get(
    "/comparisons/{comparison_id}",
    response_model=ComparisonResult,
    summary="Retrieve a cached comparison",
)
async def get_comparison(
    comparison_id: str,
    service: SimulationService = Depends(_get_service),
) -> ComparisonResult:
    comparison = await service.get_comparison(comparison_id)
    if comparison is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Comparison '{comparison_id}' not found or expired.",
        )
    return comparison


# ── Shareable report endpoints ────────────────────────────────────────────────

_REPORT_TTL = 86_400 * 7  # 7 days
_REPORT_KEY = "stas:report:{}"


async def _report_redis():
    """Return a redis.asyncio client for report storage, or None."""
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(settings.redis_url, decode_responses=True)
        await client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable — shareable reports will not be stored.")
        return None


@router.post(
    "/share/{result_id}",
    response_model=dict[str, str],
    status_code=status.HTTP_201_CREATED,
    summary="Create a shareable token for a simulation result",
    dependencies=_RECRUITER,
)
async def share_result(
    result_id: str,
    service: SimulationService = Depends(_get_service),
) -> dict[str, str]:
    """Generate a shareable URL token for a simulation result.

    The token grants read-only access to the report for 7 days without
    requiring authentication — suitable for sharing with hiring managers.
    """
    result = await service.get_result(result_id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Simulation result '{result_id}' not found or expired.",
        )

    token = str(uuid.uuid4())
    client = await _report_redis()
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis unavailable — cannot create shareable report.",
        )
    try:
        await client.setex(_REPORT_KEY.format(token), _REPORT_TTL, result.model_dump_json())
    finally:
        await client.aclose()

    return {"token": token}


@public_router.get(
    "/report/{token}",
    response_model=SimulationResult,
    summary="Retrieve a shared simulation report by token (no auth required)",
)
async def get_shared_report(token: str) -> SimulationResult:
    """Fetch a shared simulation report using its token.

    No authentication is required — the token grants read-only access.
    Reports expire after 7 days.
    """
    client = await _report_redis()
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis unavailable.",
        )
    try:
        raw = await client.get(_REPORT_KEY.format(token))
    finally:
        await client.aclose()

    if not raw:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Report token '{token}' not found or has expired.",
        )

    return SimulationResult.model_validate_json(raw)
