"""ADR-005 — tenant isolation against a real Neo4j instance.

Two tenants use the *same* team id.  Each must see only its own engineers, a
team of another tenant must be indistinguishable from a missing one (404), and
admin deletes must never cross the tenant boundary.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from neo4j import AsyncDriver

from apps.api.core.auth import require_auth
from apps.api.models.graph_models import CandidateInsert
from apps.api.routers import graph as graph_router
from apps.api.services.graph_service import GraphService
from apps.api.services.seeder import clear_graph
from tests.auth_helpers import bearer, enable_auth, make_token

pytestmark = pytest.mark.asyncio

TEAM = "payments"


async def _seed_two_tenants(driver: AsyncDriver) -> None:
    """org_a and org_b both have a 'payments' team; one legacy node has no org_id."""
    rows = [
        ("a1", "org_a", ["Python"]),
        ("a2", "org_a", ["Python", "Go"]),
        ("b1", "org_b", ["Python"]),
        ("b2", "org_b", ["Rust"]),
        ("b3", "org_b", ["Python"]),
    ]
    async with driver.session() as session:
        for eid, org, skills in rows:
            await session.run(
                "CREATE (:Engineer {id: $id, name: $id, skills: $skills, seniority: 'mid',"
                " team: $team, org_id: $org})",
                {"id": eid, "org": org, "skills": skills, "team": TEAM},
            )
        await session.run(
            "CREATE (:Engineer {id: 'legacy', name: 'legacy', skills: ['Python'],"
            " seniority: 'mid', team: $team})",
            {"team": TEAM},
        )
        for s, t in [("a1", "a2"), ("b1", "b2"), ("b2", "b3")]:
            await session.run(
                "MATCH (s:Engineer {id: $s}), (t:Engineer {id: $t})"
                " CREATE (s)-[:REVIEWS_PR_OF {weight: 3}]->(t)",
                {"s": s, "t": t},
            )
        # A cross-tenant edge (bad ingestion) must not leak into either snapshot or path
        await session.run(
            "MATCH (s:Engineer {id: 'a2'}), (t:Engineer {id: 'b1'})"
            " CREATE (s)-[:REVIEWS_PR_OF {weight: 3}]->(t)"
        )


class TestGraphServiceIsolation:
    async def test_same_team_id_resolves_per_tenant(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        snap_a = await GraphService(neo4j_driver, "org_a").get_team_graph(TEAM)
        snap_b = await GraphService(neo4j_driver, "org_b").get_team_graph(TEAM)
        assert {n.id for n in snap_a.nodes} == {"a1", "a2"}
        assert {n.id for n in snap_b.nodes} == {"b1", "b2", "b3"}
        assert snap_a.edge_count == 1  # the a2→b1 edge is excluded
        assert snap_b.edge_count == 2

    async def test_unknown_tenant_sees_nothing(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        service = GraphService(neo4j_driver, "org_c")
        assert await service.list_teams() == []
        assert (await service.get_team_graph(TEAM)).nodes == []

    async def test_nodes_without_tenant_are_invisible(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        for org in ("org_a", "org_b"):
            snap = await GraphService(neo4j_driver, org).get_team_graph(TEAM)
            assert "legacy" not in {n.id for n in snap.nodes}

    async def test_paths_do_not_cross_tenants(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        service = GraphService(neo4j_driver, "org_a")
        assert await service.get_shortest_paths("a1", "b1") == []
        assert await service.get_shortest_paths("a1", "a2") != []

    async def test_candidate_edges_stay_in_tenant(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        await GraphService(neo4j_driver, "org_a").insert_candidate_node(
            CandidateInsert(id="cand-x", name="X", skills=["Python"], team_id=TEAM)
        )
        async with neo4j_driver.session() as session:
            r = await session.run(
                "MATCH (e:Engineer)-[:SHARES_DOMAIN_WITH]->(:Candidate {id: 'cand-x'})"
                " RETURN collect(e.id) AS ids"
            )
            ids = set((await r.single())["ids"])
        assert ids == {"a1", "a2"}

    async def test_other_tenant_cannot_delete_candidate(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        await GraphService(neo4j_driver, "org_a").insert_candidate_node(
            CandidateInsert(id="cand-y", name="Y", skills=["Go"], team_id=TEAM)
        )
        await GraphService(neo4j_driver, "org_b").delete_candidate_node("cand-y")
        async with neo4j_driver.session() as session:
            r = await session.run("MATCH (c:Candidate {id: 'cand-y'}) RETURN count(c) AS n")
            assert (await r.single())["n"] == 1


class TestAdminDeleteIsolation:
    async def test_clear_graph_only_touches_own_tenant(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        result = await clear_graph(neo4j_driver, "org_a")
        assert result["nodes_deleted"] == 2
        async with neo4j_driver.session() as session:
            r = await session.run("MATCH (e:Engineer) RETURN collect(e.id) AS ids")
            remaining = set((await r.single())["ids"])
        assert remaining == {"b1", "b2", "b3", "legacy"}

    async def test_clear_one_team(self, neo4j_driver: AsyncDriver, clean_db: None) -> None:
        await _seed_two_tenants(neo4j_driver)
        result = await clear_graph(neo4j_driver, "org_b", TEAM)
        assert result["nodes_deleted"] == 3
        snap_a = await GraphService(neo4j_driver, "org_a").get_team_graph(TEAM)
        assert len(snap_a.nodes) == 2


# ── Through the HTTP layer: cross-tenant reads are 404, not 403 ──────────────


@pytest.fixture()
async def http(
    neo4j_driver: AsyncDriver, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    # Same event loop as the async Neo4j driver (TestClient would run its own loop)
    enable_auth(monkeypatch)
    app = FastAPI()
    app.state.neo4j_driver = neo4j_driver
    app.include_router(graph_router.router, dependencies=[Depends(require_auth)])
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


class TestCrossTenantHttp:
    async def test_cross_org_team_is_404(
        self, neo4j_driver: AsyncDriver, clean_db: None, http: AsyncClient
    ) -> None:
        await _seed_two_tenants(neo4j_driver)
        token_c = make_token(org_id="org_c", org_role="org:admin")
        r = await http.get(f"/graph/teams/{TEAM}", headers=bearer(token_c))
        assert r.status_code == 404

        token_a = make_token(org_id="org_a", org_role="org:member")
        r = await http.get(f"/graph/teams/{TEAM}", headers=bearer(token_a))
        assert r.status_code == 200
        assert {n["id"] for n in r.json()["nodes"]} == {"a1", "a2"}
