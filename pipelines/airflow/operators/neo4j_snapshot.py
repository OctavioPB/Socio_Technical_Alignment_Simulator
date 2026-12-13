"""Neo4jSnapshotOperator — atomic graph snapshot with rollback support.

Stores a versioned :GraphSnapshot node in Neo4j containing the full
adjacency matrix and closeness centrality scores for a team (or all teams).
Snapshots older than 30 days are pruned on each run to bound storage.

ADR-008: every snapshot is also written as an immutable Parquet file
(``{snapshot_dir}/{team_id}/{snapshot_id}.parquet``) with a content hash, kept
for 24 months, so validation (ADR-019) can recover any past graph exactly.

execute() returns the snapshot_id string via XCom so downstream tasks
can reference this specific version. rollback() deletes the node when a
caller wants to undo a dangling partial snapshot after downstream failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    from airflow.models import BaseOperator  # type: ignore[import]

    _BASE: type = BaseOperator
except ImportError:
    _BASE = object  # tests outside the Airflow container use this fallback


class Neo4jSnapshotOperator(_BASE):  # type: ignore[misc]
    """Airflow operator — atomically snapshot the knowledge graph to Neo4j."""

    ui_color = "#003366"

    def __init__(
        self,
        task_id: str,
        team_id: str,
        neo4j_uri: str | None = None,
        neo4j_user: str | None = None,
        neo4j_password: str | None = None,
        snapshot_dir: str | None = None,
        **kwargs: Any,
    ) -> None:
        if _BASE is not object:
            super().__init__(task_id=task_id, **kwargs)
        else:
            self.task_id = task_id

        self.team_id = team_id
        self._neo4j_uri = neo4j_uri
        self._neo4j_user = neo4j_user
        self._neo4j_password = neo4j_password
        # Empty string disables the Parquet copy (e.g. in unit tests)
        self.snapshot_dir = (
            snapshot_dir
            if snapshot_dir is not None
            else os.environ.get("STAS_SNAPSHOT_DIR", "/opt/airflow/snapshots")
        )

    # ── Config ────────────────────────────────────────────────────────────────

    def _get_driver(self) -> Any:
        from neo4j import GraphDatabase  # type: ignore[import]

        return GraphDatabase.driver(
            self._neo4j_uri or os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
            auth=(
                self._neo4j_user or os.environ.get("NEO4J_USER", "neo4j"),
                self._neo4j_password or os.environ.get("NEO4J_PASSWORD", "changeme_dev"),
            ),
        )

    def _info(self, msg: str, *args: object) -> None:
        try:
            self.log.info(msg, *args)  # type: ignore[attr-defined]
        except AttributeError:
            print(msg % args if args else msg)

    # ── Airflow entry point ───────────────────────────────────────────────────

    def execute(self, context: Any) -> str:  # noqa: ARG002
        driver = self._get_driver()
        try:
            snapshot_id = self._take_snapshot(driver)
        finally:
            driver.close()
        return snapshot_id

    # ── Core logic (testable without Airflow) ─────────────────────────────────

    def _take_snapshot(self, driver: Any) -> str:
        snapshot_id = str(uuid.uuid4())
        captured_at = datetime.now(tz=UTC).isoformat()

        with driver.session() as session:
            nodes = self._fetch_nodes(session)
            edges = self._fetch_edges(session)
            centrality = compute_closeness_centrality(nodes, edges)
            content_hash = snapshot_content_hash(nodes, edges)
            parquet_path = ""
            if self.snapshot_dir:
                parquet_path = str(
                    write_parquet_snapshot(
                        self.snapshot_dir, self.team_id, snapshot_id, captured_at, nodes, edges
                    )
                )
                pruned = prune_parquet_snapshots(self.snapshot_dir)
                if pruned:
                    self._info("Pruned %d Parquet snapshots past retention", pruned)

            # Prune snapshots older than 30 days to bound storage
            session.run(
                """
                MATCH (s:GraphSnapshot {team_id: $team_id})
                WHERE s.captured_at < datetime() - duration('P30D')
                DELETE s
                """,
                {"team_id": self.team_id},
            )

            # Single CREATE — if it fails, no partial state is left
            session.run(
                """
                CREATE (s:GraphSnapshot {
                    snapshot_id:     $snapshot_id,
                    team_id:         $team_id,
                    captured_at:     datetime($captured_at),
                    node_count:      $node_count,
                    edge_count:      $edge_count,
                    centrality_json: $centrality_json,
                    nodes_json:      $nodes_json,
                    edges_json:      $edges_json,
                    content_hash:    $content_hash,
                    parquet_path:    $parquet_path
                })
                """,
                {
                    "snapshot_id": snapshot_id,
                    "team_id": self.team_id,
                    "captured_at": captured_at,
                    "node_count": len(nodes),
                    "edge_count": len(edges),
                    "centrality_json": json.dumps(centrality),
                    "nodes_json": json.dumps(nodes),
                    "edges_json": json.dumps(edges),
                    "content_hash": content_hash,
                    "parquet_path": parquet_path,
                },
            )

        self._info(
            "Snapshot %s written: %d nodes, %d edges (team=%s)",
            snapshot_id[:8],
            len(nodes),
            len(edges),
            self.team_id,
        )
        return snapshot_id

    def _fetch_nodes(self, session: Any) -> list[dict]:
        if self.team_id == "all":
            result = session.run(
                """
                MATCH (e:Engineer)
                RETURN e.id AS id, e.team AS team, e.seniority AS seniority
                ORDER BY e.id
                """
            )
        else:
            result = session.run(
                """
                MATCH (e:Engineer {team: $team})
                RETURN e.id AS id, e.team AS team, e.seniority AS seniority
                ORDER BY e.id
                """,
                {"team": self.team_id},
            )
        return [dict(r) for r in result]

    def _fetch_edges(self, session: Any) -> list[dict]:
        # Relationship types are Cypher literals — not user input
        _rels = "REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH"
        if self.team_id == "all":
            result = session.run(
                f"""
                MATCH (s:Engineer)-[r:{_rels}]->(t:Engineer)
                RETURN s.id AS source, t.id AS target,
                       type(r) AS rel, coalesce(r.weight, 1) AS weight,
                       r.count AS count, toString(r.valid_from) AS first_ts,
                       toString(r.last_event_at) AS last_ts
                """
            )
        else:
            result = session.run(
                f"""
                MATCH (s:Engineer {{team: $team}})-[r:{_rels}]->(t:Engineer {{team: $team}})
                RETURN s.id AS source, t.id AS target,
                       type(r) AS rel, coalesce(r.weight, 1) AS weight,
                       r.count AS count, toString(r.valid_from) AS first_ts,
                       toString(r.last_event_at) AS last_ts
                """,
                {"team": self.team_id},
            )
        return [dict(r) for r in result]

    def rollback(self, snapshot_id: str) -> None:
        """Delete a snapshot node — for use in on_failure_callback."""
        driver = self._get_driver()
        try:
            with driver.session() as session:
                session.run(
                    "MATCH (s:GraphSnapshot {snapshot_id: $id}) DELETE s",
                    {"id": snapshot_id},
                )
        finally:
            driver.close()
        self._info("Rolled back snapshot %s", snapshot_id[:8])


# ── Pure-Python helper (testable without Neo4j or Airflow) ───────────────────


def compute_closeness_centrality(
    nodes: list[dict], edges: list[dict]
) -> list[dict]:
    """Compute NetworkX closeness centrality for a list of node/edge dicts."""
    import networkx as nx  # type: ignore[import]

    G: nx.Graph = nx.Graph()
    G.add_nodes_from(n["id"] for n in nodes)
    for e in edges:
        src, tgt, w = e["source"], e["target"], float(e.get("weight", 1))
        if G.has_edge(src, tgt):
            G[src][tgt]["weight"] += w
        else:
            G.add_edge(src, tgt, weight=w)

    closeness = nx.closeness_centrality(G)
    return [
        {"engineer_id": n["id"], "closeness": round(closeness.get(n["id"], 0.0), 6)}
        for n in nodes
    ]


# ── Immutable Parquet snapshots (ADR-008) ─────────────────────────────────────

PARQUET_RETENTION = timedelta(days=730)  # 24 months; ADR-016 may shorten it
_EDGE_COLUMNS = ("source", "target", "rel", "weight", "count", "first_ts", "last_ts")
_NODE_COLUMNS = ("id", "team", "seniority")


def _edge_row(e: dict) -> tuple:
    """Edge as stored in Parquet: numbers as floats, so a round trip keeps the hash."""
    count = e.get("count")
    return (
        e["source"],
        e["target"],
        e["rel"],
        float(e["weight"]),
        None if count is None else float(count),
        e.get("first_ts"),
        e.get("last_ts"),
    )


def _canonical(nodes: list[dict], edges: list[dict]) -> bytes:
    node_rows = sorted(
        (tuple(n.get(c) for c in _NODE_COLUMNS) for n in nodes), key=lambda r: json.dumps(r)
    )
    edge_rows = sorted((_edge_row(e) for e in edges), key=lambda r: json.dumps(r))
    return json.dumps({"nodes": node_rows, "edges": edge_rows}, sort_keys=True).encode()


def snapshot_content_hash(nodes: list[dict], edges: list[dict]) -> str:
    """SHA-256 of the snapshot's canonical content, independent of row order and
    of the Parquet writer, so the same graph always has the same hash."""
    return "sha256:" + hashlib.sha256(_canonical(nodes, edges)).hexdigest()


def write_parquet_snapshot(
    root: str,
    team_id: str,
    snapshot_id: str,
    captured_at: str,
    nodes: list[dict],
    edges: list[dict],
) -> Path:
    """Write the edge list (and node list) to ``{root}/{team_id}/{snapshot_id}.parquet``.

    Written to a temporary name and renamed, so a reader never sees a partial file.
    The content hash and capture time are stored in the file's metadata.
    """
    import pyarrow as pa  # type: ignore[import]
    import pyarrow.parquet as pq  # type: ignore[import]

    table = pa.table(
        {
            "source": pa.array([e["source"] for e in edges], pa.string()),
            "target": pa.array([e["target"] for e in edges], pa.string()),
            "rel": pa.array([e["rel"] for e in edges], pa.string()),
            "weight": pa.array([float(e["weight"]) for e in edges], pa.float64()),
            "count": pa.array(
                [None if e.get("count") is None else float(e["count"]) for e in edges],
                pa.float64(),
            ),
            "first_ts": pa.array([e.get("first_ts") for e in edges], pa.string()),
            "last_ts": pa.array([e.get("last_ts") for e in edges], pa.string()),
        }
    )
    metadata = {
        b"stas.snapshot_id": snapshot_id.encode(),
        b"stas.team_id": team_id.encode(),
        b"stas.captured_at": captured_at.encode(),
        b"stas.content_hash": snapshot_content_hash(nodes, edges).encode(),
        b"stas.nodes_json": json.dumps(
            [{c: n.get(c) for c in _NODE_COLUMNS} for n in nodes], sort_keys=True
        ).encode(),
        b"stas.format_version": b"1",
    }
    table = table.replace_schema_metadata(metadata)

    directory = Path(root) / team_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{snapshot_id}.parquet"
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)
    return path


def read_parquet_snapshot(path: str | Path) -> tuple[dict[str, str], list[dict], list[dict]]:
    """Return (metadata, nodes, edges) of a Parquet snapshot."""
    import pyarrow.parquet as pq  # type: ignore[import]

    table = pq.read_table(path)
    meta = {k.decode(): v.decode() for k, v in (table.schema.metadata or {}).items()}
    nodes = json.loads(meta.get("stas.nodes_json", "[]"))
    return meta, nodes, table.to_pylist()


def verify_parquet_snapshot(path: str | Path) -> bool:
    """True when the file's content still matches the hash recorded at write time."""
    meta, nodes, edges = read_parquet_snapshot(path)
    return meta.get("stas.content_hash") == snapshot_content_hash(nodes, edges)


def prune_parquet_snapshots(
    root: str, retention: timedelta = PARQUET_RETENTION, now: datetime | None = None
) -> int:
    """Delete Parquet snapshots captured more than ``retention`` ago; return how many.

    Uses the capture time stored in the file, not the file's mtime, so copying or
    restoring files does not extend their life.
    """
    import pyarrow.parquet as pq  # type: ignore[import]

    cutoff = (now or datetime.now(tz=UTC)) - retention
    removed = 0
    for path in Path(root).glob("*/*.parquet"):
        meta = pq.read_schema(path).metadata or {}
        raw = meta.get(b"stas.captured_at")
        if raw is None:
            continue
        captured = datetime.fromisoformat(raw.decode())
        if captured.tzinfo is None:
            captured = captured.replace(tzinfo=UTC)
        if captured < cutoff:
            path.unlink()
            removed += 1
    return removed
