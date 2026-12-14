"""Avro schema evolution (ADR-008 §6) and GitHub push → PushEvent mapping."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import fastavro
import pytest

from apps.api.routers.telemetry import push_events
from pipelines.kafka.serialization import (
    PR_REVIEW_SCHEMA,
    PUSH_SCHEMA,
    deserialize,
    serialize,
)

SCHEMAS = Path(__file__).resolve().parents[2] / "pipelines" / "kafka" / "schemas"

REVIEW_V1 = {
    "event_id": "github:review:1",
    "reviewer_id": "alice",
    "author_id": "bob",
    "pr_number": 7,
    "repo": "acme/api",
    "timestamp": 1_767_225_600_000,
}


def _v1_writer() -> dict:
    return fastavro.parse_schema(
        json.loads((SCHEMAS / "history" / "pr_review_event.v1.avsc").read_text("utf-8"))
    )


def _write(record: dict, schema: dict) -> bytes:
    buf = io.BytesIO()
    fastavro.schemaless_writer(buf, schema, record)
    return buf.getvalue()


def _v1_record() -> dict:
    """A record valid for the v1 schema, whatever optional fields it declares."""
    writer = json.loads((SCHEMAS / "history" / "pr_review_event.v1.avsc").read_text("utf-8"))
    record = {}
    for field in writer["fields"]:
        if field["name"] in REVIEW_V1:
            record[field["name"]] = REVIEW_V1[field["name"]]
        elif "default" in field:
            record[field["name"]] = field["default"]
        else:
            pytest.fail(f"add a sample value for v1 field {field['name']!r}")
    return record


def test_v1_review_bytes_decode_with_default_files() -> None:
    raw = _write(_v1_record(), _v1_writer())
    decoded = deserialize(raw, PR_REVIEW_SCHEMA)
    assert decoded["event_id"] == "github:review:1"
    assert decoded["files_changed"] == []


def test_current_review_round_trips() -> None:
    record = {**_v1_record(), "files_changed": ["src/a.py", "src/b.py"]}
    assert deserialize(serialize(record, PR_REVIEW_SCHEMA), PR_REVIEW_SCHEMA)[
        "files_changed"
    ] == ["src/a.py", "src/b.py"]


def test_every_historical_schema_is_readable_by_current() -> None:
    """Backward compatibility: each history/*.vN.avsc resolves to its current schema."""
    for path in sorted((SCHEMAS / "history").glob("*.v*.avsc")):
        current = SCHEMAS / (path.name.split(".v")[0] + ".avsc")
        writer_json = json.loads(path.read_text("utf-8"))
        reader_json = json.loads(current.read_text("utf-8"))
        writer_names = {f["name"] for f in writer_json["fields"]}
        for field in reader_json["fields"]:
            if field["name"] not in writer_names:
                assert "default" in field, f"{current.name}: {field['name']} needs a default"


def test_garbage_is_rejected() -> None:
    with pytest.raises(ValueError):
        deserialize(b"\x00\x01garbage", PR_REVIEW_SCHEMA)


def test_push_event_round_trips() -> None:
    event = {
        "event_id": "github:commit:acme/api:abc123",
        "author_id": "alice",
        "repo": "acme/api",
        "commit_sha": "abc123",
        "files_changed": ["README.md"],
        "timestamp": 1_767_225_600_000,
    }
    decoded = deserialize(serialize(event, PUSH_SCHEMA), PUSH_SCHEMA)
    assert decoded["files_changed"] == ["README.md"]
    assert decoded["timestamp"] == datetime(2026, 1, 1, tzinfo=UTC)


# ── push_events mapping ───────────────────────────────────────────────────────

PUSH_PAYLOAD = {
    "repository": {"full_name": "acme/api"},
    "commits": [
        {
            "id": "c1",
            "author": {"username": "alice"},
            "timestamp": "2026-01-01T10:00:00+00:00",
            "added": ["b.py"],
            "modified": ["a.py", "b.py"],
            "removed": ["old.py"],
        },
        {"id": "c2", "author": {"name": "No Login"}, "timestamp": "2026-01-01T11:00:00Z"},
        {"id": "c3", "author": {"username": "bob"}, "timestamp": "not-a-date"},
    ],
}


def test_push_events_one_per_attributable_commit() -> None:
    events = push_events(PUSH_PAYLOAD)
    assert [e["commit_sha"] for e in events] == ["c1", "c3"]  # c2 has no GitHub login


def test_push_event_fields() -> None:
    first = push_events(PUSH_PAYLOAD)[0]
    assert first["event_id"] == "github:commit:acme/api:c1"
    assert first["author_id"] == "alice"
    assert first["files_changed"] == ["a.py", "b.py", "old.py"]  # sorted, deduplicated
    assert first["timestamp"] == int(datetime(2026, 1, 1, 10, tzinfo=UTC).timestamp() * 1000)


def test_push_event_ids_are_deterministic() -> None:
    assert push_events(PUSH_PAYLOAD)[0]["event_id"] == push_events(PUSH_PAYLOAD)[0]["event_id"]


def test_bad_timestamp_falls_back_to_now_and_events_serialize() -> None:
    events = push_events(PUSH_PAYLOAD)
    assert events[1]["timestamp"] > 0
    for e in events:
        assert deserialize(serialize(e, PUSH_SCHEMA), PUSH_SCHEMA)["commit_sha"] == e["commit_sha"]


def test_empty_push() -> None:
    assert push_events({"repository": {"full_name": "acme/api"}, "commits": []}) == []
