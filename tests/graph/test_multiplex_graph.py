"""ADR-009 against real Neo4j: decayed strengths, affinity centrality, diagnostics."""

from __future__ import annotations

import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from neo4j import AsyncDriver

from apps.api.core.auth import require_auth
from apps.api.core.config import settings
from apps.api.routers import analysis as analysis_router
from apps.api.services.attrition_service import _to_nx
from apps.api.services.graph_service import GraphService, _compute_centrality_networkx
from apps.api.services.multiplex_service import run_reachability
from simulation.multiplex import affinity_graph
from tests.auth_helpers import bearer, enable_auth, make_token

pytestmark = pytest.mark.asyncio

ORG, TEAM = "org_mx", "core"
TAU = 90.0
NOW = datetime.now(tz=UTC)


def ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


async def _engineers(driver: AsyncDriver, ids: str = "abcd") -> None:
    async with driver.session() as s:
        await s.run(
            "UNWIND $ids AS id CREATE (:Engineer {id: id, name: toUpper(id), skills: ['python'],"
            " seniority: 'mid', team: $team, org_id: $org})",
            {"ids": list(ids), "team": TEAM, "org": ORG},
        )


async def _interactions(driver: AsyncDriver, rows: list[tuple[str, str, str, datetime]]) -> None:
    """Write log events and their aggregate the way the consumers do (ADR-008)."""
    from pipelines.kafka.interactions import Interaction, epoch_ms, record_interaction

    for k, (rel, s, t, ts) in enumerate(rows):
        await record_interaction(
            driver,
            Interaction(
                event_id=f"mx-{uuid.uuid4().hex}-{k}",
                rel_type=rel,
                source_id=s,
                target_id=t,
                ts_ms=epoch_ms(ts),
                topic="test",
                system="test",
            ),
        )


@pytest.fixture()
async def team(neo4j_driver: AsyncDriver, clean_db: None) -> GraphService:
    await _engineers(neo4j_driver)
    await _interactions(
        neo4j_driver,
        [
            ("REVIEWS_PR_OF", "a", "b", ago(1)),
            ("REVIEWS_PR_OF", "a", "b", ago(2 * TAU)),
            ("RESOLVES_DOUBT_FOR", "b", "c", ago(10)),
            ("REVIEWS_PR_OF", "c", "d", ago(30)),  # pairing has no event source yet
            ("BLOCKS_TICKET_OF", "a", "d", ago(5)),
            ("BLOCKS_TICKET_OF", "a", "c", ago(5)),
        ],
    )
    return GraphService(neo4j_driver, ORG)


def _edge(snapshot, s: str, t: str, rel: str):  # noqa: ANN001, ANN202
    (edge,) = [
        e
        for e in snapshot.edges
        if (e.source_id, e.target_id, e.relationship) == (s, t, rel)
    ]
    return edge


class TestDecayedStrength:
    async def test_current_view_decays_from_now(self, team: GraphService) -> None:
        snap = await team.get_team_graph(TEAM)
        ab = _edge(snap, "a", "b", "REVIEWS_PR_OF")
        assert ab.weight == 2  # raw count is unchanged
        expected = math.exp(-1 / TAU) + math.exp(-2)
        assert ab.decayed_weight == pytest.approx(expected, rel=1e-3)
        assert snap.decay_tau_days == dict.fromkeys(
            ["REVIEWS_PR_OF", "RESOLVES_DOUBT_FOR", "PAIR_PROGRAMS_WITH", "BLOCKS_TICKET_OF"],
            TAU,
        )
        assert snap.decay_reference_at is not None

    async def test_two_tau_old_edge_weighs_at_most_e_minus_2(
        self, team: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        await _interactions(
            neo4j_driver,
            [("REVIEWS_PR_OF", "c", "a", ago(0)), ("REVIEWS_PR_OF", "d", "b", ago(2 * TAU))],
        )
        snap = await team.get_team_graph(TEAM)
        fresh = _edge(snap, "c", "a", "REVIEWS_PR_OF").decayed_weight
        old = _edge(snap, "d", "b", "REVIEWS_PR_OF").decayed_weight
        assert old <= math.exp(-2) * fresh * (1 + 1e-6)

    async def test_as_of_decays_from_as_of(self, team: GraphService) -> None:
        as_of = ago(2 * TAU - 1)  # one day after the old a→b review
        snap = await team.get_snapshot(TEAM, as_of=as_of)
        ab = _edge(snap, "a", "b", "REVIEWS_PR_OF")
        assert ab.count == 1
        assert ab.decayed_weight == pytest.approx(math.exp(-1 / TAU), rel=1e-3)
        assert snap.decay_reference_at == as_of

    async def test_decay_can_be_disabled(
        self, team: GraphService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "graph_decay_tau_days", 0.0)
        snap = await team.get_team_graph(TEAM)
        assert all(e.decayed_weight is None for e in snap.edges)
        assert snap.decay_tau_days is None
        hist = await team.get_snapshot(TEAM, as_of=NOW)
        assert all(e.decayed_weight is None for e in hist.edges)

    async def test_seed_baseline_does_not_decay_but_legacy_does(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _engineers(neo4j_driver, "xyz")
        async with neo4j_driver.session() as s:
            await s.run(
                """
                MATCH (x:Engineer {id: 'x'}), (y:Engineer {id: 'y'}), (z:Engineer {id: 'z'})
                CREATE (x)-[:REVIEWS_PR_OF {weight: 4, count: 4, baseline_count: 4,
                        origin: 'seed', baseline_valid_from: $old}]->(y)
                CREATE (y)-[:REVIEWS_PR_OF {weight: 4, count: 4, baseline_count: 4,
                        origin: 'legacy', baseline_valid_from: $old,
                        baseline_last_event_at: $last}]->(z)
                """,
                {"old": ago(400), "last": ago(TAU)},
            )
        snap = await GraphService(neo4j_driver, ORG).get_team_graph(TEAM)
        assert _edge(snap, "x", "y", "REVIEWS_PR_OF").decayed_weight == pytest.approx(4.0)
        assert _edge(snap, "y", "z", "REVIEWS_PR_OF").decayed_weight == pytest.approx(
            4 * math.exp(-1), rel=1e-3
        )


    async def test_unmigrated_edge_keeps_raw_weight(
        self, neo4j_driver: AsyncDriver, clean_db: None
    ) -> None:
        await _engineers(neo4j_driver, "xy")
        async with neo4j_driver.session() as s:
            await s.run(
                "MATCH (x:Engineer {id: 'x'}), (y:Engineer {id: 'y'})"
                " CREATE (x)-[:REVIEWS_PR_OF {weight: 5}]->(y)"
            )
        snap = await GraphService(neo4j_driver, ORG).get_team_graph(TEAM)
        edge = _edge(snap, "x", "y", "REVIEWS_PR_OF")
        assert edge.decayed_weight is None
        assert affinity_graph(snap)["x"]["y"]["weight"] == 5


class TestAffinityConsumers:
    async def test_attrition_and_centrality_share_the_affinity_builder(
        self, team: GraphService
    ) -> None:
        snap = await team.get_team_graph(TEAM)
        G = affinity_graph(snap)
        H = _to_nx(snap)
        assert sorted(G.edges(data="weight")) == sorted(H.edges(data="weight"))
        assert not H.has_edge("a", "d")  # BLOCKS only
        scores = {c.engineer_id: c for c in _compute_centrality_networkx(snap)}
        assert scores["a"].degree == 1  # a–b review; the two blocks are not ties

    async def test_blocks_do_not_change_centrality(
        self, team: GraphService, neo4j_driver: AsyncDriver
    ) -> None:
        before = _compute_centrality_networkx(await team.get_team_graph(TEAM))
        await _interactions(
            neo4j_driver,
            [("BLOCKS_TICKET_OF", "b", "d", ago(2)), ("BLOCKS_TICKET_OF", "d", "a", ago(3))],
        )
        after = _compute_centrality_networkx(await team.get_team_graph(TEAM))
        assert before == after


class TestReachability:
    async def test_time_respecting_latency(self, team: GraphService, neo4j_driver) -> None:  # noqa: ANN001
        report = await run_reachability(neo4j_driver, TEAM, "c", ORG, since=ago(60))
        days = {r.engineer_id: r.days for r in report.reached}
        # c→d review at −30 d; c→b help at −10 d; b→a review at −1 d; blocks are ignored
        assert days["d"] == pytest.approx(30, abs=0.01)
        assert days["b"] == pytest.approx(50, abs=0.01)
        assert days["a"] == pytest.approx(59, abs=0.01)
        assert report.unreachable == []
        assert report.reached_fraction == 1.0

    async def test_order_matters(self, team: GraphService, neo4j_driver) -> None:  # noqa: ANN001
        report = await run_reachability(neo4j_driver, TEAM, "a", ORG, since=ago(60))
        # a–b at −1 d is the last contact, so nothing travels from a past b
        assert [r.engineer_id for r in report.reached] == ["b"]
        assert report.unreachable == ["c", "d"]

    async def test_unknown_source_and_bad_window(self, team: GraphService, neo4j_driver) -> None:  # noqa: ANN001
        with pytest.raises(LookupError):
            await run_reachability(neo4j_driver, TEAM, "nobody", ORG)
        with pytest.raises(ValueError):
            await run_reachability(neo4j_driver, TEAM, "a", ORG, since=NOW, until=ago(1))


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
    async def test_multiplex_report(self, team: GraphService, http: AsyncClient) -> None:
        r = await http.get(
            f"/analysis/teams/{TEAM}/multiplex",
            headers=bearer(make_token(org_id=ORG, org_role="org:member")),
        )
        assert r.status_code == 200
        body = r.json()
        assert set(body["layers"]) == {"review", "help", "dependency"}  # no pairing logged
        a = next(e for e in body["engineers"] if e["engineer_id"] == "a")
        assert a["layer_degree"] == {"review": 1, "help": 0, "pair": 0, "dependency": 2}
        assert sum(e["versatility"] for e in body["engineers"]) == pytest.approx(1, abs=1e-5)
        assert body["decay_tau_days"]["review"] == TAU

    async def test_reachability_endpoint(self, team: GraphService, http: AsyncClient) -> None:
        headers = bearer(make_token(org_id=ORG, org_role="org:member"))
        url = f"/analysis/teams/{TEAM}/reachability"
        r = await http.get(url, params={"source_id": "c"}, headers=headers)
        assert r.status_code == 200
        assert r.json()["reached_fraction"] == 1.0
        r = await http.get(url, params={"source_id": "zz"}, headers=headers)
        assert r.status_code == 404

    async def test_other_tenant_gets_404(self, team: GraphService, http: AsyncClient) -> None:
        headers = bearer(make_token(org_id="org_other", org_role="org:admin"))
        r = await http.get(f"/analysis/teams/{TEAM}/multiplex", headers=headers)
        assert r.status_code == 404
        r = await http.get(
            f"/analysis/teams/{TEAM}/reachability", params={"source_id": "a"}, headers=headers
        )
        assert r.status_code == 404
