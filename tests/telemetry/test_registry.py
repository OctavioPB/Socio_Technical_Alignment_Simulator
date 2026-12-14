"""ADR-011: registry client, wire format and registry-aware serde (in-memory registry)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import httpx
import pytest

from pipelines.kafka import topics
from pipelines.kafka.consumers.pr_review import PrReviewConsumer
from pipelines.kafka.registry import (
    COMPATIBILITY,
    TOPIC_SCHEMA_FILES,
    RegistrySerde,
    SchemaRegistryClient,
    SchemaRegistryError,
    bootstrap,
    frame,
    raw_schema,
    subject_for,
    unframe,
)
from pipelines.kafka.schema_compat import compatibility_errors
from pipelines.kafka.serialization import PR_REVIEW_SCHEMA, serialize

pytestmark = pytest.mark.asyncio

REVIEW = {
    "event_id": "github:review:1",
    "reviewer_id": "alice",
    "author_id": "bob",
    "repo": "acme/api",
    "pr_number": 7,
    "timestamp": 1_767_225_600_000,
    "files_changed": ["a.py"],
}


class FakeRegistry:
    """Confluent REST semantics that matter here, with BACKWARD_TRANSITIVE enforced."""

    def __init__(self) -> None:
        self.schemas: dict[int, str] = {}
        self.subjects: dict[str, list[int]] = {}
        self.config: dict[str, str] = {}
        self.calls: list[str] = []
        self.fail_with: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"message": "boom"})
        parts = request.url.path.strip("/").split("/")
        body = json.loads(request.content) if request.content else {}
        if parts[0] == "subjects" and request.method == "POST":
            subject = parts[1]
            text = body["schema"]
            for sid in self.subjects.get(subject, []):
                if self.schemas[sid] == text:
                    return httpx.Response(200, json={"id": sid})
            olds = [("v", json.loads(self.schemas[s])) for s in self.subjects.get(subject, [])]
            if self.config.get(subject) == COMPATIBILITY and compatibility_errors(
                json.loads(text), olds
            ):
                return httpx.Response(409, json={"error_code": 409, "message": "incompatible"})
            sid = next((i for i, t in self.schemas.items() if t == text), len(self.schemas) + 1)
            self.schemas[sid] = text
            self.subjects.setdefault(subject, []).append(sid)
            return httpx.Response(200, json={"id": sid})
        if parts[:2] == ["schemas", "ids"]:
            sid = int(parts[2])
            if sid not in self.schemas:
                return httpx.Response(404, json={"error_code": 40403, "message": "not found"})
            return httpx.Response(200, json={"schema": self.schemas[sid]})
        if parts[0] == "config" and request.method == "PUT":
            self.config[parts[1]] = body["compatibility"]
            return httpx.Response(200, json=body)
        if parts[0] == "config":
            return httpx.Response(200, json={"compatibilityLevel": self.config.get(parts[1], "")})
        if parts[0] == "subjects" and request.method == "GET":
            return httpx.Response(200, json=list(range(1, len(self.subjects[parts[1]]) + 1)))
        return httpx.Response(404, json={"message": "no route"})


@pytest.fixture
def registry() -> FakeRegistry:
    return FakeRegistry()


@pytest.fixture
async def client(registry: FakeRegistry):
    c = SchemaRegistryClient("http://registry", transport=httpx.MockTransport(registry.handler))
    yield c
    await c.aclose()


# ── Wire format ───────────────────────────────────────────────────────────────


async def test_frame_round_trip() -> None:
    assert frame(7, b"abc") == b"\x00\x00\x00\x00\x07abc"
    assert unframe(frame(7, b"abc")) == (7, b"abc")
    assert unframe(b"\x01\x00\x00\x00\x07") is None
    assert unframe(b"\x00\x01") is None


async def test_subject_naming() -> None:
    assert subject_for(topics.PR_REVIEWED) == "stas.github.pr.reviewed-value"
    assert set(TOPIC_SCHEMA_FILES) == set(topics.ALL_TOPICS)


# ── Bootstrap and the registry's own check ────────────────────────────────────


async def test_bootstrap_registers_lineage_in_order(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    ids = await bootstrap(client)
    subject = subject_for(topics.PR_REVIEWED)
    assert len(ids[subject]) == len(raw_schema("pr_review_event.avsc")) == 2
    assert registry.config[subject] == COMPATIBILITY
    assert await client.get_compatibility(subject) == COMPATIBILITY
    assert ids == await bootstrap(client)  # idempotent
    assert len(registry.subjects[subject]) == 2


async def test_registry_rejects_incompatible_schema(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    await bootstrap(client)
    bad = raw_schema("pr_review_event.avsc")[-1]
    bad = {**bad, "fields": [*bad["fields"], {"name": "x", "type": "string"}]}
    with pytest.raises(SchemaRegistryError) as exc:
        await client.register(subject_for(topics.PR_REVIEWED), bad)
    assert exc.value.status == 409


# ── Serde ─────────────────────────────────────────────────────────────────────


async def test_encode_decode_by_schema_id(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    serde = RegistrySerde(client)
    data = await serde.encode(topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)
    sid, _ = unframe(data)
    assert registry.schemas[sid]
    decoded = await RegistrySerde(
        SchemaRegistryClient("http://registry", transport=httpx.MockTransport(registry.handler))
    ).decode(data, PR_REVIEW_SCHEMA)
    assert decoded["files_changed"] == ["a.py"] and decoded["pr_number"] == 7


async def test_ids_and_schemas_are_cached(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    serde = RegistrySerde(client)
    for _ in range(3):
        data = await serde.encode(topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)
        await serde.decode(data, PR_REVIEW_SCHEMA)
    assert sum(c.startswith("POST /subjects") for c in registry.calls) == 1
    assert sum(c.startswith("GET /schemas/ids") for c in registry.calls) == 1


async def test_old_writer_schema_is_resolved_to_current_reader(
    client: SchemaRegistryClient,
) -> None:
    v1 = raw_schema("pr_review_event.avsc")[0]
    sid = await client.register(subject_for(topics.PR_REVIEWED), v1)
    import fastavro

    payload = serialize({k: v for k, v in REVIEW.items() if k != "files_changed"},
                        fastavro.parse_schema(v1))
    decoded = await RegistrySerde(client).decode(frame(sid, payload), PR_REVIEW_SCHEMA)
    assert decoded["files_changed"] == []  # default of the field added in v2


async def test_unframed_legacy_messages_still_decode(client: SchemaRegistryClient) -> None:
    legacy = serialize(REVIEW, PR_REVIEW_SCHEMA)
    assert (await RegistrySerde(client).decode(legacy, PR_REVIEW_SCHEMA))["event_id"] == (
        "github:review:1"
    )


async def test_unknown_id_falls_back_then_rejects_garbage(client: SchemaRegistryClient) -> None:
    with pytest.raises(ValueError):
        await RegistrySerde(client).decode(frame(999, b"\x01\x02"), PR_REVIEW_SCHEMA)


async def test_registry_outage_is_an_error_not_silent(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    data = await RegistrySerde(client).encode(topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)
    registry.fail_with = 503
    fresh = SchemaRegistryClient("http://registry", transport=httpx.MockTransport(registry.handler))
    with pytest.raises(SchemaRegistryError):
        await RegistrySerde(fresh).decode(data, PR_REVIEW_SCHEMA)


# ── Consumers and producer ────────────────────────────────────────────────────


async def test_consumer_decodes_framed_and_legacy(client: SchemaRegistryClient) -> None:
    serde = RegistrySerde(client)
    consumer = PrReviewConsumer("unused:9092", driver=None, serde=serde)  # type: ignore[arg-type]
    framed = await serde.encode(topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)
    assert (await consumer.decode(framed))["repo"] == "acme/api"
    assert (await consumer.decode(serialize(REVIEW, PR_REVIEW_SCHEMA)))["repo"] == "acme/api"
    plain = PrReviewConsumer("unused:9092", driver=None)  # type: ignore[arg-type]
    assert (await plain.decode(serialize(REVIEW, PR_REVIEW_SCHEMA)))["repo"] == "acme/api"


async def test_dlq_keeps_exact_bytes(client: SchemaRegistryClient) -> None:
    serde = RegistrySerde(client)
    consumer = PrReviewConsumer("unused:9092", driver=None, serde=serde)  # type: ignore[arg-type]
    sent: list[bytes] = []

    async def send_and_wait(topic: str, payload: bytes) -> None:
        sent.append(payload)

    consumer._producer = SimpleNamespace(send_and_wait=send_and_wait)  # type: ignore[assignment]
    value = await serde.encode(topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)
    await consumer._route_to_dlq(SimpleNamespace(partition=0, offset=5, value=value))
    assert base64.b64decode(json.loads(sent[0])["raw_b64"]) == value


async def test_api_producer_frames_and_survives_registry_outage(
    client: SchemaRegistryClient, registry: FakeRegistry
) -> None:
    from apps.api.routers.telemetry import _encode

    state = SimpleNamespace(avro_serde=RegistrySerde(client))
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    framed = await _encode(request, topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)  # type: ignore[arg-type]
    assert unframe(framed) is not None
    registry.fail_with = 503
    request.app.state.avro_serde = RegistrySerde(
        SchemaRegistryClient("http://registry", transport=httpx.MockTransport(registry.handler))
    )
    unframed = await _encode(request, topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA)  # type: ignore[arg-type]
    assert unframed == serialize(REVIEW, PR_REVIEW_SCHEMA)
    request.app.state.avro_serde = None
    assert await _encode(request, topics.PR_REVIEWED, REVIEW, PR_REVIEW_SCHEMA) == unframed  # type: ignore[arg-type]
