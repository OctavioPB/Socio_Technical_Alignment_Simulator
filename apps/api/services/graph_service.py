"""Graph service — all Cypher queries for the knowledge graph.

Rules enforced here:
- Every query is parameterized. Relationship types are never interpolated from
  user input; they are Cypher literals or come from an allowlist.
- All public methods are async.
- No business logic lives in routers — only here and in simulation/.
- Tenant isolation (ADR-005): a GraphService is bound to one tenant (``org_id``)
  and every query matches only nodes with that ``org_id``.  Nodes without an
  ``org_id`` are invisible.  A team of another tenant therefore looks exactly
  like a team that does not exist (404, never 403).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import networkx as nx
from neo4j import AsyncDriver

from apps.api.core.config import settings
from apps.api.models.graph_models import (
    CandidateInsert,
    CentralityScore,
    EngineerNode,
    GraphEdge,
    GraphSnapshot,
    PathResult,
)
from simulation.edge_model import EdgeModelConfig
from simulation.metrics import DISTANCE_ATTR, with_distances
from simulation.multiplex import AFFINITY_LAYERS, RELATIONSHIP_OF, MultiplexConfig, affinity_graph
from simulation.truck_factor import Commit


class TeamNotFoundError(LookupError):
    """The team has no engineers in the caller's tenant (or does not exist).

    Routers map this to 404 for both cases, so team ids of other tenants do not leak.
    """

    def __init__(self, team_id: str) -> None:
        super().__init__(f"Team '{team_id}' not found or has no engineers.")
        self.team_id = team_id


# Relationship types used in the knowledge graph — treated as an allowlist.
# Cypher cannot parameterize relationship types, so we validate against this set
# before composing any query that includes a dynamic type.
_ALLOWED_REL_TYPES: frozenset[str] = frozenset(
    {"REVIEWS_PR_OF", "RESOLVES_DOUBT_FOR", "BLOCKS_TICKET_OF", "PAIR_PROGRAMS_WITH"}
)


def edge_model_config() -> EdgeModelConfig:
    """The ADR-012 candidate edge model configured for this deployment."""
    return EdgeModelConfig(
        kind=settings.simulation_edge_model,
        min_train_edges=settings.simulation_edge_min_train_edges,
    )


def multiplex_config() -> MultiplexConfig:
    """The ADR-009 collaboration model configured for this deployment."""
    return MultiplexConfig.with_tau(
        settings.graph_decay_tau_days, coefficients=dict(settings.graph_layer_coefficients)
    )


# ADR-009 decay, computed from the ADR-008 interaction log.  ``$tau`` maps a
# relationship type to τ in days (null = no decay).  Ages are measured from $ref;
# events after $ref are excluded.
_LOG_DECAY_QUERY = """
MATCH (i:Interaction {org_id: $org_id})
WHERE i.ts <= $ref
  AND ($window_start IS NULL OR i.ts > $window_start)
  AND ($known_at IS NULL OR i.recorded_at <= $known_at)
  AND i.source_id IN $ids AND i.target_id IN $ids
WITH i, $tau[i.type] AS tau, duration.inSeconds(i.ts, $ref).seconds AS age
RETURN i.source_id AS source_id, i.target_id AS target_id,
       i.type AS relationship, count(i) AS count,
       min(i.ts) AS first_ts, max(i.ts) AS last_ts,
       sum(CASE WHEN tau IS NULL THEN 1.0
                ELSE exp(-toFloat(age) / (tau * 86400.0)) END) AS decayed
"""

# Baseline events (pre-log history, ADR-008) have no individual timestamps: they
# are placed at the last known event (or the baseline's start).  Seed data is
# synthetic "current state" and does not decay.
_BASELINE_DECAY_QUERY = """
MATCH (s:Engineer {org_id: $org_id})
      -[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH]->
      (t:Engineer {org_id: $org_id})
WHERE s.id IN $ids AND t.id IN $ids
  AND coalesce(r.baseline_count, 0) > 0
  AND ($as_of IS NULL OR (r.baseline_valid_from <= $as_of
                          AND (r.valid_to IS NULL OR r.valid_to > $as_of)))
WITH s, t, r, $tau[type(r)] AS tau,
     coalesce(r.baseline_last_event_at, r.baseline_valid_from) AS anchor
WITH s, t, r, tau,
     CASE WHEN anchor IS NULL OR anchor > $ref THEN $ref ELSE anchor END AS anchor
RETURN s.id AS source_id, t.id AS target_id, type(r) AS relationship,
       r.baseline_count AS count, r.baseline_valid_from AS first_ts,
       r.baseline_last_event_at AS last_ts,
       CASE WHEN tau IS NULL OR r.origin = 'seed' THEN toFloat(r.baseline_count)
            ELSE r.baseline_count
                 * exp(-toFloat(duration.inSeconds(anchor, $ref).seconds) / (tau * 86400.0))
       END AS decayed
"""


class GraphService:
    def __init__(self, driver: AsyncDriver, org_id: str) -> None:
        if not org_id:
            raise ValueError("GraphService requires a tenant org_id")
        self._driver = driver
        self._org_id = org_id

    # ─── Team graph ───────────────────────────────────────────────────────────

    async def list_teams(self) -> list[str]:
        """Return a sorted list of all team identifiers present in the graph."""
        async with self._driver.session() as session:
            result = await session.run(
                "MATCH (e:Engineer {org_id: $org_id}) RETURN DISTINCT e.team AS team ORDER BY team",
                {"org_id": self._org_id},
            )
            records = await result.data()
        return [r["team"] for r in records]

    async def get_team_graph(self, team_id: str) -> GraphSnapshot:
        """Return the current adjacency snapshot for a team (current members only).

        Edges carry ADR-009 decayed strengths measured from now, unless decay is
        disabled (``GRAPH_DECAY_TAU_DAYS <= 0``).

        "Now" has minute resolution (ADR-014): the snapshot's capture time and decay
        reference are inputs of a simulation, so reads of an unchanged graph within
        the same minute give the same snapshot, and the same cache key.  The capture
        time rounds down; the decay reference rounds up, so the log query
        (``ts <= $ref``) still includes an event recorded seconds ago.
        """
        config = multiplex_config()
        now, ref = _minute_bounds(datetime.now(tz=UTC))
        async with self._driver.session() as session:
            nodes = await self._fetch_team_nodes(session, team_id)
            edges = await self._fetch_team_edges(session, team_id)
            if config.decays and edges:
                params = self._decay_params(config, [n.id for n in nodes], ref)
                parts = await self._decay_parts(session, params, with_baseline=True)
                decayed = {
                    (p["source_id"], p["target_id"], p["relationship"]): p["decayed"]
                    for p in _merge_parts(parts)
                }
                # No evidence (an unmigrated relationship without log or baseline):
                # keep None, so consumers fall back to the raw weight.
                edges = [
                    e.model_copy(
                        update={
                            "decayed_weight": decayed.get(
                                (e.source_id, e.target_id, e.relationship)
                            )
                        }
                    )
                    for e in edges
                ]

        return GraphSnapshot(
            team_id=team_id,
            snapshot_id=str(uuid.uuid4()),
            captured_at=now,
            nodes=nodes,
            edges=edges,
            **_decay_meta(config, ref if edges else None),
        )

    def _decay_params(
        self,
        config: MultiplexConfig,
        ids: list[str],
        ref: datetime,
        as_of: datetime | None = None,
        window_start: datetime | None = None,
        known_at: datetime | None = None,
    ) -> dict[str, Any]:
        return {
            "org_id": self._org_id,
            "ids": ids,
            "ref": ref,
            "as_of": as_of,
            "window_start": window_start,
            "known_at": known_at,
            "tau": config.tau_by_relationship(),
        }

    @staticmethod
    async def _decay_parts(
        session: Any, params: dict[str, Any], with_baseline: bool
    ) -> list[dict[str, Any]]:
        result = await session.run(_LOG_DECAY_QUERY, params)
        parts = [_native(r) for r in await result.data()]
        if with_baseline:
            result = await session.run(_BASELINE_DECAY_QUERY, params)
            parts += [_native(r) for r in await result.data()]
        return parts

    async def _fetch_team_nodes(self, session, team_id: str) -> list[EngineerNode]:
        result = await session.run(
            """
            MATCH (e:Engineer {org_id: $org_id, team: $team_id})
            WHERE e.left_at IS NULL OR e.left_at > datetime()
            RETURN e.id AS id,
                   e.name AS name,
                   e.skills AS skills,
                   e.seniority AS seniority,
                   e.team AS team,
                   e.hired_at AS hired_at,
                   e.left_at AS left_at
            ORDER BY e.id
            """,
            {"team_id": team_id, "org_id": self._org_id},
        )
        records = await result.data()
        return [EngineerNode(**_native(r)) for r in records]

    async def _fetch_team_edges(self, session, team_id: str) -> list[GraphEdge]:
        # Relationship types are Cypher literals — not user input.
        result = await session.run(
            """
            MATCH (s:Engineer {org_id: $org_id, team: $team_id})
                  -[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH]->
                  (t:Engineer {org_id: $org_id, team: $team_id})
            WHERE (s.left_at IS NULL OR s.left_at > datetime())
              AND (t.left_at IS NULL OR t.left_at > datetime())
            RETURN s.id AS source_id,
                   t.id AS target_id,
                   type(r) AS relationship,
                   r.weight AS weight,
                   r.count AS count,
                   r.valid_from AS first_ts,
                   r.last_event_at AS last_ts
            """,
            {"team_id": team_id, "org_id": self._org_id},
        )
        records = await result.data()
        return [GraphEdge(**_native(r)) for r in records]

    # ─── Temporal snapshots (ADR-008) ─────────────────────────────────────────

    async def get_snapshot(
        self,
        team_id: str,
        as_of: datetime | None = None,
        window_days: int | None = None,
        known_at: datetime | None = None,
    ) -> GraphSnapshot:
        """Reconstruct the team graph as it was at ``as_of`` (business time).

        - Members: engineers of the team hired by ``as_of`` and not yet gone
          (``hired_at``/``left_at``; unknown dates count as always employed).
        - Edges: interactions from the log with ``ts <= as_of``, restricted to
          ``(as_of − window_days, as_of]`` when a window is given, plus the
          relationships' baseline (history from before the log, or seed data) when
          it was valid at ``as_of``.  The baseline cannot be split by date, so it
          is left out when a window is requested.
        - ``known_at`` (system time) keeps only interactions STAS had recorded by
          then, to reproduce exactly what a past simulation could have seen.

        Team membership is the engineer's *current* team: team moves are not
        versioned yet.
        """
        config = multiplex_config()
        as_of = _aware(as_of) or datetime.now(tz=UTC)
        known_at = _aware(known_at)
        window_start = as_of - timedelta(days=window_days) if window_days else None
        params: dict[str, Any] = {
            "org_id": self._org_id,
            "team_id": team_id,
            "as_of": as_of,
            "window_start": window_start,
            "known_at": known_at,
        }
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (e:Engineer {org_id: $org_id, team: $team_id})
                WHERE (e.hired_at IS NULL OR e.hired_at <= $as_of)
                  AND (e.left_at IS NULL OR e.left_at > $as_of)
                RETURN e.id AS id, e.name AS name, e.skills AS skills,
                       e.seniority AS seniority, e.team AS team,
                       e.hired_at AS hired_at, e.left_at AS left_at
                ORDER BY e.id
                """,
                params,
            )
            nodes = [EngineerNode(**_native(r)) for r in await result.data()]
            parts = await self._decay_parts(
                session,
                self._decay_params(
                    config, [n.id for n in nodes], as_of, as_of, window_start, known_at
                ),
                with_baseline=window_start is None,
            )

        return GraphSnapshot(
            team_id=team_id,
            snapshot_id=str(uuid.uuid4()),
            captured_at=datetime.now(tz=UTC),
            nodes=nodes,
            edges=_merge_edge_parts(parts, decays=config.decays),
            as_of=as_of,
            window_days=window_days,
            known_at=known_at,
            **_decay_meta(config, as_of),
        )

    # ─── Dated contacts (ADR-009 temporal reachability) ───────────────────────

    async def get_contacts(
        self,
        team_id: str,
        since: datetime,
        until: datetime,
        layers: tuple[str, ...] = AFFINITY_LAYERS,
    ) -> tuple[list[EngineerNode], list[tuple[str, str, datetime]]]:
        """Current team members and their logged interactions in ``[since, until]``.

        Only the given layers count (affinity by default: being blocked by someone
        is not a channel for knowledge).  Raises TeamNotFoundError for an empty team.
        """
        types = [RELATIONSHIP_OF[layer] for layer in layers]
        async with self._driver.session() as session:
            nodes = await self._fetch_team_nodes(session, team_id)
            if not nodes:
                raise TeamNotFoundError(team_id)
            result = await session.run(
                """
                MATCH (i:Interaction {org_id: $org_id})
                WHERE i.type IN $types AND i.ts >= $since AND i.ts <= $until
                  AND i.source_id IN $ids AND i.target_id IN $ids
                RETURN i.source_id AS source, i.target_id AS target, i.ts AS ts
                ORDER BY ts, source, target
                """,
                {
                    "org_id": self._org_id,
                    "types": types,
                    "since": _aware(since),
                    "until": _aware(until),
                    "ids": [n.id for n in nodes],
                },
            )
            rows = [_native(r) for r in await result.data()]
        return nodes, [(r["source"], r["target"], _aware(r["ts"])) for r in rows]

    # ─── Commit log (ADR-010 truck factor and congruence) ─────────────────────

    async def get_commits(
        self,
        team_id: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[list[EngineerNode], list[Commit]]:
        """Current team members and their logged commits (paths only) in the window.

        ``since`` None = all history STAS has; ``until`` None = now.  Raises
        TeamNotFoundError for an empty team.
        """
        async with self._driver.session() as session:
            nodes = await self._fetch_team_nodes(session, team_id)
            if not nodes:
                raise TeamNotFoundError(team_id)
            result = await session.run(
                """
                MATCH (c:Contribution {org_id: $org_id})
                WHERE c.author_id IN $ids
                  AND ($since IS NULL OR c.ts >= $since)
                  AND ($until IS NULL OR c.ts <= $until)
                RETURN c.author_id AS author, c.ts AS ts, c.commit_sha AS sha,
                       c.repo AS repo, c.files_changed AS files
                ORDER BY ts, sha
                """,
                {
                    "org_id": self._org_id,
                    "ids": [n.id for n in nodes],
                    "since": _aware(since),
                    "until": _aware(until),
                },
            )
            rows = [_native(r) for r in await result.data()]
        commits = [
            Commit(
                author=r["author"],
                ts=_aware(r["ts"]),
                files=tuple(r["files"] or ()),
                sha=r["sha"] or "",
                repo=r["repo"] or "",
            )
            for r in rows
        ]
        return nodes, commits

    # ─── Employment (hire cohort, ADR-008) ────────────────────────────────────

    async def set_employment(self, engineer_id: str, changes: dict[str, Any]) -> bool:
        """Set ``hired_at`` / ``left_at`` / ``predicted_result_id`` on an engineer.

        ``changes`` holds only the fields the caller sent (None clears a value).
        Leaving closes the business-time validity (``valid_to``) of the engineer's
        relationships; clearing ``left_at`` (a rehire) reopens the ones it closed.
        Returns False when the engineer is not in this tenant.
        """
        params = {
            "id": engineer_id,
            "org_id": self._org_id,
            "set_hired": "hired_at" in changes,
            "hired_at": _aware(changes.get("hired_at")),
            "set_left": "left_at" in changes,
            "left_at": _aware(changes.get("left_at")),
            "set_pred": "predicted_result_id" in changes,
            "pred": changes.get("predicted_result_id"),
        }
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (e:Engineer {id: $id, org_id: $org_id})
                WITH e, e.left_at AS previous_left
                SET e.hired_at = CASE WHEN $set_hired THEN $hired_at ELSE e.hired_at END,
                    e.left_at = CASE WHEN $set_left THEN $left_at ELSE e.left_at END,
                    e.predicted_result_id =
                        CASE WHEN $set_pred THEN $pred ELSE e.predicted_result_id END
                WITH e, previous_left
                OPTIONAL MATCH (e)-[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH]-()
                WITH e, previous_left, r
                FOREACH (_ IN CASE WHEN $set_left AND r IS NOT NULL AND $left_at IS NOT NULL
                                    AND (r.valid_to IS NULL OR r.valid_to = previous_left)
                              THEN [1] ELSE [] END |
                    SET r.valid_to = $left_at, r.recorded_at = datetime())
                FOREACH (_ IN CASE WHEN $set_left AND r IS NOT NULL AND $left_at IS NULL
                                    AND previous_left IS NOT NULL AND r.valid_to = previous_left
                              THEN [1] ELSE [] END |
                    SET r.valid_to = null, r.recorded_at = datetime())
                RETURN count(DISTINCT e) AS n
                """,
                params,
            )
            row = await result.single()
        return bool(row and row["n"])

    # ─── Shortest paths ───────────────────────────────────────────────────────

    async def get_shortest_paths(self, from_id: str, to_id: str) -> list[PathResult]:
        """Geodesic shortest path(s) between two engineers (undirected traversal)."""
        if from_id == to_id:
            return []  # Neo4j's shortestPath rejects identical endpoints
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (from:Engineer {id: $from_id, org_id: $org_id}),
                      (to:Engineer {id: $to_id, org_id: $org_id})
                MATCH path = shortestPath(
                    (from)-[:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH*..30]-(to)
                )
                WHERE all(n IN nodes(path) WHERE n.org_id = $org_id)
                RETURN [n IN nodes(path) | n.id] AS path_nodes,
                       length(path) AS distance
                """,
                {"from_id": from_id, "to_id": to_id, "org_id": self._org_id},
            )
            records = await result.data()

        if not records:
            return []

        return [
            PathResult(
                from_id=from_id,
                to_id=to_id,
                distance=r["distance"],
                path=r["path_nodes"],
            )
            for r in records
        ]

    # ─── Centrality ───────────────────────────────────────────────────────────

    async def get_centrality_scores(self, team_id: str) -> list[CentralityScore]:
        """Compute closeness + betweenness centrality for all engineers in a team.

        Routing decision:
          ≤ SIMULATION_GDS_THRESHOLD nodes → NetworkX (in-process, no extra infra)
          >   "       "         "   nodes → Neo4j GDS gds.closeness.stream()
        """
        snapshot = await self.get_team_graph(team_id)
        if snapshot.node_count <= settings.simulation_gds_threshold:
            return _compute_centrality_networkx(snapshot)
        return await self._compute_centrality_gds(team_id, snapshot)

    async def _compute_centrality_gds(
        self, team_id: str, snapshot: GraphSnapshot
    ) -> list[CentralityScore]:
        """GDS path — requires the graph-data-science Neo4j plugin."""
        # Projection names are global in GDS: a random name cannot collide across tenants
        graph_name = f"stas_centrality_{uuid.uuid4().hex}"
        async with self._driver.session() as session:
            # Drop stale projection if it exists
            await session.run(
                "CALL gds.graph.drop($name, false) YIELD graphName",
                {"name": graph_name},
            )
            # Cypher projection filtered to team
            await session.run(
                """
                CALL gds.graph.project.cypher(
                    $name,
                    'MATCH (n:Engineer) WHERE n.team = $team AND n.org_id = $org RETURN id(n) AS id',
                    'MATCH (s:Engineer)-[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH]-(t:Engineer)
                     WHERE s.team = $team AND t.team = $team AND s.org_id = $org AND t.org_id = $org
                     RETURN id(s) AS source, id(t) AS target, coalesce(r.weight, 1.0) AS weight',
                    {parameters: {team: $team_id, org: $org_id}}
                ) YIELD graphName
                """,
                {"name": graph_name, "team_id": team_id, "org_id": self._org_id},
            )

            closeness_result = await session.run(
                """
                CALL gds.closeness.stream($name)
                YIELD nodeId, score
                RETURN gds.util.asNode(nodeId).id AS engineer_id, score AS closeness
                """,
                {"name": graph_name},
            )
            closeness_map = {
                r["engineer_id"]: r["closeness"] for r in await closeness_result.data()
            }

            betweenness_result = await session.run(
                """
                CALL gds.betweenness.stream($name)
                YIELD nodeId, score
                RETURN gds.util.asNode(nodeId).id AS engineer_id, score AS betweenness
                """,
                {"name": graph_name},
            )
            betweenness_map = {
                r["engineer_id"]: r["betweenness"] for r in await betweenness_result.data()
            }

            degree_result = await session.run(
                """
                MATCH (e:Engineer {org_id: $org_id, team: $team_id})-[r]-()
                RETURN e.id AS engineer_id, count(r) AS degree
                """,
                {"team_id": team_id, "org_id": self._org_id},
            )
            degree_map = {r["engineer_id"]: r["degree"] for r in await degree_result.data()}

            await session.run("CALL gds.graph.drop($name)", {"name": graph_name})

        return [
            CentralityScore(
                engineer_id=node.id,
                closeness=closeness_map.get(node.id, 0.0),
                betweenness=betweenness_map.get(node.id, 0.0),
                degree=degree_map.get(node.id, 0),
            )
            for node in snapshot.nodes
        ]

    # ─── Candidate simulation support ─────────────────────────────────────────

    async def insert_candidate_node(self, candidate: CandidateInsert) -> str:
        """Temporarily insert a candidate into the graph.

        Projects SHARES_DOMAIN_WITH edges to engineers with overlapping skills.
        The node is flagged is_temporary=true so it can be bulk-cleaned on
        simulation teardown. Caller must invoke delete_candidate_node() when done.

        Returns the candidate node ID.
        """
        async with self._driver.session() as session:
            await session.run(
                """
                MERGE (c:Candidate {id: $id, org_id: $org_id})
                SET c.name = $name,
                    c.skills = $skills,
                    c.github_url = $github_url,
                    c.collaboration_vector = $collaboration_vector,
                    c.team_id = $team_id,
                    c.is_temporary = true,
                    c.inserted_at = datetime()
                """,
                {
                    "id": candidate.id,
                    "name": candidate.name,
                    "skills": candidate.skills,
                    "github_url": candidate.github_url,
                    "collaboration_vector": candidate.collaboration_vector,
                    "team_id": candidate.team_id,
                    "org_id": self._org_id,
                },
            )

            # Project edges based on skill overlap — weight = shared skill count
            await session.run(
                """
                MATCH (c:Candidate {id: $candidate_id, org_id: $org_id})
                MATCH (e:Engineer {org_id: $org_id, team: $team_id})
                WITH c, e,
                     [skill IN c.skills WHERE skill IN e.skills] AS shared_skills
                WHERE size(shared_skills) > 0
                MERGE (e)-[r:SHARES_DOMAIN_WITH]->(c)
                SET r.weight = size(shared_skills),
                    r.shared_skills = shared_skills
                """,
                {
                    "candidate_id": candidate.id,
                    "team_id": candidate.team_id,
                    "org_id": self._org_id,
                },
            )

        return candidate.id

    async def delete_candidate_node(self, candidate_id: str) -> None:
        """Remove a temporary candidate node and all its projected edges."""
        async with self._driver.session() as session:
            await session.run(
                """
                MATCH (c:Candidate {id: $id, org_id: $org_id, is_temporary: true})
                DETACH DELETE c
                """,
                {"id": candidate_id, "org_id": self._org_id},
            )

    async def cleanup_stale_candidates(self) -> int:
        """Remove all temporary candidates older than 1 hour. Returns count deleted."""
        async with self._driver.session() as session:
            result = await session.run(
                """
                MATCH (c:Candidate {org_id: $org_id, is_temporary: true})
                WHERE c.inserted_at < datetime() - duration('PT1H')
                WITH c, c.id AS candidate_id
                DETACH DELETE c
                RETURN count(candidate_id) AS deleted
                """,
                {"org_id": self._org_id},
            )
            record = await result.single()
            return record["deleted"] if record else 0


# ─── NetworkX centrality (≤ threshold nodes) ─────────────────────────────────


def _compute_centrality_networkx(snapshot: GraphSnapshot) -> list[CentralityScore]:
    """In-process centrality for small graphs, on the ADR-009 affinity graph.

    Path metrics use ADR-006 lengths (strong tie = short path); ``degree`` counts
    affinity ties, so dependency-only (BLOCKS_TICKET_OF) links are not ties.
    """
    G = with_distances(affinity_graph(snapshot, multiplex_config()))
    closeness = nx.closeness_centrality(G, distance=DISTANCE_ATTR)
    betweenness = nx.betweenness_centrality(G, normalized=True, weight=DISTANCE_ATTR)
    degree = dict(G.degree())

    return [
        CentralityScore(
            engineer_id=node.id,
            closeness=round(closeness.get(node.id, 0.0), 6),
            betweenness=round(betweenness.get(node.id, 0.0), 6),
            degree=degree.get(node.id, 0),
        )
        for node in snapshot.nodes
    ]


# ─── Temporal helpers ─────────────────────────────────────────────────────────


def _native(record: dict[str, Any]) -> dict[str, Any]:
    """Convert neo4j.time values to Python datetimes so Pydantic can validate them."""
    return {k: v.to_native() if hasattr(v, "to_native") else v for k, v in record.items()}


def _aware(value: datetime | None) -> datetime | None:
    """Naive datetimes are taken as UTC (Neo4j compares zoned and local times as unequal)."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _merge_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sum logged and baseline evidence per (source, target, type), in key order."""
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for p in parts:
        key = (p["source_id"], p["target_id"], p["relationship"])
        if key not in merged:
            merged[key] = dict(p)
            continue
        m = merged[key]
        m["count"] += p["count"]
        m["decayed"] = (m.get("decayed") or 0.0) + (p.get("decayed") or 0.0)
        firsts = [t for t in (m["first_ts"], p["first_ts"]) if t is not None]
        lasts = [t for t in (m["last_ts"], p["last_ts"]) if t is not None]
        m["first_ts"] = min(firsts) if firsts else None
        m["last_ts"] = max(lasts) if lasts else None
    return [m for _, m in sorted(merged.items())]


def _merge_edge_parts(parts: list[dict[str, Any]], decays: bool = False) -> list[GraphEdge]:
    """GraphEdges from merged evidence; ``decayed_weight`` only when decay is on."""
    edges = []
    for m in _merge_parts(parts):
        decayed = m.pop("decayed", None)
        edges.append(
            GraphEdge(
                weight=float(m["count"]),
                decayed_weight=float(decayed) if decays and decayed is not None else None,
                **m,
            )
        )
    return edges


def _minute_bounds(t: datetime) -> tuple[datetime, datetime]:
    """(start of t's minute, end of it): the end is t itself when t is on the minute."""
    floor = t.replace(second=0, microsecond=0)
    return floor, floor if floor == t else floor + timedelta(minutes=1)


def _decay_meta(config: MultiplexConfig, reference: datetime | None) -> dict[str, Any]:
    """Snapshot provenance of the decay (empty when decay is off or nothing decayed)."""
    if not config.decays or reference is None:
        return {}
    return {
        "decay_tau_days": config.tau_by_relationship(),
        "decay_reference_at": reference,
    }
