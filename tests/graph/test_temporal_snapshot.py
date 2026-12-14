"""ADR-008 — "as-of" graph reconstruction and hire/leave dates, against real Neo4j."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from neo4j import AsyncDriver

from apps.api.core.auth import require_auth, require_role
from apps.api.routers import admin as admin_router
from apps.api.routers import graph as graph_router
from apps.api.services.graph_service import GraphService
from pipelines.kafka import topics
from pipelines.kafka.interactions import interaction_from_record, record_interaction
from tests.auth_helpers import bearer, enable_auth, make_token

pytestmark = pytest.mark.asyncio

ORG, TEAM = "org_t", "core"
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def day(n: int) -> datetime:
    return T0 + timedelta(days=n)


async def _engineers(driver: AsyncDriver) -> None:
    """ana, bo: founding members · cy: hired on day 20 · dee: left on day 15."""
    rows = [("ana", None, None), ("bo", None, None), ("cy", day(20), None), ("dee", None, day(15))]
    async with driver.session() as session:
        for eid, hired, left in rows:
            await session.run(
                "CREATE (:Engineer {id: $id, name: $id, skills: [], seniority: 'mid',"
                " team: $team, org_id: $org, hired_at: $hired, left_at: $left})",
                {"id": eid, "team": TEAM, "org": ORG, "hired": hired, "left": left},
            )


async def _review(driver: AsyncDriver, eid: str, reviewer: str, author: str, d: int) -> None:
    record = {
        "event_id": eid,
        "reviewer_id": reviewer,
        "author_id": author,
        "repo": "acme/core",
        "pr_number": 1,
        "timestamp": int(day(d).timestamp() * 1000),
        "files_changed": [],
    }
    ev = interaction_from_record(topics.PR_REVIEWED, record)
    assert ev is not None
    await record_interaction(driver, ev)


def _edges(snapshot) -> dict[tuple[str, str], float]:  # noqa: ANN001
    return {(e.source_id, e.target_id): e.count for e in snapshot.edges}


@pytest.fixture()
async def history(neo4j_driver: AsyncDriver, clean_db: None) -> GraphService:
    await _engineers(neo4j_driver)
    for i, d in enumerate([1, 5, 12, 25]):
        await _review(neo4j_driver, f"ab-{i}", "ana", "bo", d)
    await _review(neo4j_driver, "dee-1", "dee", "ana", 10)  # before dee left
    await _review(neo4j_driver, "cy-1", "cy", "ana", 22)  # after cy joined
    return GraphService(neo4j_driver, ORG)


class TestAsOf:
    async def test_only_events_up_to_as_of(self, history: GraphService) -> None:
        snap = await history.get_snapshot(TEAM, as_of=day(6))
        assert _edges(snap)[("ana", "bo")] == 2  # days 1 and 5
        assert snap.as_of == day(6)

    async def test_membership_follows_hire_and_leave_dates(self, history: GraphService) -> None:
        ids = {n.id for n in (await history.get_snapshot(TEAM, as_of=day(11))).nodes}
        assert ids == {"ana", "bo", "dee"}  # cy not hired yet
        snap = await history.get_snapshot(TEAM, as_of=day(30))
        assert {n.id for n in snap.nodes} == {"ana", "bo", "cy"}  # dee gone
        assert ("dee", "ana") not in _edges(snap)
        assert _edges(snap)[("cy", "ana")] == 1

    async def test_window(self, history: GraphService) -> None:
        snap = await history.get_snapshot(TEAM, as_of=day(26), window_days=15)
        assert _edges(snap)[("ana", "bo")] == 2  # days 12 and 25 are inside (day 11, day 26]

    async def test_edge_carries_first_and_last_timestamps(self, history: GraphService) -> None:
        (edge,) = [
            e for e in (await history.get_snapshot(TEAM, as_of=day(30))).edges
            if e.source_id == "ana"
        ]
        assert (edge.first_ts, edge.last_ts, edge.weight) == (day(1), day(25), 4.0)

    async def test_known_at_hides_later_recordings(
        self, history: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        cutoff = datetime.now(tz=UTC)
        await asyncio.sleep(0.05)
        await _review(neo4j_driver, "late", "ana", "bo", 3)  # backdated, recorded now
        now = await history.get_snapshot(TEAM, as_of=day(6))
        then = await history.get_snapshot(TEAM, as_of=day(6), known_at=cutoff)
        assert _edges(now)[("ana", "bo")] == 3
        assert _edges(then)[("ana", "bo")] == 2

    async def test_current_view_excludes_departed(self, history: GraphService) -> None:
        snap = await history.get_team_graph(TEAM)
        assert "dee" not in {n.id for n in snap.nodes}
        assert {e.count for e in snap.edges if e.source_id == "ana"} == {4}


class TestBaseline:
    async def test_baseline_counts_without_window_only(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _engineers(neo4j_driver)
        async with neo4j_driver.session() as session:
            await session.run(
                "MATCH (s:Engineer {id: 'ana'}), (t:Engineer {id: 'bo'})"
                " CREATE (s)-[:PAIR_PROGRAMS_WITH {baseline_count: 7, count: 7, weight: 7,"
                " baseline_valid_from: $from}]->(t)",
                {"from": day(2)},
            )
        service = GraphService(neo4j_driver, ORG)
        assert _edges(await service.get_snapshot(TEAM, as_of=day(1))) == {}
        assert _edges(await service.get_snapshot(TEAM, as_of=day(3)))[("ana", "bo")] == 7
        windowed = await service.get_snapshot(TEAM, as_of=day(3), window_days=30)
        assert _edges(windowed) == {}


class TestEmployment:
    async def test_leaving_closes_and_rehire_reopens_relationships(
        self, history: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        assert await history.set_employment("bo", {"left_at": day(40)}) is True
        async with neo4j_driver.session() as session:
            r = await session.run(
                "MATCH (:Engineer {id: 'bo'})-[r]-() RETURN collect(r.valid_to) AS v"
            )
            assert [v.to_native() for v in (await r.single())["v"]] == [day(40)]
        assert await history.set_employment("bo", {"left_at": None}) is True
        async with neo4j_driver.session() as session:
            r = await session.run(
                "MATCH (b:Engineer {id: 'bo'})-[r]-() RETURN collect(r.valid_to) AS v,"
                " b.left_at AS left"
            )
            row = await r.single()
            assert row["v"] == [] and row["left"] is None

    async def test_partial_update_keeps_other_fields(self, history: GraphService) -> None:
        await history.set_employment("cy", {"predicted_result_id": "res-1"})
        snap = await history.get_snapshot(TEAM, as_of=day(30))
        (cy,) = [n for n in snap.nodes if n.id == "cy"]
        assert cy.hired_at == day(20)

    async def test_other_tenant_cannot_update(self, history: GraphService, neo4j_driver) -> None:  # noqa: ANN001
        other = GraphService(neo4j_driver, "org_other")
        assert await other.set_employment("ana", {"left_at": day(1)}) is False


@pytest.fixture()
async def http(
    neo4j_driver: AsyncDriver, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    enable_auth(monkeypatch)
    app = FastAPI()
    app.state.neo4j_driver = neo4j_driver
    app.include_router(graph_router.router, dependencies=[Depends(require_auth)])
    app.include_router(admin_router.router, dependencies=[Depends(require_role("admin"))])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


class TestHttp:
    async def test_as_of_query(self, history: GraphService, http: AsyncClient) -> None:
        token = make_token(org_id=ORG, org_role="org:member")
        r = await http.get(
            f"/graph/teams/{TEAM}", params={"as_of": day(6).isoformat()}, headers=bearer(token)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["as_of"].startswith("2026-01-07")
        assert {(e["source_id"], e["count"]) for e in body["edges"]} == {("ana", 2)}

    async def test_employment_endpoint(self, history: GraphService, http: AsyncClient) -> None:
        admin = bearer(make_token(org_id=ORG))
        url = "/admin/engineers/cy/employment"
        bad = {"hired_at": day(5).isoformat(), "left_at": day(1).isoformat()}
        assert (await http.put(url, json=bad, headers=admin)).status_code == 422
        r = await http.put(url, json={"left_at": day(50).isoformat()}, headers=admin)
        assert r.status_code == 200 and r.json()["updated"] == ["left_at"]
        other = bearer(make_token(org_id="org_other"))
        assert (await http.put(url, json={}, headers=other)).status_code == 404
        viewer = bearer(make_token(org_id=ORG, org_role="org:member"))
        assert (await http.put(url, json={}, headers=viewer)).status_code == 403
