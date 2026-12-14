"""Build backtest folds from Neo4j (ADR-008 data) for one tenant (ADR-019).

For each engineer with ``hired_at`` whose first ``horizon`` days are over:

* snapshot: ``GraphService.get_snapshot(team, as_of=t0 − 1 s, window_days=365)`` — the
  interaction log only (undated baselines are excluded by the window), events that
  *happened* before t0.  History imported after t0 still counts: it existed at t0, and
  the leakage check is on business time.  ``system_time=True`` adds ``known_at=t0``
  to reproduce exactly what STAS had recorded then (e.g. to audit a past prediction);
  that excludes backfilled history;
* retest snapshot: the same, one week earlier;
* profile: ``Engineer.skills_at_hire`` when recorded, else the current ``skills``
  (flagged ``profile_source = "current"``: a leakage risk the report counts);
* observed peers: teammates with ≥ 1 affinity contact with the hire in (t0, t0 + horizon];
* observed closeness: the hire-cohort observations (``HireCohortObservation``) at
  +30/+60/+90 days, while still employed;
* interview score: ``Engineer.interview_score`` when a deployer supplied one.

Also scores the ADR-009 decay τ by how well decayed strength at each t0 predicts the
next ``horizon`` days of contacts (``simulation.multiplex.tau_backtest``).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from neo4j import AsyncDriver

from apps.api.models.graph_models import CandidateInsert
from apps.api.services.graph_service import GraphService, TeamNotFoundError
from simulation.multiplex import tau_backtest
from validation.backtest import DEFAULT_HORIZON_DAYS, MILESTONES, Fold

SNAPSHOT_WINDOW_DAYS = 365
RETEST_GAP = timedelta(days=7)
TAUS = (30.0, 90.0, 180.0, None)

_HIRES_QUERY = """
MATCH (e:Engineer {org_id: $org_id})
WHERE e.hired_at IS NOT NULL AND e.hired_at <= $latest
OPTIONAL MATCH (o:HireCohortObservation {org_id: $org_id, engineer_id: e.id})
WHERE o.milestone_days IN $milestones AND coalesce(o.employed, true)
WITH e, collect({days: o.milestone_days, closeness: o.closeness}) AS obs
RETURN e.id AS id, e.team AS team, e.hired_at AS hired_at,
       e.skills AS skills, e.skills_at_hire AS skills_at_hire,
       e.interview_score AS interview_score, obs
ORDER BY hired_at, id
"""

_ORGS_QUERY = """
MATCH (e:Engineer) WHERE e.hired_at IS NOT NULL AND e.org_id IS NOT NULL
RETURN DISTINCT e.org_id AS org_id ORDER BY org_id
"""


def _dt(value: Any) -> datetime:
    value = value.to_native() if hasattr(value, "to_native") else value
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def tenants_with_hires(driver: AsyncDriver) -> list[str]:
    async with driver.session() as session:
        result = await session.run(_ORGS_QUERY)
        return [r["org_id"] for r in await result.data()]


async def load_folds(
    driver: AsyncDriver,
    org_id: str,
    now: datetime | None = None,
    horizon_days: int = DEFAULT_HORIZON_DAYS,
    system_time: bool = False,
) -> tuple[list[Fold], dict[str, Any]]:
    """(folds, τ-selection report) for ``org_id``.  Immature hires are skipped."""
    now = now or datetime.now(UTC)
    graph = GraphService(driver, org_id)
    async with driver.session() as session:
        result = await session.run(
            _HIRES_QUERY,
            {
                "org_id": org_id,
                "latest": now - timedelta(days=horizon_days),
                "milestones": list(MILESTONES),
            },
        )
        hires = await result.data()

    folds: list[Fold] = []
    tau_scores: dict[str, list[float]] = defaultdict(list)
    skipped: dict[str, int] = defaultdict(int)
    for h in hires:
        t0 = _dt(h["hired_at"])
        hire = h["id"]
        snapshot = await graph.get_snapshot(
            h["team"], as_of=t0 - timedelta(seconds=1),
            window_days=SNAPSHOT_WINDOW_DAYS, known_at=t0 if system_time else None,
        )
        if not snapshot.nodes:
            skipped["empty_team_at_t0"] += 1
            continue
        retest = await graph.get_snapshot(
            h["team"], as_of=t0 - RETEST_GAP - timedelta(seconds=1),
            window_days=SNAPSHOT_WINDOW_DAYS,
            known_at=t0 - RETEST_GAP if system_time else None,
        )
        try:
            _, contacts = await graph.get_contacts(
                h["team"], since=t0 - timedelta(days=SNAPSHOT_WINDOW_DAYS),
                until=t0 + timedelta(days=horizon_days),
            )
        except TeamNotFoundError:
            skipped["team_gone"] += 1
            continue
        members = {n.id for n in snapshot.nodes}
        peers = frozenset(
            (t if s == hire else s)
            for s, t, ts in contacts
            if ts > t0 and hire in (s, t) and (t if s == hire else s) in members
        )
        for tau, auc in tau_backtest(contacts, members, cutoff=t0, horizon_days=horizon_days,
                                     taus=TAUS).items():
            if auc is not None:
                tau_scores[tau].append(auc)

        at_hire = h["skills_at_hire"]
        folds.append(
            Fold(
                hire_id=hire,
                team_id=h["team"],
                t0=t0,
                snapshot=snapshot,
                candidate=CandidateInsert(
                    id=hire, name=hire, skills=list(at_hire or h["skills"] or []),
                    team_id=h["team"],
                ),
                observed_peers=peers,
                observed_closeness={
                    int(o["days"]): float(o["closeness"])
                    for o in h["obs"]
                    if o["days"] is not None and o["closeness"] is not None
                },
                profile_source="at_hire" if at_hire else "current",
                retest_snapshot=retest if retest.nodes else None,
                interview_score=(
                    float(h["interview_score"]) if h["interview_score"] is not None else None
                ),
                org_id=org_id,
            )
        )

    tau_report = {
        "method": "ROC AUC of decayed strength at t0 for contact in the next horizon "
        "(simulation.multiplex.tau_backtest), averaged over hires' teams",
        "horizon_days": horizon_days,
        "mean_auc_by_tau": {
            k: round(float(np.mean(v)), 6) for k, v in sorted(tau_scores.items())
        },
        "n_teams_scored": max((len(v) for v in tau_scores.values()), default=0),
        "best_tau": (
            max(tau_scores, key=lambda k: float(np.mean(tau_scores[k]))) if tau_scores else None
        ),
        "skipped": dict(skipped),
    }
    return folds, tau_report
