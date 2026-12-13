"""Schema Registry client and registry-aware Avro serde (ADR-011).

Wire format: the Confluent framing, understood by every Confluent-compatible tool
(Karapace, Apicurio's ccompat API, kcat, Kafka UI)::

    byte 0      magic byte 0x00
    bytes 1–4   schema id, big-endian unsigned int
    bytes 5…    Avro binary (schemaless) written with that schema

Subjects follow the TopicNameStrategy: ``{topic}-value``. Every subject is set
to ``BACKWARD_TRANSITIVE``, so the registry itself rejects a schema that cannot
read *all* earlier versions.

Decoding resolves the writer schema by id (cached), then reads it with the
consumer's current schema as reader. Messages without the framing (written
before ADR-011, or by the dev ``produce_events`` CLI) fall back to
``serialization.deserialize``, which tries the current and historical schemas.

Bootstrap (idempotent; registers ``history/*.vN.avsc`` oldest first, then the
current schema, so the registry holds the full lineage)::

    python -m pipelines.kafka.registry bootstrap [--url http://localhost:8081]
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import struct
from pathlib import Path
from typing import Any

import fastavro
import httpx

from pipelines.kafka import topics
from pipelines.kafka.serialization import deserialize

MAGIC = 0
HEADER = struct.Struct(">bI")
COMPATIBILITY = "BACKWARD_TRANSITIVE"
CONTENT_TYPE = "application/vnd.schemaregistry.v1+json"

SCHEMA_DIR = Path(__file__).parent / "schemas"
HISTORY_DIR = SCHEMA_DIR / "history"

# topic → schema file (one subject per event kind)
TOPIC_SCHEMA_FILES: dict[str, str] = {
    topics.PR_REVIEWED: "pr_review_event.avsc",
    topics.SLACK_THREAD_RESOLVED: "slack_thread_event.avsc",
    topics.JIRA_TICKET_BLOCKED: "jira_block_event.avsc",
    topics.GITHUB_PUSH: "push_event.avsc",
}


class SchemaRegistryError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"schema registry {status}: {message}")
        self.status = status


def subject_for(topic: str) -> str:
    return f"{topic}-value"


def frame(schema_id: int, payload: bytes) -> bytes:
    return HEADER.pack(MAGIC, schema_id) + payload


def unframe(data: bytes) -> tuple[int, bytes] | None:
    """``(schema_id, payload)`` for framed bytes, else None."""
    if len(data) < HEADER.size or data[0] != MAGIC:
        return None
    _, schema_id = HEADER.unpack_from(data)
    return schema_id, data[HEADER.size :]


def raw_schema(filename: str, history_dir: Path = HISTORY_DIR) -> list[dict]:
    """The raw JSON lineage of a schema file: history oldest first, current last."""
    stem = filename.removesuffix(".avsc")
    paths = sorted(
        history_dir.glob(f"{stem}.v*.avsc"), key=lambda p: int(p.stem.rsplit(".v", 1)[1])
    )
    paths.append(history_dir.parent / filename)
    return [json.loads(p.read_text("utf-8")) for p in paths]


def canonical(schema: dict) -> str:
    """Stable JSON text of a raw schema (registration key)."""
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


# ── Client ────────────────────────────────────────────────────────────────────


class SchemaRegistryClient:
    """Minimal async client for the Confluent Schema Registry REST API."""

    def __init__(
        self,
        url: str,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            timeout=timeout,
            headers={"Content-Type": CONTENT_TYPE, "Accept": CONTENT_TYPE},
            transport=transport,
        )
        self._by_id: dict[int, dict] = {}  # id → parsed writer schema
        self._ids: dict[tuple[str, str], int] = {}  # (subject, canonical) → id

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        r = await self._http.request(method, path, **kwargs)
        if r.status_code >= 400:
            try:
                body = r.json()
                message = body.get("message", r.text)
            except ValueError:
                message = r.text
            raise SchemaRegistryError(r.status_code, message)
        return r.json()

    async def register(self, subject: str, schema: dict) -> int:
        """Register (or look up) ``schema`` under ``subject``; returns its id.

        The registry rejects it (409) if it breaks the subject's compatibility.
        """
        key = (subject, canonical(schema))
        if key not in self._ids:
            body = await self._request(
                "POST", f"/subjects/{subject}/versions", json={"schema": key[1]}
            )
            self._ids[key] = int(body["id"])
        return self._ids[key]

    async def get_schema(self, schema_id: int) -> dict:
        """Parsed writer schema for ``schema_id`` (cached forever: ids are immutable)."""
        if schema_id not in self._by_id:
            body = await self._request("GET", f"/schemas/ids/{schema_id}")
            self._by_id[schema_id] = fastavro.parse_schema(json.loads(body["schema"]))
        return self._by_id[schema_id]

    async def set_compatibility(self, subject: str, level: str = COMPATIBILITY) -> None:
        await self._request("PUT", f"/config/{subject}", json={"compatibility": level})

    async def get_compatibility(self, subject: str) -> str:
        body = await self._request("GET", f"/config/{subject}")
        return body.get("compatibilityLevel", body.get("compatibility", ""))

    async def is_compatible(self, subject: str, schema: dict) -> bool:
        """Whether ``schema`` could be registered under ``subject`` right now."""
        try:
            body = await self._request(
                "POST",
                f"/compatibility/subjects/{subject}/versions/latest",
                json={"schema": canonical(schema)},
            )
        except SchemaRegistryError as exc:
            if exc.status == 404:  # no version yet: anything is compatible
                return True
            raise
        return bool(body.get("is_compatible"))

    async def versions(self, subject: str) -> list[int]:
        return list(await self._request("GET", f"/subjects/{subject}/versions"))


# ── Serde ─────────────────────────────────────────────────────────────────────


class RegistrySerde:
    """Encode with the registry framing; decode framed or legacy messages."""

    def __init__(self, client: SchemaRegistryClient) -> None:
        self.client = client
        self._raw: dict[str, dict] = {
            topic: raw_schema(name)[-1] for topic, name in TOPIC_SCHEMA_FILES.items()
        }

    async def encode(self, topic: str, record: dict, schema: dict) -> bytes:
        """Frame ``record`` with the id of the topic's current schema."""
        schema_id = await self.client.register(subject_for(topic), self._raw[topic])
        buf = io.BytesIO()
        fastavro.schemaless_writer(buf, schema, record)
        return frame(schema_id, buf.getvalue())

    async def decode(self, data: bytes, reader: dict) -> dict:
        framed = unframe(data)
        if framed is not None:
            schema_id, payload = framed
            try:
                writer = await self.client.get_schema(schema_id)
            except SchemaRegistryError as exc:
                if exc.status != 404:
                    raise  # registry down: let the consumer retry / DLQ
                writer = None
            if writer is not None:
                buf = io.BytesIO(payload)
                try:
                    record = fastavro.schemaless_reader(buf, writer, reader)
                except Exception:  # noqa: BLE001 — not ours after all; try the legacy path
                    record = None
                if record is not None and buf.tell() == len(payload):
                    return record  # type: ignore[return-value]
        return deserialize(data, reader)  # pre-ADR-011 or dev CLI messages


async def bootstrap(client: SchemaRegistryClient) -> dict[str, list[int]]:
    """Set BACKWARD_TRANSITIVE and register every version of every subject, in order."""
    out: dict[str, list[int]] = {}
    for topic, filename in TOPIC_SCHEMA_FILES.items():
        subject = subject_for(topic)
        await client.set_compatibility(subject)
        out[subject] = [await client.register(subject, s) for s in raw_schema(filename)]
    return out


def serde_from_env() -> RegistrySerde | None:
    """A serde when ``SCHEMA_REGISTRY_URL`` is set, else None (embedded-schema mode)."""
    url = os.environ.get("SCHEMA_REGISTRY_URL", "")
    return RegistrySerde(SchemaRegistryClient(url)) if url else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="STAS schema registry tools (ADR-011)")
    parser.add_argument("command", choices=["bootstrap"])
    parser.add_argument(
        "--url", default=os.environ.get("SCHEMA_REGISTRY_URL", "http://localhost:8081")
    )
    args = parser.parse_args(argv)

    async def run() -> None:
        client = SchemaRegistryClient(args.url)
        try:
            for subject, ids in (await bootstrap(client)).items():
                print(f"{subject}: {COMPATIBILITY}, schema ids {ids}")
        finally:
            await client.aclose()

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
