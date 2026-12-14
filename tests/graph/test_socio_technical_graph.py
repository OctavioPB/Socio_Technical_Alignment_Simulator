"""ADR-010 against real Neo4j: commit log → truck factor, congruence, robustness, and the
coordination requirements the simulation receives."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from neo4j import AsyncDriver

from apps.api.core.auth import require_auth
from apps.api.models.graph_models import CandidateInsert
from apps.api.routers import analysis as analysis_router
from apps.api.services.attrition_service import run_team_risk_analysis
from apps.api.services.graph_service import GraphService, TeamNotFoundError
from apps.api.services.simulation_engine import SimulationService
from apps.api.services.socio_technical_service import (
    attach_required_coordination,
    run_congruence,
    team_truck_factor,
)
from tests.auth_helpers import bearer, enable_auth, make_token

pytestmark = pytest.mark.asyncio

ORG, TEAM = "org_st", "core"
NOW = datetime.now(tz=UTC)


def ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


async def _engineers(driver: AsyncDriver, ids: str, org: str = ORG, team: str = TEAM) -> None:
    async with driver.session() as s:
        await s.run(
            "UNWIND $ids AS id CREATE (:Engineer {id: id, name: toUpper(id), skills: ['python'],"
            " seniority: 'mid', team: $team, org_id: $org})",
            {"ids": list(ids), "team": team, "org": org},
        )


async def _commit(driver: AsyncDriver, author: str, when: datetime, *files: str) -> None:
    from pipelines.kafka.interactions import epoch_ms, record_contribution

    await record_contribution(
        driver,
        "test",
        {
            "event_id": f"st-{uuid.uuid4().hex}",
            "author_id": author,
            "repo": "org/app",
            "commit_sha": uuid.uuid4().hex[:12],
            "files_changed": list(files),
            "timestamp": epoch_ms(when),
        },
    )


async def _interaction(driver: AsyncDriver, rel: str, s: str, t: str, when: datetime) -> None:
    from pipelines.kafka.interactions import Interaction, epoch_ms, record_interaction

    await record_interaction(
        driver,
        Interaction(
            event_id=f"st-{uuid.uuid4().hex}",
            rel_type=rel,
            source_id=s,
            target_id=t,
            ts_ms=epoch_ms(when),
            topic="test",
            system="test",
        ),
    )


@pytest.fixture()
async def team(neo4j_driver: AsyncDriver, clean_db: None) -> GraphService:
    """a & b share api.py and review each other; c & d share db.py but never talk;
    c is blocked by a's ticket.  a authors most files."""
    await _engineers(neo4j_driver, "abcd")
    await _engineers(neo4j_driver, "z", org="org_other", team="elsewhere")
    for k in range(4):
        await _commit(neo4j_driver, "a", ago(30 - k), f"src/a{k}.py")
    await _commit(neo4j_driver, "a", ago(20), "api.py")
    await _commit(neo4j_driver, "b", ago(19), "api.py")
    await _commit(neo4j_driver, "c", ago(18), "db.py")
    await _commit(neo4j_driver, "d", ago(17), "db.py")
    await _commit(neo4j_driver, "z", ago(16), "api.py")  # other tenant: invisible
    await _commit(neo4j_driver, "d", ago(400), "legacy.py")  # outside the 180-day window
    await _interaction(neo4j_driver, "REVIEWS_PR_OF", "a", "b", ago(5))
    await _interaction(neo4j_driver, "REVIEWS_PR_OF", "b", "a", ago(4))
    await _interaction(neo4j_driver, "BLOCKS_TICKET_OF", "a", "c", ago(3))
    return GraphService(neo4j_driver, ORG)


class TestCommitLog:
    async def test_get_commits_is_tenant_scoped_and_ordered(self, team: GraphService) -> None:
        _, commits = await team.get_commits(TEAM)
        assert {c.author for c in commits} == {"a", "b", "c", "d"}
        assert [c.ts for c in commits] == sorted(c.ts for c in commits)
        assert all(c.repo == "org/app" for c in commits)

    async def test_window(self, team: GraphService) -> None:
        _, commits = await team.get_commits(TEAM, since=ago(180))
        assert "legacy.py" not in {f for c in commits for f in c.files}

    async def test_unknown_team(self, team: GraphService) -> None:
        with pytest.raises(TeamNotFoundError):
            await team.get_commits("nope")


class TestTruckFactorAndRisk:
    async def test_truck_factor(self, team: GraphService) -> None:
        tf = await team_truck_factor(team, TEAM)
        assert tf is not None
        # 7 files: a0..a3 and api.py (a, shared with b), db.py (c, d), legacy.py (d).
        # Removing a orphans a0..a3 → 3/7 covered < 50 % → TF = 1.
        assert tf.removed == ["a"] and tf.value == 1
        assert tf.n_files == 7 and tf.window_days is None
        assert tf.coverage_curve == pytest.approx([1.0, 3 / 7], abs=1e-6)

    async def test_team_risk_carries_robustness_and_truck_factor(
        self, team: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        risk = await run_team_risk_analysis(neo4j_driver, TEAM, ORG)
        assert risk.truck_factor is not None and risk.truck_factor.value >= 1
        assert risk.robustness is not None
        assert len(risk.robustness.lcc) == risk.engineer_count + 1
        assert risk.bus_factor >= 0  # deprecated field still present

    async def test_no_commits_no_truck_factor(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _engineers(neo4j_driver, "xy")
        assert await team_truck_factor(GraphService(neo4j_driver, ORG), TEAM) is None


class TestCongruence:
    async def test_report(self, team: GraphService, neo4j_driver: AsyncDriver) -> None:
        report = await run_congruence(neo4j_driver, TEAM, ORG)
        # required: a–b (api.py), c–d (db.py), a–c (ticket); only a–b is an affinity tie
        assert report.n_required == 3 and report.n_covered == 1
        assert report.congruence == pytest.approx(1 / 3)
        gaps = {(g.source_id, g.target_id): g for g in report.gaps}
        assert set(gaps) == {("c", "d"), ("a", "c")}
        assert gaps[("a", "c")].via_tickets and not gaps[("a", "c")].via_files
        assert report.n_commits == 8  # window: legacy commit excluded

    async def test_snapshot_gets_requirements(self, team: GraphService) -> None:
        snap = await attach_required_coordination(team, await team.get_team_graph(TEAM))
        pairs = {(r.source_id, r.target_id) for r in snap.required_coordination or []}
        assert pairs == {("a", "b"), ("c", "d"), ("a", "c")}

    async def test_simulation_reports_congruence(
        self, team: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        cand = CandidateInsert(id="x", name="X", skills=["python"], team_id=TEAM)
        result = await SimulationService(neo4j_driver, ORG).run(TEAM, cand, n_iterations=100)
        assert result.team_congruence == pytest.approx(1 / 3, abs=1e-6)
        assert result.n_coordination_gaps == 2
        assert result.congruence_coverage is not None
        assert result.engine_version == "2.3.0"


@pytest.fixture()
async def http(
    neo4j_driver: AsyncDriver, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    enable_auth(monkeypatch)
    app = FastAPI()
    app.state.neo4j_driver = neo4j_driver
    app.include_router(analysis_router.router, dependencies=[Depends(require_auth)])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


class TestHttp:
    async def test_congruence_endpoint(self, team: GraphService, http: AsyncClient) -> None:
        r = await http.get(
            f"/analysis/teams/{TEAM}/congruence",
            headers=bearer(make_token(org_id=ORG, org_role="org:member")),
        )
        assert r.status_code == 200
        assert r.json()["n_required"] == 3

    async def test_other_tenant_gets_404(self, team: GraphService, http: AsyncClient) -> None:
        headers = bearer(make_token(org_id="org_other", org_role="org:admin"))
        r = await http.get(f"/analysis/teams/{TEAM}/congruence", headers=headers)
        assert r.status_code == 404
