"""ADR-008: immutable Parquet graph snapshots (hash, round trip, retention)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

pytest.importorskip("pyarrow")

from neo4j_snapshot import (  # noqa: E402
    PARQUET_RETENTION,
    Neo4jSnapshotOperator,
    prune_parquet_snapshots,
    read_parquet_snapshot,
    snapshot_content_hash,
    verify_parquet_snapshot,
    write_parquet_snapshot,
)

NODES = [
    {"id": "eng-a", "team": "platform", "seniority": "senior"},
    {"id": "eng-b", "team": "platform", "seniority": "mid"},
    {"id": "eng-c", "team": "platform", "seniority": "junior"},
]
EDGES = [
    {
        "source": "eng-a",
        "target": "eng-b",
        "rel": "REVIEWS_PR_OF",
        "weight": 3,
        "count": 3,
        "first_ts": "2026-01-02T10:00:00Z",
        "last_ts": "2026-03-01T09:00:00Z",
    },
    {
        "source": "eng-b",
        "target": "eng-c",
        "rel": "RESOLVES_DOUBT_FOR",
        "weight": 1.5,
        "count": None,
        "first_ts": None,
        "last_ts": None,
    },
]


def _write(tmp_path, snapshot_id="snap-1", captured_at=None, edges=EDGES):
    captured_at = captured_at or datetime.now(tz=UTC).isoformat()
    return write_parquet_snapshot(
        str(tmp_path), "platform", snapshot_id, captured_at, NODES, edges
    )


class TestContentHash:
    def test_independent_of_row_order(self) -> None:
        assert snapshot_content_hash(NODES, EDGES) == snapshot_content_hash(
            list(reversed(NODES)), list(reversed(EDGES))
        )

    def test_int_and_float_weights_hash_equal(self) -> None:
        as_float = [{**e, "weight": float(e["weight"])} for e in EDGES]
        assert snapshot_content_hash(NODES, EDGES) == snapshot_content_hash(NODES, as_float)

    def test_changes_when_content_changes(self) -> None:
        changed = [{**EDGES[0], "weight": 4}, EDGES[1]]
        assert snapshot_content_hash(NODES, EDGES) != snapshot_content_hash(NODES, changed)

    def test_prefixed_sha256(self) -> None:
        h = snapshot_content_hash(NODES, EDGES)
        assert h.startswith("sha256:") and len(h) == len("sha256:") + 64


class TestParquetRoundTrip:
    def test_written_at_team_path_without_tmp_leftovers(self, tmp_path) -> None:
        path = _write(tmp_path)
        assert path == tmp_path / "platform" / "snap-1.parquet"
        assert list((tmp_path / "platform").iterdir()) == [path]

    def test_round_trip_preserves_content_and_hash(self, tmp_path) -> None:
        path = _write(tmp_path)
        meta, nodes, edges = read_parquet_snapshot(path)
        assert meta["stas.snapshot_id"] == "snap-1"
        assert meta["stas.team_id"] == "platform"
        assert meta["stas.content_hash"] == snapshot_content_hash(NODES, EDGES)
        assert sorted(n["id"] for n in nodes) == ["eng-a", "eng-b", "eng-c"]
        assert len(edges) == 2
        assert edges[0]["weight"] == 3.0 and edges[0]["count"] == 3.0
        assert edges[1]["count"] is None
        assert snapshot_content_hash(nodes, edges) == meta["stas.content_hash"]

    def test_verify_accepts_untouched_file(self, tmp_path) -> None:
        assert verify_parquet_snapshot(_write(tmp_path)) is True

    def test_verify_detects_tampering(self, tmp_path) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        path = _write(tmp_path)
        table = pq.read_table(path)
        weights = table.column("weight").to_pylist()
        weights[0] = 99.0
        tampered = table.set_column(
            table.schema.get_field_index("weight"), "weight", pa.array(weights, pa.float64())
        ).replace_schema_metadata(table.schema.metadata)
        pq.write_table(tampered, path)
        assert verify_parquet_snapshot(path) is False

    def test_empty_graph(self, tmp_path) -> None:
        path = write_parquet_snapshot(
            str(tmp_path), "empty", "snap-0", datetime.now(tz=UTC).isoformat(), [], []
        )
        assert verify_parquet_snapshot(path) is True


class TestRetention:
    def test_prunes_by_recorded_capture_time(self, tmp_path) -> None:
        now = datetime(2026, 12, 12, tzinfo=UTC)
        old = _write(
            tmp_path, "old", (now - PARQUET_RETENTION - timedelta(days=1)).isoformat()
        )
        recent = _write(tmp_path, "recent", (now - timedelta(days=30)).isoformat())
        assert prune_parquet_snapshots(str(tmp_path), now=now) == 1
        assert not old.exists()
        assert recent.exists()

    def test_ignores_files_without_metadata(self, tmp_path) -> None:
        import pyarrow as pa
        import pyarrow.parquet as pq

        foreign = tmp_path / "platform" / "foreign.parquet"
        foreign.parent.mkdir(parents=True)
        pq.write_table(pa.table({"x": [1]}), foreign)
        assert prune_parquet_snapshots(str(tmp_path)) == 0
        assert foreign.exists()

    def test_retention_is_24_months(self) -> None:
        assert timedelta(days=730) == PARQUET_RETENTION


class TestOperatorWritesParquet:
    def _session(self) -> MagicMock:
        session = MagicMock()

        def run(query, params=None):
            if "RETURN e.id AS id" in query:
                return [dict(n) for n in NODES]
            if "RETURN s.id AS source" in query:
                return [dict(e) for e in EDGES]
            return MagicMock()

        session.run.side_effect = run
        return session

    def _driver(self, session: MagicMock) -> MagicMock:
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        return driver

    def test_snapshot_node_records_hash_and_path(self, tmp_path) -> None:
        session = self._session()
        op = Neo4jSnapshotOperator(
            task_id="snap", team_id="platform", snapshot_dir=str(tmp_path)
        )
        snapshot_id = op._take_snapshot(self._driver(session))

        path = tmp_path / "platform" / f"{snapshot_id}.parquet"
        assert path.exists() and verify_parquet_snapshot(path)
        create = [c for c in session.run.call_args_list if "CREATE (s:GraphSnapshot" in c.args[0]]
        params = create[0].args[1]
        assert params["content_hash"] == snapshot_content_hash(NODES, EDGES)
        assert params["parquet_path"] == str(path)

    def test_empty_snapshot_dir_disables_parquet(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        session = self._session()
        op = Neo4jSnapshotOperator(task_id="snap", team_id="platform", snapshot_dir="")
        op._take_snapshot(self._driver(session))
        create = [c for c in session.run.call_args_list if "CREATE (s:GraphSnapshot" in c.args[0]]
        assert create[0].args[1]["parquet_path"] == ""
        assert list(tmp_path.iterdir()) == []

    def test_snapshot_dir_defaults_to_env(self, monkeypatch) -> None:
        monkeypatch.setenv("STAS_SNAPSHOT_DIR", "/data/snaps")
        op = Neo4jSnapshotOperator(task_id="snap", team_id="platform")
        assert op.snapshot_dir == "/data/snaps"
