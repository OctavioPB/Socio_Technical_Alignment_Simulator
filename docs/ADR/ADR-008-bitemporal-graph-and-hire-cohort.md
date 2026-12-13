# ADR-008 — Bitemporal Collaboration Edges, Event-Sourced Graph and New-Hire Cohort Tracking

**Date:** 2026-12-12  
**Status:** Accepted (implemented 2026-12-12)  
**Deciders:** Engineering Lead, Data Engineering Lead  
**Workstream:** WS2 — Temporal Graph Data (start immediately: it unblocks WS3, WS4 and WS5)  
**Related:** ADR-001 (Neo4j Community)

---

## Context

Collaboration relationships in Neo4j hold a single accumulated `weight`. There is no record of
*when* interactions happened. That blocks most of the roadmap in [research.md](../research/research.md):

- **Validation (ADR-019):** a backtest needs the graph "as it was" before each past hire, and the
  new hire's edges after it.
- **Decay and multiplex (ADR-009):** time-decayed weights need event timestamps.
- **Uncertainty (ADR-007):** the Gamma-Poisson posterior needs raw counts and the observation
  window T.
- **Calibration:** calibrating time-to-value needs the observed ramp-up of real hires.

Nightly snapshots (`Neo4jSnapshotOperator`) are pruned after 30 days, so history is lost.

Neo4j's native change data capture requires Enterprise, which ADR-001 ruled out. The Kafka topics,
whose consumers are already idempotent via `ProcessedEvent`, are a complete event log.

**STAS does not currently record hire dates or post-hire edges.** That is the scarcest
input for every learned or validated component, and it cannot be recovered retroactively.

## Decision

1. **Event log as source of truth.** Kafka topics (retention extended, or tiered to object
   storage) plus an append-only `:Interaction {event_id, type, source, target, ts, attrs}`
   projection. Neo4j aggregates become a **rebuildable projection** of the events.
2. **Bitemporal relationship properties** on every collaboration relationship:
   `valid_from`, `valid_to` (business time) and `recorded_at` (system time), plus `count` and
   `window_days`. An "as-of T" query becomes
   `WHERE r.valid_from <= $t AND (r.valid_to IS NULL OR r.valid_to > $t)`.
   This follows Neo4j's documented versioning pattern. Added via a new numbered migration.
3. **Immutable snapshots.** `Neo4jSnapshotOperator` also writes the snapshot's edge list to
   Parquet (`snapshots/{team_id}/{snapshot_id}.parquet`) with a content hash. Parquet snapshots
   are kept for 24 months (subject to the retention rules of ADR-016). The 30-day pruning only
   applies to in-graph snapshots.
4. **New-hire cohort tracking.**
   - `(:Engineer)` gains `hired_at` and `left_at` (from an HRIS import or a manual admin form).
   - A `stas_hire_cohort` Airflow DAG records, for each engineer hired in the last 365 days,
     weekly edge counts and weighted closeness at +30, +60, +90, +180 and +365 days.
   - If the hire was simulated before joining, the record links to the `SimulationResult`
     (`run_id`) that predicted them.
5. **GraphSnapshot keeps edge types.** `apps/api/models/graph_models.py::GraphSnapshot` and
   `simulation/models.py` keep `relationship`, `count`, `first_ts` and `last_ts` per edge instead
   of a pre-summed weight. Summing moves into the engine (ADR-009).
6. **Push events keep file paths.** `PrReviewEvent` and a new `PushEvent` carry `files_changed`
   (paths only, no content), needed by the truck factor and socio-technical congruence of
   ADR-010. The Avro change is backward compatible (enforced by ADR-011).

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Neo4j Enterprise CDC | Licence cost; Kafka is already the log |
| Separate temporal DB (TimescaleDB) for events | Another datastore to run; Neo4j + Parquet suffice at ≤ thousands of nodes |
| Keep only snapshots, add no event properties | Snapshots are coarse (nightly) and pruned; they can't answer "edges in the first 90 days" |
| Memgraph / Kùzu | No gain at this scale; Kùzu's repository was archived in Oct 2025 |

## Consequences

- Graph size grows with history; queries must filter by time window. Indexes go on `valid_from`
  and `valid_to` (relationship property indexes, Neo4j 5).
- Consumers write `count` increments plus timestamps instead of bumping `weight`.
- A one-off backfill rebuilds from retained Kafka offsets; earlier history is lost.
- The hire cohort is personal data about employees and falls under ADR-016 (pseudonymisation,
  retention) and ADR-017 (worker information duties).

## Implementation Notes

1. **Event log.** Each consumed event becomes an `:Interaction:ProcessedEvent` node
   (`pipelines/kafka/interactions.py`): `id` = event id, `ts` (business time),
   `recorded_at` (system time), `org_id`, `type`, `source_id`, `target_id`, `hours`, `attrs`.
   The log write and the aggregate update run in one write transaction, so the dedupe check
   and the update cannot diverge. This also fixed a bug: consumers counted redelivered events
   twice. Event ids are deterministic (`github:review:{id}`, `github:commit:{repo}:{sha}`).
2. **Projection invariant.** `r.count = r.baseline_count + #interactions`, and
   `r.weight = r.count`. Updates are commutative (count + 1, min/max of timestamps, sum of
   hours), so any order of the same events gives the same graph.
   `python -m pipelines.kafka.replay` re-reads the topics from offset 0;
   `--rebuild-only` recomputes every aggregate from the Neo4j log (`rebuild_aggregates`).
   Both are covered by tests (live == replay == rebuild, order independence).
3. **Baseline.** History from before this ADR cannot be split into events. Migration
   `003_bitemporal_edges.cypher` turns each existing weight into `baseline_count`
   (`origin: 'legacy'`); seeders write `origin: 'seed'`. *Deviation:* the baseline has no
   timestamps. It appears in as-of queries only without `window_days`, and `known_at` does
   not filter it.
4. **Bitemporal fields.** Relationships carry `valid_from` (first event), `valid_to` (set when
   an engineer leaves, cleared on rehire), `recorded_at`, `count`, `first_event_at`,
   `last_event_at`, `total_hours`. *Deviation:* `window_days` is a query parameter, not a
   stored property. Aggregates stay all-time, and windows are computed from the log.
5. **As-of reads.** `GraphService.get_snapshot(team_id, as_of, window_days, known_at)` and
   `GET /graph/teams/{id}?as_of=&window_days=&known_at=`. Membership comes from
   `hired_at`/`left_at` (unknown dates count as always employed). Edges come from the log
   (`ts <= as_of`, `recorded_at <= known_at`), plus the baseline. The current view hides
   departed engineers. *Deviation:* team moves are not versioned; an engineer is in their
   current team at every date.
6. **Employment.** `PUT /admin/engineers/{id}/employment` (admin, audited) sets `hired_at`,
   `left_at` and `predicted_result_id`. An HRIS import is left to ADR-016/017.
7. **Push events and file paths.** New topic `stas.github.push` (`PushEvent`, one per commit,
   paths only) and `:Contribution` nodes. `PrReviewEvent.files_changed` was added with
   default `[]`. *Deviation:* review files stay empty until ADR-010 fetches them from the
   GitHub API (the review webhook does not include them).
8. **Avro evolution.** Earlier writer schemas live in `schemas/history/*.vN.avsc`.
   `deserialize` tries the current schema, then each historical writer resolved to the current
   reader, and requires the bytes to be consumed exactly. Since ADR-011 it is the fallback for unframed messages; framed ones are resolved by
   registry schema id. `tests/telemetry/test_avro_compat.py` checks that every new field has a
   default.
9. **Parquet snapshots.** `Neo4jSnapshotOperator` writes
   `{STAS_SNAPSHOT_DIR}/{team_id}/{snapshot_id}.parquet` atomically, with a `sha256:` hash of
   the canonical content (independent of row order and of int/float encoding) in the file
   metadata and on the `:GraphSnapshot` node. Files are pruned after 730 days by the capture
   time stored in the file, not by mtime. Compose mounts the `airflow-snapshots` volume;
   the Airflow image already ships pyarrow.
10. **Hire cohort.** `stas_hire_cohort` (Mondays 03:00 UTC) runs `HireCohortOperator`
    (`pipelines/airflow/operators/hire_cohort.py`). For every hire of the last 365 + 14 days it
    MERGEs `(:HireCohort)-[:OBSERVED_AT]->(:HireCohortObservation)` with the weekly interaction
    counts (52 weeks) and, at +30/+60/+90/+180/+365 days, the weighted closeness of the hire
    in the team graph as of that date. The milestone graph uses the log only (baselines have
    no dates). It first used a trailing 90-day window; since ADR-009 it uses decayed affinity
    strengths (τ 90 d, blocks excluded), so veterans' years of history do not dwarf a new
    hire's weeks. `predicted_result_id` is copied from the engineer, joining
    prediction and outcome. The metric is a self-contained copy of the ADR-006 / Wasserman-Faust
    closeness (the Airflow image has no `simulation` package);
    `tests/airflow/test_hire_cohort.py` checks it equals `simulation.metrics` on 75 random
    graphs.
11. **Airflow fix found while validating.** All three operators defined a `_log` helper. This
    shadowed `LoggingMixin._log`, so every operator task failed inside Airflow with
    `KeyError: '_log'` (unit tests run without Airflow and missed it). The helper was renamed
    `_info`.

## Acceptance Criteria

- [x] Migration `003_bitemporal_edges.cypher`, with an idempotent backfill (applied twice
      without error).
- [x] `GraphService.get_snapshot(team_id, as_of=datetime)` returns the graph valid at `as_of`
      (`tests/graph/test_temporal_snapshot.py`).
- [x] Replaying the topics from offset 0 into an empty DB reproduces the live aggregates
      exactly (`tests/telemetry/test_interaction_log.py`).
- [x] `stas_hire_cohort` passes `airflow dags test` (apache/airflow:2.8.0-python3.11 against
      Neo4j 5.19); Parquet snapshots carry a content hash that `verify_parquet_snapshot` checks.
