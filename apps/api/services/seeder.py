"""Synthetic data seeder for demo and testing.

Generates 4 teams (24 engineers total) with realistic collaboration edges.
Uses a fixed random seed so results are identical across runs.
"""

from __future__ import annotations

import logging
import random
from typing import Literal

from neo4j import AsyncDriver

logger = logging.getLogger(__name__)

_SENIORITY_RANK: dict[str, int] = {"junior": 0, "mid": 1, "senior": 2, "staff": 3}

_RelType = Literal["REVIEWS_PR_OF", "RESOLVES_DOUBT_FOR", "PAIR_PROGRAMS_WITH", "BLOCKS_TICKET_OF"]

_ALLOWED_REL_TYPES: frozenset[str] = frozenset(
    {"REVIEWS_PR_OF", "RESOLVES_DOUBT_FOR", "PAIR_PROGRAMS_WITH", "BLOCKS_TICKET_OF"}
)

# ── Synthetic team definitions ─────────────────────────────────────────────────

_TEAMS: list[dict] = [
    {
        "id": "platform-eng",
        "engineers": [
            {"id": "eng_plt_01", "name": "Priya Mehta",    "seniority": "staff",  "skills": ["python", "kubernetes", "terraform", "go", "prometheus", "kafka"]},
            {"id": "eng_plt_02", "name": "Dmitri Volkov",  "seniority": "senior", "skills": ["go", "kubernetes", "docker", "grpc-go", "postgresql"]},
            {"id": "eng_plt_03", "name": "Aisha Okonkwo",  "seniority": "senior", "skills": ["terraform", "python", "kafka", "postgresql", "redis"]},
            {"id": "eng_plt_04", "name": "Luca Ferrara",   "seniority": "mid",    "skills": ["python", "docker", "kafka", "prometheus", "fastapi"]},
            {"id": "eng_plt_05", "name": "Soo-Jin Park",   "seniority": "mid",    "skills": ["go", "kubernetes", "grpc-go", "postgresql"]},
            {"id": "eng_plt_06", "name": "Marcus Webb",    "seniority": "junior", "skills": ["python", "docker", "terraform"]},
        ],
    },
    {
        "id": "data-engineering",
        "engineers": [
            {"id": "eng_dat_01", "name": "Chen Wei",           "seniority": "staff",  "skills": ["python", "spark", "kafka", "airflow", "dbt", "neo4j"]},
            {"id": "eng_dat_02", "name": "Fatima Al-Rashid",   "seniority": "senior", "skills": ["python", "airflow", "spark", "pandas", "dbt", "postgresql"]},
            {"id": "eng_dat_03", "name": "James Okafor",       "seniority": "senior", "skills": ["kafka", "spark", "python", "flink", "postgresql"]},
            {"id": "eng_dat_04", "name": "Elena Vasquez",      "seniority": "mid",    "skills": ["python", "pandas", "airflow", "dbt", "postgresql"]},
            {"id": "eng_dat_05", "name": "Yuki Tanaka",        "seniority": "mid",    "skills": ["python", "spark", "pandas", "numpy", "jupyter"]},
            {"id": "eng_dat_06", "name": "Tobias Grün",        "seniority": "junior", "skills": ["python", "pandas", "jupyter"]},
        ],
    },
    {
        "id": "frontend",
        "engineers": [
            {"id": "eng_fe_01", "name": "Nadia Kowalski",  "seniority": "staff",  "skills": ["typescript", "react", "nextjs", "css", "playwright", "testing-library"]},
            {"id": "eng_fe_02", "name": "Omar Hassan",     "seniority": "senior", "skills": ["typescript", "react", "nextjs", "css", "vitest", "webpack"]},
            {"id": "eng_fe_03", "name": "Beatriz Santos",  "seniority": "senior", "skills": ["typescript", "react", "css", "testing-library"]},
            {"id": "eng_fe_04", "name": "Arjun Patel",     "seniority": "mid",    "skills": ["typescript", "react", "css", "javascript", "vitest"]},
            {"id": "eng_fe_05", "name": "Remi Dubois",     "seniority": "junior", "skills": ["javascript", "react", "css", "html"]},
        ],
    },
    {
        "id": "backend-api",
        "engineers": [
            {"id": "eng_bk_01", "name": "Samir Ghosh",       "seniority": "staff",  "skills": ["python", "fastapi", "postgresql", "redis", "kafka", "docker", "sqlalchemy"]},
            {"id": "eng_bk_02", "name": "Ingrid Lindqvist",  "seniority": "senior", "skills": ["python", "fastapi", "sqlalchemy", "postgresql", "pytest", "redis"]},
            {"id": "eng_bk_03", "name": "Kwame Asante",      "seniority": "senior", "skills": ["python", "fastapi", "kafka", "postgresql", "docker", "starlette"]},
            {"id": "eng_bk_04", "name": "Mei Lin Chen",      "seniority": "mid",    "skills": ["python", "fastapi", "sqlalchemy", "pytest", "redis"]},
            {"id": "eng_bk_05", "name": "Pavel Horák",       "seniority": "mid",    "skills": ["python", "fastapi", "postgresql", "docker", "uvicorn"]},
            {"id": "eng_bk_06", "name": "Amara Diallo",      "seniority": "mid",    "skills": ["python", "fastapi", "pytest", "redis", "kafka"]},
            {"id": "eng_bk_07", "name": "Finn McAllister",   "seniority": "junior", "skills": ["python", "fastapi", "postgresql", "pytest"]},
        ],
    },
]


# ── Edge generation ────────────────────────────────────────────────────────────


def _generate_edges(
    engineers: list[dict], rng: random.Random
) -> list[tuple[str, str, str, float]]:
    """Return a list of (src_id, rel_type, tgt_id, weight) for a team."""
    edges: list[tuple[str, str, str, float]] = []

    for i in range(len(engineers)):
        for j in range(len(engineers)):
            if i >= j:
                continue

            e1 = engineers[i]
            e2 = engineers[j]
            r1 = _SENIORITY_RANK[e1["seniority"]]
            r2 = _SENIORITY_RANK[e2["seniority"]]
            skill_overlap = len(set(e1["skills"]) & set(e2["skills"]))

            # REVIEWS_PR_OF — senior → junior preferred; peers review each other
            if r1 > r2:
                edges.append((e1["id"], "REVIEWS_PR_OF", e2["id"], float(rng.randint(2, 6) + (r1 - r2))))
            elif r2 > r1:
                edges.append((e2["id"], "REVIEWS_PR_OF", e1["id"], float(rng.randint(2, 6) + (r2 - r1))))
            else:
                edges.append((e1["id"], "REVIEWS_PR_OF", e2["id"], float(rng.randint(1, 4))))
                edges.append((e2["id"], "REVIEWS_PR_OF", e1["id"], float(rng.randint(1, 4))))

            # RESOLVES_DOUBT_FOR — higher seniority mentors lower (70 % chance)
            if r1 > r2 and rng.random() > 0.3:
                edges.append((e1["id"], "RESOLVES_DOUBT_FOR", e2["id"], float(rng.randint(1, 5))))
            elif r2 > r1 and rng.random() > 0.3:
                edges.append((e2["id"], "RESOLVES_DOUBT_FOR", e1["id"], float(rng.randint(1, 5))))

            # PAIR_PROGRAMS_WITH — skill overlap ≥ 2 and 60 % chance
            if skill_overlap >= 2 and rng.random() > 0.4:
                edges.append((
                    e1["id"], "PAIR_PROGRAMS_WITH", e2["id"],
                    float(skill_overlap + rng.randint(0, 2)),
                ))

            # BLOCKS_TICKET_OF — sparse (~18 %)
            if rng.random() > 0.82:
                edges.append((e1["id"], "BLOCKS_TICKET_OF", e2["id"], float(rng.randint(1, 3))))

    return edges


# ── Public API ────────────────────────────────────────────────────────────────
#
# Every function is scoped to one tenant (ADR-005): it writes, counts or deletes
# only nodes whose ``org_id`` is the caller's, and only that tenant's Redis keys.


def _escape_glob(value: str) -> str:
    """Escape Redis glob metacharacters so a tenant id is matched literally."""
    return "".join(f"\\{ch}" if ch in "*?[]\\" else ch for ch in value)


def tenant_key_patterns(org_id: str) -> list[str]:
    """Redis key patterns holding data of ``org_id`` (see simulation_engine, candidates)."""
    t = _escape_glob(org_id)
    return [f"stas:sim:{t}:*", f"stas:candidate:{t}:*", f"stas:candidate_ids:{t}"]


async def seed_graph(driver: AsyncDriver, org_id: str) -> dict:
    """Seed synthetic team data into the caller's tenant. Idempotent via MERGE.

    Engineer ids are global (unique constraint), so demo engineers that belong to
    another tenant make the seed fail instead of being taken over.  Demo nodes left
    without any ``org_id`` by engine versions before ADR-005 are adopted.

    Returns a summary dict with counts of what was written.
    """
    rng = random.Random(42)  # deterministic — same result every run

    all_engineers: list[dict] = []
    all_edges: list[tuple[str, str, str, float]] = []

    for team in _TEAMS:
        team_id = team["id"]
        team_engineers = [{"team": team_id, **eng} for eng in team["engineers"]]
        all_engineers.extend(team_engineers)
        all_edges.extend(_generate_edges(team["engineers"], rng))

    async with driver.session() as session:
        await session.run(
            "MATCH (e:Engineer) WHERE e.id IN $ids AND e.org_id IS NULL SET e.org_id = $org_id",
            {"ids": [e["id"] for e in all_engineers], "org_id": org_id},
        )
        for eng in all_engineers:
            await session.run(
                """
                MERGE (e:Engineer {id: $id, org_id: $org_id})
                SET e.name = $name,
                    e.skills = $skills,
                    e.seniority = $seniority,
                    e.team = $team
                """,
                {**eng, "org_id": org_id},
            )
            logger.debug("Seeded engineer %s (%s)", eng["id"], eng["name"])

        for src_id, rel_type, tgt_id, weight in all_edges:
            if rel_type not in _ALLOWED_REL_TYPES:
                logger.warning("Skipping unknown rel type %s", rel_type)
                continue
            await session.run(
                f"""
                MATCH (s:Engineer {{id: $src_id, org_id: $org_id}}),
                      (t:Engineer {{id: $tgt_id, org_id: $org_id}})
                MERGE (s)-[r:{rel_type}]->(t)
                SET r.count = $weight + coalesce(r.count, 0) - coalesce(r.baseline_count, 0)
                SET r.baseline_count = $weight,
                    r.baseline_valid_from = coalesce(r.baseline_valid_from, datetime()),
                    r.valid_from = coalesce(r.valid_from, datetime()),
                    r.recorded_at = datetime(),
                    r.origin = coalesce(r.origin, 'seed')
                SET r.weight = r.count
                """,
                {"src_id": src_id, "tgt_id": tgt_id, "weight": weight, "org_id": org_id},
            )

    logger.info(
        "Seed complete: %d engineers, %d edges across %d teams",
        len(all_engineers),
        len(all_edges),
        len(_TEAMS),
    )
    return {
        "teams": [t["id"] for t in _TEAMS],
        "engineers_seeded": len(all_engineers),
        "edges_seeded": len(all_edges),
    }


async def clear_graph(driver: AsyncDriver, org_id: str, team_id: str | None = None) -> dict:
    """Delete the tenant's nodes (all, or one team's engineers) and their relationships.

    Returns counts of what was removed.  Nodes of other tenants are never touched.
    """
    if team_id is None:
        match, params = "MATCH (n) WHERE n.org_id = $org_id", {"org_id": org_id}
    else:
        match = "MATCH (n:Engineer {org_id: $org_id, team: $team_id})"
        params = {"org_id": org_id, "team_id": team_id}

    async with driver.session() as session:
        r = await session.run(
            f"""
            {match}
            OPTIONAL MATCH (n)-[rel]-()
            RETURN count(DISTINCT n) AS nodes, count(DISTINCT rel) AS edges
            """,
            params,
        )
        record = await r.single()
        node_count = record["nodes"] if record else 0
        edge_count = record["edges"] if record else 0

        await session.run(f"{match} DETACH DELETE n", params)

    logger.info("Graph cleared — deleted %d nodes, %d edges", node_count, edge_count)
    return {"nodes_deleted": node_count, "edges_deleted": edge_count}


async def _scan_tenant_keys(client, org_id: str) -> list[str]:  # type: ignore[no-untyped-def]
    keys: list[str] = []
    for pattern in tenant_key_patterns(org_id):
        async for key in client.scan_iter(match=pattern, count=500):
            keys.append(key)
    return keys


async def clear_redis(redis_url: str, org_id: str) -> dict:
    """Delete the tenant's cached results and candidate profiles from Redis.

    Shared report tokens (``stas:report:*``) are not tenant-indexed and expire on
    their own after 7 days.
    """
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(redis_url, decode_responses=True)
        await client.ping()
        keys = await _scan_tenant_keys(client, org_id)
        deleted = 0
        if keys:
            deleted = await client.delete(*keys)
        await client.aclose()
        logger.info("Redis cleared — deleted %d tenant keys", deleted)
        return {"keys_deleted": deleted}
    except Exception as exc:
        logger.warning("Redis clear failed: %s", exc)
        raise RuntimeError(f"Redis unavailable: {exc}") from exc


async def get_graph_stats(driver: AsyncDriver, redis_url: str, org_id: str) -> dict:
    """Return the tenant's graph + cache statistics."""
    async with driver.session() as session:
        r = await session.run(
            """
            MATCH (e:Engineer {org_id: $org_id})
            RETURN count(e) AS engineers, count(DISTINCT e.team) AS teams
            """,
            {"org_id": org_id},
        )
        rec = await r.single()
        engineers = rec["engineers"] if rec else 0
        teams = rec["teams"] if rec else 0

        r = await session.run(
            "MATCH (c:Candidate {org_id: $org_id}) RETURN count(c) AS n", {"org_id": org_id}
        )
        candidates = (await r.single() or {"n": 0})["n"]

        r = await session.run(
            """
            MATCH (s {org_id: $org_id})-[rel]->(t {org_id: $org_id})
            RETURN count(rel) AS n
            """,
            {"org_id": org_id},
        )
        edges = (await r.single() or {"n": 0})["n"]

    redis_keys = -1
    try:
        import redis.asyncio as aioredis  # type: ignore[import]

        client = aioredis.from_url(redis_url, decode_responses=True)
        await client.ping()
        redis_keys = len(await _scan_tenant_keys(client, org_id))
        await client.aclose()
    except Exception:
        pass

    return {
        "teams": teams,
        "engineers": engineers,
        "candidates": candidates,
        "edges": edges,
        "redis_keys": redis_keys,
    }
