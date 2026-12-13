"""Avro serialization helpers using fastavro (no Schema Registry yet — ADR-011).

Schemas are loaded from pipelines/kafka/schemas/*.avsc and parsed once at
import time. Calling parse_schema is expensive — do it at module level.

Schema evolution without a registry
-----------------------------------
Messages are *schemaless* (no magic byte or schema id), so a reader must know
which schema wrote each message.  Every earlier version of a schema is kept in
``schemas/history/<name>.v<N>.avsc``.  ``deserialize`` first tries the current
schema and, if the bytes do not decode to exactly one record, retries with each
historical writer schema, resolved to the current reader schema (new fields
take their defaults).  So a consumer on the new schema can still replay
messages written by old producers, and evolution must stay backward compatible:
only append fields, always with a default.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import fastavro

_SCHEMA_DIR = Path(__file__).parent / "schemas"
_HISTORY_DIR = _SCHEMA_DIR / "history"


def _parse(path: Path) -> dict:
    return fastavro.parse_schema(json.loads(path.read_text(encoding="utf-8")))  # type: ignore[return-value]


def _load(filename: str) -> dict:
    return _parse(_SCHEMA_DIR / filename)


def _history(filename: str) -> list[dict]:
    """Earlier versions of ``filename``, newest first."""
    stem = filename.removesuffix(".avsc")
    paths = sorted(
        _HISTORY_DIR.glob(f"{stem}.v*.avsc"),
        key=lambda p: int(p.stem.rsplit(".v", 1)[1]),
        reverse=True,
    )
    return [_parse(p) for p in paths]


PR_REVIEW_SCHEMA = _load("pr_review_event.avsc")
SLACK_THREAD_SCHEMA = _load("slack_thread_event.avsc")
JIRA_BLOCK_SCHEMA = _load("jira_block_event.avsc")
PUSH_SCHEMA = _load("push_event.avsc")

# Current schema (by identity) → earlier writer schemas, newest first.
_WRITER_HISTORY: dict[int, list[dict]] = {
    id(PR_REVIEW_SCHEMA): _history("pr_review_event.avsc"),
    id(SLACK_THREAD_SCHEMA): _history("slack_thread_event.avsc"),
    id(JIRA_BLOCK_SCHEMA): _history("jira_block_event.avsc"),
    id(PUSH_SCHEMA): _history("push_event.avsc"),
}


def serialize(record: dict, schema: dict) -> bytes:
    """Serialize a dict to Avro bytes (schemaless — no magic byte/schema ID)."""
    buf = io.BytesIO()
    fastavro.schemaless_writer(buf, schema, record)
    return buf.getvalue()


def _read_exactly(data: bytes, writer: dict, reader: dict | None) -> dict | None:
    buf = io.BytesIO(data)
    try:
        record = fastavro.schemaless_reader(buf, writer, reader)
    except Exception:
        return None
    return record if buf.tell() == len(data) else None  # type: ignore[return-value]


def deserialize(data: bytes, schema: dict) -> dict:
    """Deserialize Avro bytes written with ``schema`` or any earlier version of it."""
    record = _read_exactly(data, schema, None)
    if record is not None:
        return record
    for writer in _WRITER_HISTORY.get(id(schema), []):
        record = _read_exactly(data, writer, schema)
        if record is not None:
            return record
    raise ValueError("message does not match the current or any historical schema version")
