"""Multiplex and temporal diagnostics for a team (ADR-009) — read-only.

* ``run_multiplex_analysis`` — per-layer degree and strength, versatility
  (multiplex PageRank) versus PageRank of the merged graph, and who is
  important in a way the merged graph hides.
* ``run_reachability`` — how many days information leaving one engineer takes to
  reach each other member over time-respecting paths of logged interactions.
"""

from __future__ import annotations

import asyncio
import math
import statistics
from datetime import UTC, datetime, timedelta

from neo4j import AsyncDriver

from apps.api.models.graph_models import (
    EngineerVersatility,
    GraphSnapshot,
    MultiplexReport,
    ReachedEngineer,
    TemporalReachability,
)
from apps.api.services.graph_service import GraphService, TeamNotFoundError
from simulation.multiplex import (
    LAYER_OF,
    LAYERS,
    layer_weights,
    multiplex_pagerank,
    ranks,
    temporal_reachability,
)

DEFAULT_REACHABILITY_DAYS = 90


def _multiplex_report(snapshot: GraphSnapshot) -> MultiplexReport:
    nodes = [n.id for n in snapshot.nodes]
    member = set(nodes)
    layers = {
        layer: {p: w for p, w in weights.items() if p[0] in member and p[1] in member}
        for layer, weights in layer_weights(snapshot.edges).items()
    }
    v = multiplex_pagerank(nodes, layers)
    v_rank, a_rank = ranks(v.versatility), ranks(v.aggregate)
    quartile = max(1, math.ceil(len(nodes) / 4))

    engineers = []
    for node in snapshot.nodes:
        degree = {layer: 0 for layer in LAYERS}
        strength = {layer: 0.0 for layer in LAYERS}
        for layer, weights in layers.items():
            for (a, b), w in weights.items():
                if node.id in (a, b):
                    degree[layer] += 1
                    strength[layer] += w
        engineers.append(
            EngineerVersatility(
                engineer_id=node.id,
                name=node.name,
                layer_degree=degree,
                layer_strength={k: round(s, 6) for k, s in strength.items()},
                versatility=round(v.versatility[node.id], 6),
                aggregate_pagerank=round(v.aggregate[node.id], 6),
                versatility_rank=v_rank[node.id],
                aggregate_rank=a_rank[node.id],
                hidden_importance=v_rank[node.id] <= quartile < a_rank[node.id],
            )
        )
    engineers.sort(key=lambda e: e.versatility_rank)
    taus = snapshot.decay_tau_days
    return MultiplexReport(
        team_id=snapshot.team_id,
        layers=v.layers,
        coupling=round(v.coupling, 6),
        decay_tau_days=(
            {LAYER_OF[rel]: tau for rel, tau in sorted(taus.items())} if taus else None
        ),
        engineers=engineers,
    )


async def run_multiplex_analysis(
    driver: AsyncDriver, team_id: str, org_id: str
) -> MultiplexReport:
    snapshot = await GraphService(driver, org_id).get_team_graph(team_id)
    if not snapshot.nodes:
        raise TeamNotFoundError(team_id)
    return await asyncio.to_thread(_multiplex_report, snapshot)


async def run_reachability(
    driver: AsyncDriver,
    team_id: str,
    source_id: str,
    org_id: str,
    since: datetime | None = None,
    until: datetime | None = None,
) -> TemporalReachability:
    """Raises TeamNotFoundError (team) or LookupError (source not in the team)."""
    until = _utc(until) or datetime.now(tz=UTC)
    since = _utc(since) or until - timedelta(days=DEFAULT_REACHABILITY_DAYS)
    if since >= until:
        raise ValueError("since must be before until")

    nodes, contacts = await GraphService(driver, org_id).get_contacts(team_id, since, until)
    names = {n.id: n.name for n in nodes}
    if source_id not in names:
        raise LookupError(f"Engineer '{source_id}' is not a current member of '{team_id}'")

    arrival = temporal_reachability(contacts, source_id, since, until)
    reached = sorted(
        (
            ReachedEngineer(
                engineer_id=eid,
                name=names[eid],
                arrived_at=t,
                days=round((t - since).total_seconds() / 86_400, 4),
            )
            for eid, t in arrival.items()
            if eid != source_id and eid in names
        ),
        key=lambda r: (r.days, r.engineer_id),
    )
    others = len(names) - 1
    return TemporalReachability(
        team_id=team_id,
        source_id=source_id,
        since=since,
        until=until,
        reached=reached,
        unreachable=sorted(set(names) - set(arrival)),
        reached_fraction=round(len(reached) / others, 6) if others else 0.0,
        median_days=statistics.median(r.days for r in reached) if reached else None,
    )


def _utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)
