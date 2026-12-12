# ADR-011 — Schema Registry with BACKWARD_TRANSITIVE Compatibility for Telemetry Events

**Date:** 2026-12-12  
**Status:** Proposed  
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

## Acceptance Criteria

- [ ] Registry in compose and Helm; consumers resolve schemas by ID.
- [ ] CI fails on a PR that removes a field or adds one without a default (test fixture).
