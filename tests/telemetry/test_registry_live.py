"""ADR-011 against a real Confluent-compatible registry (Karapace).

Runs only when SCHEMA_REGISTRY_URL is set, e.g. with the compose service:
    SCHEMA_REGISTRY_URL=http://localhost:8081 pytest tests/telemetry/test_registry_live.py
"""

from __future__ import annotations

import os
import uuid

import pytest

from pipelines.kafka import topics
from pipelines.kafka.registry import (
    COMPATIBILITY,
    RegistrySerde,
    SchemaRegistryClient,
    SchemaRegistryError,
    bootstrap,
    raw_schema,
    subject_for,
    unframe,
)
from pipelines.kafka.serialization import PR_REVIEW_SCHEMA, PUSH_SCHEMA

URL = os.environ.get("SCHEMA_REGISTRY_URL", "")
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not URL, reason="SCHEMA_REGISTRY_URL not set"),
]


@pytest.fixture
async def client():
    c = SchemaRegistryClient(URL)
    yield c
    await c.aclose()


def _record(name: str, fields: list[dict]) -> dict:
    return {"type": "record", "name": name, "namespace": "io.stas.test", "fields": fields}


async def test_bootstrap_sets_transitive_and_registers_lineage(
    client: SchemaRegistryClient,
) -> None:
    ids = await bootstrap(client)
    subject = subject_for(topics.PR_REVIEWED)
    assert await client.get_compatibility(subject) == COMPATIBILITY
    assert len(await client.versions(subject)) == len(raw_schema("pr_review_event.avsc"))
    assert await bootstrap(client) == ids  # idempotent


async def test_registry_enforces_backward_transitive(client: SchemaRegistryClient) -> None:
    """v3 reads v2 data but not v1 data: BACKWARD would accept it, TRANSITIVE must not."""
    subject = f"stas.test.{uuid.uuid4().hex}-value"
    await client.set_compatibility(subject)
    v1 = _record("Evt", [{"name": "a", "type": "string"}])
    v2 = _record(
        "Evt", [{"name": "a", "type": "string"}, {"name": "b", "type": "int", "default": 0}]
    )
    v3 = _record("Evt", [{"name": "a", "type": "string"}, {"name": "b", "type": "int"}])
    await client.register(subject, v1)
    await client.register(subject, v2)
    with pytest.raises(SchemaRegistryError) as exc:
        await client.register(subject, v3)
    assert exc.value.status == 409


async def test_field_without_default_is_rejected(client: SchemaRegistryClient) -> None:
    await bootstrap(client)
    current = raw_schema("pr_review_event.avsc")[-1]
    bad = {**current, "fields": [*current["fields"], {"name": "x", "type": "string"}]}
    assert await client.is_compatible(subject_for(topics.PR_REVIEWED), bad) is False
    with pytest.raises(SchemaRegistryError):
        await client.register(subject_for(topics.PR_REVIEWED), bad)


async def test_encode_decode_through_registry(client: SchemaRegistryClient) -> None:
    await bootstrap(client)
    push = {
        "event_id": "github:commit:acme/api:abc",
        "author_id": "alice",
        "repo": "acme/api",
        "commit_sha": "abc",
        "files_changed": ["a.py"],
        "timestamp": 1_767_225_600_000,
    }
    data = await RegistrySerde(client).encode(topics.GITHUB_PUSH, push, PUSH_SCHEMA)
    assert unframe(data) is not None
    fresh = SchemaRegistryClient(URL)  # no cache: the id must resolve on the server
    try:
        decoded = await RegistrySerde(fresh).decode(data, PUSH_SCHEMA)
    finally:
        await fresh.aclose()
    assert decoded["commit_sha"] == "abc"


async def test_v1_review_written_by_id_reads_as_current(client: SchemaRegistryClient) -> None:
    import fastavro

    from pipelines.kafka.registry import frame
    from pipelines.kafka.serialization import serialize

    ids = await bootstrap(client)
    v1_id = ids[subject_for(topics.PR_REVIEWED)][0]
    v1 = fastavro.parse_schema(raw_schema("pr_review_event.avsc")[0])
    payload = serialize(
        {
            "event_id": "github:review:9",
            "reviewer_id": "a",
            "author_id": "b",
            "repo": "acme/api",
            "pr_number": 1,
            "timestamp": 1_767_225_600_000,
        },
        v1,
    )
    fresh = SchemaRegistryClient(URL)
    try:
        decoded = await RegistrySerde(fresh).decode(frame(v1_id, payload), PR_REVIEW_SCHEMA)
    finally:
        await fresh.aclose()
    assert decoded["files_changed"] == []
