"""ADR-019 against real Neo4j: folds from the event log are leakage-free, reports are
stored per tenant and served to admins only."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from neo4j import AsyncDriver

from apps.api.core.auth import require_role
from apps.api.routers import admin as admin_router
from tests.auth_helpers import bearer, enable_auth, make_token
from validation.backtest import check_leakage
from validation.data import load_folds, tenants_with_hires
from validation.run import run_for_tenants

pytestmark = pytest.mark.asyncio

ORG, TEAM = "org_val", "core"
NOW = datetime.now(tz=UTC)
T0 = NOW - timedelta(days=200)


async def _interaction(driver: AsyncDriver, s: str, t: str, when: datetime) -> None:
    from pipelines.kafka.interactions import Interaction, epoch_ms, record_interaction

    await record_interaction(
        driver,
        Interaction(
            event_id=f"val-{uuid.uuid4().hex}", rel_type="REVIEWS_PR_OF", source_id=s,
            target_id=t, ts_ms=epoch_ms(when), topic="test", system="test",
        ),
    )


@pytest.fixture()
async def world(neo4j_driver: AsyncDriver, clean_db: None) -> AsyncDriver:
    async with neo4j_driver.session() as s:
        await s.run(
            """
            UNWIND $rows AS r
            CREATE (:Engineer {id: r.id, name: r.id, skills: r.skills, seniority: 'mid',
                               team: $team, org_id: $org, hired_at: r.hired,
                               skills_at_hire: r.at_hire})
            """,
            {
                "team": TEAM,
                "org": ORG,
                "rows": [
                    {"id": "a", "skills": ["python"], "hired": None, "at_hire": None},
                    {"id": "b", "skills": ["python", "go"], "hired": None, "at_hire": None},
                    {"id": "c", "skills": ["react"], "hired": None, "at_hire": None},
                    {"id": "h", "skills": ["python", "kafka", "rust"], "hired": T0,
                     "at_hire": ["python"]},
                    # too recent: its first 90 days are not over
                    {"id": "n", "skills": ["go"], "hired": NOW - timedelta(days=10),
                     "at_hire": None},
                ],
            },
        )
        await s.run(
            """
            UNWIND [[30, 0.2], [60, 0.35], [90, 0.5]] AS o
            CREATE (:HireCohortObservation {org_id: $org, engineer_id: 'h',
                    milestone_days: o[0], closeness: o[1], employed: true})
            """,
            {"org": ORG},
        )
    await _interaction(neo4j_driver, "a", "b", T0 - timedelta(days=30))
    await _interaction(neo4j_driver, "b", "c", T0 - timedelta(days=10))
    await _interaction(neo4j_driver, "a", "c", T0 + timedelta(days=5))  # the future
    await _interaction(neo4j_driver, "h", "a", T0 + timedelta(days=10))
    await _interaction(neo4j_driver, "b", "h", T0 + timedelta(days=40))
    await _interaction(neo4j_driver, "h", "c", T0 + timedelta(days=120))  # past horizon
    return neo4j_driver


class TestLoadFolds:
    async def test_fold_from_the_log(self, world: AsyncDriver) -> None:
        folds, tau = await load_folds(world, ORG, now=NOW)
        assert [f.hire_id for f in folds] == ["h"]  # n is immature
        fold = folds[0]
        check_leakage(fold)  # no future evidence, hire absent, dated evidence only
        pairs = {frozenset((e.source_id, e.target_id)) for e in fold.snapshot.edges}
        assert pairs == {frozenset("ab"), frozenset("bc")}  # a–c happened after t0
        assert fold.observed_peers == frozenset({"a", "b"})  # h–c is past the horizon
        assert fold.observed_closeness == {30: 0.2, 60: 0.35, 90: 0.5}
        assert fold.profile_source == "at_hire" and fold.candidate.skills == ["python"]
        assert fold.retest_snapshot is not None
        assert {frozenset((e.source_id, e.target_id)) for e in fold.retest_snapshot.edges} == {
            frozenset("ab"), frozenset("bc")
        }
        assert tau["horizon_days"] == 90

    async def test_system_time_excludes_history_recorded_later(self, world: AsyncDriver) -> None:
        # every event in this test was recorded "now", long after t0
        folds, _ = await load_folds(world, ORG, now=NOW, system_time=True)
        check_leakage(folds[0])
        assert folds[0].snapshot.edges == []

    async def test_tenants(self, world: AsyncDriver) -> None:
        assert await tenants_with_hires(world) == [ORG]


@pytest.fixture()
async def http(world: AsyncDriver, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncClient]:
    enable_auth(monkeypatch)
    app = FastAPI()
    app.state.neo4j_driver = world
    app.include_router(admin_router.router, dependencies=[Depends(require_role("admin"))])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


class TestRunAndServe:
    async def test_report_written_stored_and_served(
        self, world: AsyncDriver, http: AsyncClient, tmp_path: Path
    ) -> None:
        url = "/admin/validation/latest"
        admin = bearer(make_token(org_id=ORG, org_role="org:admin"))
        assert (await http.get(url, headers=admin)).status_code == 404

        paths = await run_for_tenants(world, [ORG], tmp_path, n_iterations=30, seed=0, store=True)
        assert {p.suffix for p in paths} == {".json", ".md"}
        assert "Power statement" in next(p for p in paths if p.suffix == ".md").read_text(
            encoding="utf-8"
        )

        r = await http.get(url, headers=admin)
        assert r.status_code == 200
        body = r.json()
        assert body["n_folds"] == 1 and body["manifest"]["data_source"] == "neo4j"
        assert "tau_selection" in body["metrics"]
        assert json.dumps(body)  # serialisable

        other = bearer(make_token(org_id="org_other", org_role="org:admin"))
        assert (await http.get(url, headers=other)).status_code == 404
        member = bearer(make_token(org_id=ORG, org_role="org:member"))
        assert (await http.get(url, headers=member)).status_code == 403
