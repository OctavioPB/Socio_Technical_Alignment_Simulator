"""FastAPI /analysis router.

POST /analysis/attrition                      — impact of removing one engineer
GET  /analysis/risk/{team_id}                 — silo + bus-factor risk for a team
GET  /analysis/teams/{team_id}/multiplex      — per-layer degree + versatility (ADR-009)
GET  /analysis/teams/{team_id}/congruence     — socio-technical congruence (ADR-010)
GET  /analysis/teams/{team_id}/reachability   — time-respecting reachability (ADR-009)

Auth (ADR-005): mounted with ``require_auth``; the what-if attrition analysis
needs ``recruiter``.  Both are scoped to the caller's tenant.
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from neo4j import AsyncDriver

from apps.api.core.auth import Claims, require_role
from apps.api.models.graph_models import (
    AttritionRequest,
    AttritionResult,
    CongruenceReport,
    MultiplexReport,
    TeamRisk,
    TemporalReachability,
)
from apps.api.services.attrition_service import run_attrition_analysis, run_team_risk_analysis
from apps.api.services.graph_service import TeamNotFoundError
from apps.api.services.multiplex_service import run_multiplex_analysis, run_reachability
from apps.api.services.socio_technical_service import run_congruence

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analysis", tags=["analysis"])


def _get_driver(request: Request) -> AsyncDriver:
    return request.app.state.neo4j_driver  # type: ignore[no-any-return]


@router.post(
    "/attrition",
    response_model=AttritionResult,
    summary="Compute connectivity impact of removing an engineer",
    dependencies=[Depends(require_role("recruiter"))],
)
async def attrition_impact(
    body: AttritionRequest,
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
) -> AttritionResult:
    """Deterministic analysis of how team connectivity degrades if one engineer leaves.

    Returns per-engineer closeness delta and aggregate team metrics
    (avg closeness before/after, graph fragmentation).
    """
    try:
        return await run_attrition_analysis(
            driver, body.team_id, body.engineer_id, claims.tenant_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Attrition analysis failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Analysis failed: {exc}",
        ) from exc


@router.get(
    "/risk/{team_id}",
    response_model=TeamRisk,
    summary="Silo and bus-factor risk analysis for a team",
)
async def team_risk(
    team_id: str,
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
) -> TeamRisk:
    """Compute removal impact for every engineer in a team.

    Returns a resilience score, bus factor count, and per-engineer risk
    ranked by how much team connectivity drops if that engineer leaves.
    Engineers with betweenness > mean + 1σ are flagged as critical-path.
    """
    try:
        return await run_team_risk_analysis(driver, team_id, claims.tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Team risk analysis failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Risk analysis failed: {exc}",
        ) from exc


@router.get(
    "/teams/{team_id}/multiplex",
    response_model=MultiplexReport,
    summary="Per-layer collaboration and versatility (multiplex PageRank)",
)
async def team_multiplex(
    team_id: str,
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
) -> MultiplexReport:
    """Each engineer's ties per layer (review, help, pair, dependency), and their
    versatility next to PageRank of the merged graph.  ``hidden_importance`` flags
    people the merged graph under-ranks (ADR-009).  Diagnostic only."""
    try:
        return await run_multiplex_analysis(driver, team_id, claims.tenant_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}/reachability",
    response_model=TemporalReachability,
    summary="How long information from one engineer takes to reach the team",
)
async def team_reachability(
    team_id: str,
    claims: Claims,
    source_id: str = Query(..., description="Engineer the information starts from"),
    since: datetime | None = Query(None, description="Window start (default: until − 90 d)"),
    until: datetime | None = Query(None, description="Window end (default: now)"),
    driver: AsyncDriver = Depends(_get_driver),
) -> TemporalReachability:
    """Earliest arrival over time-respecting paths of logged review / help / pair
    interactions (Holme & Saramäki).  Deterministic diagnostic (ADR-009)."""
    try:
        return await run_reachability(driver, team_id, source_id, claims.tenant_id, since, until)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:  # also TeamNotFoundError
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/teams/{team_id}/congruence",
    response_model=CongruenceReport,
    summary="Socio-technical congruence: required vs actual coordination",
)
async def team_congruence(
    team_id: str,
    claims: Claims,
    driver: AsyncDriver = Depends(_get_driver),
) -> CongruenceReport:
    """Share of engineer pairs whose work requires coordination (co-changed files,
    ticket dependencies) who actually collaborate, with the strongest uncovered
    pairs.  A diagnostic, not a guarantee of productivity (ADR-010)."""
    try:
        return await run_congruence(driver, team_id, claims.tenant_id)
    except TeamNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
