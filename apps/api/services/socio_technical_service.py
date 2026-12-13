"""Socio-technical diagnostics from the commit log (ADR-010).

* Congruence: required coordination (co-change C_R = T_A·T_D·T_Aᵀ plus
  BLOCKS_TICKET_OF dependencies) versus ties in the ADR-009 affinity graph.
* Truck factor: Avelino et al. greedy removal over Degree-of-Authorship.

The math lives in ``simulation.congruence`` / ``simulation.truck_factor`` (pure);
this module only loads data and maps results to API models.  Paths only, never
file content (ADR-016).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from neo4j import AsyncDriver

from apps.api.core.config import settings
from apps.api.models.graph_models import (
    CongruenceGap,
    CongruenceReport,
    GraphSnapshot,
    RequiredCoordination,
    TruckFactorReport,
)
from apps.api.services.graph_service import GraphService, TeamNotFoundError, multiplex_config
from simulation.congruence import Requirement, congruence, coordination_requirements
from simulation.multiplex import affinity_graph
from simulation.truck_factor import Commit, truck_factor

MAX_GAPS = 50


def _ticket_pairs(snapshot: GraphSnapshot) -> list[tuple[str, str]]:
    return [
        (e.source_id, e.target_id)
        for e in snapshot.edges
        if e.relationship == "BLOCKS_TICKET_OF" and (e.decayed_weight or e.weight) > 0
    ]


def requirements_for(snapshot: GraphSnapshot, commits: list[Commit]) -> dict:
    return coordination_requirements(
        commits, [n.id for n in snapshot.nodes], ticket_pairs=_ticket_pairs(snapshot)
    )


def _required_models(reqs: dict[tuple[str, str], Requirement]) -> list[RequiredCoordination]:
    return [
        RequiredCoordination(
            source_id=r.pair[0],
            target_id=r.pair[1],
            strength=r.strength,
            via_files=r.via_files,
            via_tickets=r.via_tickets,
        )
        for r in sorted(reqs.values(), key=lambda r: r.pair)
    ]


def _window_start(days: int, until: datetime | None = None) -> datetime | None:
    if days <= 0:
        return None
    return (until or datetime.now(UTC)) - timedelta(days=days)


async def attach_required_coordination(
    graph: GraphService, snapshot: GraphSnapshot
) -> GraphSnapshot:
    """Copy of ``snapshot`` with ``required_coordination`` loaded (as of its business time)."""
    until = snapshot.as_of
    _, commits = await graph.get_commits(
        snapshot.team_id, _window_start(settings.congruence_window_days, until), until
    )
    reqs = await asyncio.to_thread(requirements_for, snapshot, commits)
    return snapshot.model_copy(update={"required_coordination": _required_models(reqs)})


async def team_truck_factor(graph: GraphService, team_id: str) -> TruckFactorReport | None:
    """Truck factor of the files the team's members changed; None without commits."""
    days = settings.truck_factor_window_days
    _, commits = await graph.get_commits(team_id, _window_start(days))
    if not commits:
        return None
    tf = await asyncio.to_thread(truck_factor, commits)
    return TruckFactorReport(
        value=tf.value,
        removed=tf.removed,
        n_files=tf.n_files,
        n_authors=tf.n_authors,
        coverage_curve=tf.coverage_curve,
        window_days=days if days > 0 else None,
    )


def _congruence_report(
    snapshot: GraphSnapshot, commits: list[Commit], window_days: int
) -> CongruenceReport:
    reqs = requirements_for(snapshot, commits)
    result = congruence(reqs, affinity_graph(snapshot, multiplex_config()))
    return CongruenceReport(
        team_id=snapshot.team_id,
        congruence=result.value,
        n_required=result.n_required,
        n_covered=result.n_covered,
        gaps=[
            CongruenceGap(
                source_id=g.pair[0],
                target_id=g.pair[1],
                strength=g.strength,
                via_files=g.via_files,
                via_tickets=g.via_tickets,
            )
            for g in result.gaps[:MAX_GAPS]
        ],
        window_days=window_days,
        n_commits=len(commits),
    )


async def run_congruence(driver: AsyncDriver, team_id: str, org_id: str) -> CongruenceReport:
    graph = GraphService(driver, org_id)
    snapshot = await graph.get_team_graph(team_id)
    if not snapshot.nodes:
        raise TeamNotFoundError(team_id)
    days = settings.congruence_window_days
    _, commits = await graph.get_commits(team_id, _window_start(days))
    return await asyncio.to_thread(_congruence_report, snapshot, commits, days)
