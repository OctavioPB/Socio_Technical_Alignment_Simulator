// Migration 003 — Event-sourced, bitemporal collaboration edges (ADR-008)
// Idempotent: guards and WHERE clauses make every statement safe to re-run.
//
// Model (see pipelines/kafka/interactions.py):
//   (:Interaction:ProcessedEvent {event_id, type, source_id, target_id,
//                                 ts, recorded_at, org_id, ...})   append-only log
//   (:Engineer)-[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF]->(:Engineer)
//       projection: r.count = r.baseline_count + number of logged interactions
//       bitemporal: r.valid_from, r.valid_to (business time), r.recorded_at (system)
//   (:Contribution {event_id, author_id, repo, commit_sha, files_changed, ts})
//   (:Engineer {hired_at, left_at})                                  hire cohort
//
// Ordering note: no statement may contain a semicolon inside a comment, because
// the runner splits on semicolons.

// ── Log integrity ──────────────────────────────────────────────────────────────
CREATE CONSTRAINT interaction_event_id_unique IF NOT EXISTS
FOR (i:Interaction) REQUIRE i.event_id IS UNIQUE;

CREATE CONSTRAINT contribution_event_id_unique IF NOT EXISTS
FOR (c:Contribution) REQUIRE c.event_id IS UNIQUE;

CREATE INDEX processed_event_id_idx IF NOT EXISTS
FOR (p:ProcessedEvent) ON (p.id);

// ── As-of queries ──────────────────────────────────────────────────────────────
CREATE INDEX interaction_type_ts_idx IF NOT EXISTS
FOR (i:Interaction) ON (i.type, i.ts);

CREATE INDEX interaction_source_idx IF NOT EXISTS
FOR (i:Interaction) ON (i.source_id);

CREATE INDEX interaction_target_idx IF NOT EXISTS
FOR (i:Interaction) ON (i.target_id);

CREATE INDEX interaction_org_idx IF NOT EXISTS
FOR (i:Interaction) ON (i.org_id);

CREATE INDEX contribution_author_ts_idx IF NOT EXISTS
FOR (c:Contribution) ON (c.author_id, c.ts);

CREATE INDEX engineer_hired_at_idx IF NOT EXISTS
FOR (e:Engineer) ON (e.hired_at);

// Hire cohort (stas_hire_cohort DAG): one record per hire, one observation per milestone
CREATE CONSTRAINT hire_cohort_unique IF NOT EXISTS
FOR (c:HireCohort) REQUIRE (c.org_id, c.engineer_id) IS UNIQUE;

CREATE CONSTRAINT hire_cohort_observation_unique IF NOT EXISTS
FOR (o:HireCohortObservation) REQUIRE (o.org_id, o.engineer_id, o.milestone_days) IS UNIQUE;

CREATE INDEX reviews_valid_idx IF NOT EXISTS
FOR ()-[r:REVIEWS_PR_OF]-() ON (r.valid_from, r.valid_to);

CREATE INDEX resolves_valid_idx IF NOT EXISTS
FOR ()-[r:RESOLVES_DOUBT_FOR]-() ON (r.valid_from, r.valid_to);

CREATE INDEX blocks_valid_idx IF NOT EXISTS
FOR ()-[r:BLOCKS_TICKET_OF]-() ON (r.valid_from, r.valid_to);

CREATE INDEX pairs_valid_idx IF NOT EXISTS
FOR ()-[r:PAIR_PROGRAMS_WITH]-() ON (r.valid_from, r.valid_to);

// ── Backfill: move pre-ADR-008 history into the baseline ───────────────────────
// Relationships written before this migration have a summed weight but no log
// behind them. Their history becomes the baseline, which replay and rebuild keep.
// History before the log existed cannot be split by date: an as-of query sees
// the whole baseline from baseline_valid_from on.
MATCH (:Engineer)-[r:REVIEWS_PR_OF|RESOLVES_DOUBT_FOR|BLOCKS_TICKET_OF|PAIR_PROGRAMS_WITH]->(:Engineer)
WHERE r.baseline_count IS NULL
SET r.baseline_count = coalesce(r.count, r.weight, 0),
    r.count = coalesce(r.count, r.weight, 0),
    r.weight = coalesce(r.count, r.weight, 0),
    r.baseline_hours = r.total_hours,
    r.baseline_valid_from = coalesce(r.valid_from, r.first_event_at, datetime()),
    r.baseline_last_event_at = r.last_event_at,
    r.valid_from = coalesce(r.valid_from, r.first_event_at, datetime()),
    r.recorded_at = coalesce(r.recorded_at, datetime()),
    r.origin = coalesce(r.origin, 'legacy');
