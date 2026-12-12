# ADR-008 — Bitemporal Collaboration Edges, Event-Sourced Graph and New-Hire Cohort Tracking

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Engineering Lead  
**Workstream:** WS2 — Temporal Graph Data (start immediately: it unblocks WS3, WS4 and WS5)  
**Related:** ADR-001 (Neo4j Community)

---

## Context

Collaboration relationships in Neo4j hold a single accumulated `weight`. There is no record of
*when* interactions happened. That blocks most of the roadmap in [research.md](../../research.md):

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

## Acceptance Criteria

- [ ] Migration `00N_bitemporal_edges.cypher` plus an idempotent backfill script.
- [ ] `GraphService.get_snapshot(team_id, as_of=datetime)` returns the graph valid at `as_of`.
- [ ] Replaying a topic from offset 0 into an empty DB reproduces the live aggregates exactly
      (integration test).
- [ ] `stas_hire_cohort` DAG passes `airflow dags test`; Parquet snapshots carry a content hash.
