# ADR-011 — Schema Registry with BACKWARD_TRANSITIVE Compatibility for Telemetry Events

**Date:** 2026-12-12  
**Status:** Accepted (implemented 2026-12-12)  
**Deciders:** Engineering Lead, Data Engineering Lead  
**Workstream:** WS2 — Temporal Graph Data  
**Related:** ADR-008 (event log as source of truth)

---

## Context

The Avro schemas live in `pipelines/kafka/schemas/*.avsc` and are embedded at serialisation time
(`pipelines/kafka/serialization.py`). CLAUDE.md states "Avro schema changes must be backward
compatible", but nothing enforces it.

Once Kafka becomes the source of truth (ADR-008), every replay from offset 0 must decode events
written with *every* earlier schema version. ADR-008 and ADR-010 are about to add fields such as
`files_changed` and a `PushEvent`.

## Decision

1. Run a **Schema Registry** (Confluent-compatible; Apicurio or Karapace are acceptable
   open-source alternatives) next to Kafka in `docker-compose.yml` and the Helm chart.
2. Set every subject to **BACKWARD_TRANSITIVE**: a new schema must read data written with *all*
   earlier versions, not just the latest. This is the mode that protects replays from offset 0.
3. Producers and consumers use registry-aware serialisation (schema ID in the message header).
   The embedded-schema path stays only for the `produce_events` CLI in dev.
4. **CI check:** a job in `.github/workflows/ci.yml` runs a compatibility check for each changed
   `.avsc` against the previous versions on `master`. It uses `fastavro` schema resolution, so it
   needs no running registry.
5. Rules for authors:
   - only add fields with defaults;
   - never rename, remove or change the type of a field;
   - new event kinds get new subjects.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| BACKWARD (latest only) | Doesn't guarantee decoding of old events during full replays |
| Protobuf / JSON Schema | Migration cost with no gain; Avro is in place |
| Rely on code review | The rule already exists in CLAUDE.md and was never enforced |

## Consequences

- One more service in dev and in k8s, though it's small.
- The `pipeline-engineer` agent and CI enforce the rule mechanically.

## Implementation Notes

1. **Registry.** Karapace 6.2.4 (`ghcr.io/aiven-open/karapace`, Apache-2.0; Confluent REST API).
   It stores schemas in the `_schemas` Kafka topic, so the service is stateless. It is the
   global default for new subjects (`KARAPACE_COMPATIBILITY=BACKWARD_TRANSITIVE`).
   - Compose: `schema-registry`, plus a one-shot `schema-registry-init`. The `api` and
     `telemetry` services wait for that init to finish.
   - Helm: `templates/schema-registry.yaml` (Deployment, Service, and a
     post-install/post-upgrade bootstrap Job), behind `schemaRegistry.enabled`.
   - Raw manifests: `k8s/kafka/schema-registry.yaml`.
   - `SCHEMA_REGISTRY_URL` is set in every config map.
2. **Bootstrap.** `python -m pipelines.kafka.registry bootstrap` sets `BACKWARD_TRANSITIVE` on
   each `{topic}-value` subject. It then registers `schemas/history/*.vN.avsc` oldest first and
   the current schema last, so the registry holds the full lineage and checks every new version
   against all of it. It is idempotent.
3. **Wire format (deviation).** The ADR said "schema ID in the message header". The
   implementation uses the standard Confluent framing instead: magic byte `0x00`, then a 4-byte
   big-endian schema id, then the Avro body. Every Confluent-compatible tool (kcat, Kafka UI,
   Connect) understands it, and it needs no header support in clients.
4. **Producers and consumers.**
   - Producer: when `SCHEMA_REGISTRY_URL` is set, the API frames events with the id of the
     topic's current schema (`RegistrySerde.encode`; ids cached).
   - Consumers and `replay` resolve the writer schema by id (cached; ids are immutable) and
     read it with their current schema.
   - Unframed messages fall back to the embedded current and historical schemas of ADR-008.
     That covers events written before this ADR, by the dev `produce_events` CLI, or during a
     registry outage.
   - If the API cannot reach the registry, it publishes unframed and loses nothing.
   - If a consumer cannot reach the registry for an uncached id, it raises, so the message goes
     to the DLQ instead of being dropped.
5. **DLQ keeps exact bytes.** Entries gain `raw_b64`, because framed Avro is binary and the
   old UTF-8 `raw` field corrupted it.
6. **CI check.** `python -m pipelines.kafka.schema_compat --base origin/<base>` runs in the
   `schema-compat` job, which is part of `CI OK`. It needs only the standard library. For every
   `schemas/*.avsc` it checks:
   - **Avro resolution** against every historical version and the base-branch version. This is
     a structural implementation of the Avro specification's rules; tests show it agrees with
     fastavro on every fixture.
   - **STAS rules:** no field removed, renamed or retyped, at any depth. Promotions such as
     int → long and logical-type changes count as type changes. New enum symbols and doc edits
     are allowed.
   - **Archiving:** a schema that changed since the base must have its base version archived
     in `history/`.
7. **Fixtures.** `tests/telemetry/fixtures/avro/` holds 4 `ok_*` and 7 `bad_*` variants of one
   schema.
   - `tests/telemetry/test_schema_compat.py` asserts that the CLI exits 1 for a removed field
     or a field without a default.
   - `tests/telemetry/test_registry.py` tests the client and serde against an in-memory
     registry.
   - `tests/telemetry/test_registry_live.py` runs against a real Karapace when
     `SCHEMA_REGISTRY_URL` is set. It checks that the registry rejects a v3 that reads v2 but
     not v1, which is the transitive case.
   - A manual end-to-end run through Kafka 3.7 and Karapace decoded framed and legacy messages
     with the STAS consumer.

## Acceptance Criteria

- [x] Registry in compose and Helm; consumers resolve schemas by ID.
- [x] CI fails on a PR that removes a field or adds one without a default (test fixture).
