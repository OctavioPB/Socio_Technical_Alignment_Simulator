"""FastAPI /admin router — database management and synthetic data seeding.

Endpoints (all scoped to the caller's tenant):
    GET    /admin/stats        — graph + Redis statistics
    POST   /admin/seed         — seed synthetic demo data (idempotent)
    DELETE /admin/graph        — delete the tenant's nodes (or one team's)
    DELETE /admin/redis        — delete the tenant's cached results and profiles
    GET    /admin/validation/latest — latest predictive-validation report (ADR-019)
    PUT    /admin/engineers/{id}/employment — hire / leave dates (ADR-008)

Auth (ADR-005): the whole router requires the ``admin`` role (applied in
main.py).  Destructive calls also need ``X-Confirm-Destructive`` naming the
target — ``all`` or the team id — and are written to the audit log.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from neo4j import AsyncDriver

from apps.api.core.auth import Claims, JWTClaims
from apps.api.core.config import settings
from apps.api.models.graph_models import EmploymentUpdate
from apps.api.services.graph_service import GraphService
from apps.api.services.seeder import clear_graph, clear_redis, get_graph_stats, seed_graph

logger = logging.getLogger(__name__)
# Audit trail of destructive actions; ADR-017 moves it to the append-only decision log.
audit_logger = logging.getLogger("stas.audit")
router = APIRouter(prefix="/admin", tags=["admin"])

CONFIRM_HEADER = "X-Confirm-Destructive"


def _get_driver(request: Request) -> AsyncDriver:
    return request.app.state.neo4j_driver  # type: ignore[no-any-return]


def _require_confirmation(provided: str | None, expected: str) -> None:
    """428 unless the client echoed the exact target it means to destroy."""
    if provided != expected:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail=f"Destructive action: send header '{CONFIRM_HEADER}: {expected}' to confirm.",
        )


def _audit(action: str, claims: JWTClaims, **details: object) -> None:
    audit_logger.warning(
        "admin action %s",
        action,
        extra={
            "audit_action": action,
            "actor": claims.sub,
            "tenant": claims.tenant_id,
            **{f"audit_{k}": v for k, v in details.items()},
        },
    )


@router.get(
    "/stats",
    summary="Graph and cache statistics",
)
async def stats(claims: Claims, driver: AsyncDriver = Depends(_get_driver)) -> dict:
    """Return the tenant's node/edge counts and Redis key count."""
    try:
        return await get_graph_stats(driver, settings.redis_url, claims.tenant_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Stats query failed: {exc}",
        ) from exc


@router.post(
    "/seed",
    status_code=status.HTTP_200_OK,
    summary="Seed synthetic demo data",
)
async def seed(claims: Claims, driver: AsyncDriver = Depends(_get_driver)) -> dict:
    """Insert 4 teams (24 engineers, ~150 edges) into Neo4j.

    Uses MERGE — safe to run multiple times. Existing data is not removed first;
    call DELETE /admin/graph beforehand for a clean slate.
    """
    try:
        result = await seed_graph(driver, claims.tenant_id)
        _audit("seed", claims, engineers=result["engineers_seeded"])
        return result
    except Exception as exc:
        logger.exception("Seed failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Seed failed: {exc}",
        ) from exc


@router.delete(
    "/graph",
    status_code=status.HTTP_200_OK,
    summary="Delete the tenant's graph nodes and relationships",
)
async def delete_graph(
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
    team_id: Annotated[str | None, Query(description="Only this team; omit for all")] = None,
    confirm: Annotated[str | None, Header(alias=CONFIRM_HEADER)] = None,
) -> dict:
    """Delete the tenant's nodes (or one team's engineers). Irreversible."""
    _require_confirmation(confirm, team_id or "all")
    try:
        result = await clear_graph(driver, claims.tenant_id, team_id)
        _audit("delete_graph", claims, target=team_id or "all", **result)
        return result
    except Exception as exc:
        logger.exception("Graph clear failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Clear failed: {exc}",
        ) from exc


@router.delete(
    "/redis",
    status_code=status.HTTP_200_OK,
    summary="Delete the tenant's cached results and candidate profiles",
)
async def delete_redis_cache(
    claims: Claims,
    confirm: Annotated[str | None, Header(alias=CONFIRM_HEADER)] = None,
) -> dict:
    """Delete the tenant's simulation results and candidate profiles from Redis."""
    _require_confirmation(confirm, "all")
    try:
        result = await clear_redis(settings.redis_url, claims.tenant_id)
        _audit("delete_redis", claims, **result)
        return result
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception("Redis clear failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Redis clear failed: {exc}",
        ) from exc


@router.put(
    "/engineers/{engineer_id}/employment",
    summary="Record an engineer's hire / leave dates (hire cohort, ADR-008)",
)
async def set_employment(
    engineer_id: str,
    body: EmploymentUpdate,
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
) -> dict:
    """Set ``hired_at`` / ``left_at`` (and the simulation that predicted the hire).

    Only the fields present in the body change; an explicit null clears one.
    Leaving closes the engineer's relationships in business time (``valid_to``).
    """
    changes = body.model_dump(include=body.model_fields_set)
    hired, left = changes.get("hired_at"), changes.get("left_at")
    if hired is not None and left is not None and left <= hired:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="left_at must be after hired_at.",
        )
    found = await GraphService(driver, claims.tenant_id).set_employment(engineer_id, changes)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Engineer '{engineer_id}' not found.",
        )
    _audit("set_employment", claims, engineer=engineer_id, fields=sorted(changes))
    return {"engineer_id": engineer_id, "updated": sorted(changes)}


@router.get(
    "/validation/latest",
    summary="Latest predictive-validation report of this tenant (ADR-019)",
)
async def latest_validation_report(
    claims: Claims, driver: AsyncDriver = Depends(_get_driver)
) -> dict:
    """The newest backtest report written by the ``stas_validation`` DAG
    (``python -m validation.run --all-orgs --store``).  404 when none exists yet."""
    async with driver.session() as session:
        result = await session.run(
            """
            MATCH (r:ValidationReport {org_id: $org_id})
            RETURN r.report_json AS report ORDER BY r.created_at DESC LIMIT 1
            """,
            {"org_id": claims.tenant_id},
        )
        row = await result.single()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No validation report yet."
        )
    return json.loads(row["report"])
