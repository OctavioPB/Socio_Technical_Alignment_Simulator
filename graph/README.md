# `graph/` — Neo4j schema and migrations

Neo4j 5.x Community with GDS (ADR-001). NetworkX computes metrics up to
`SIMULATION_GDS_THRESHOLD` nodes, and GDS takes over above that.

| Path | Contents |
|---|---|
| `schema/schema.cypher` | Current schema: constraints and indexes, for reference and manual setup |
| `migrations/NNN_<name>.cypher` | Ordered migrations: `001_initial_schema`, `002_tenant_scoping` (ADR-005), `003_bitemporal_edges` (ADR-008) |
| `migrations/runner.py` | `python -m graph.migrations.runner` (uses `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`) |

## Rules

- **The runner applies every file, every time, in filename order.** It does not record which
  migrations ran, so each statement must be idempotent: `IF NOT EXISTS`, `MERGE`, or updates
  guarded by `WHERE … IS NULL`.
- **Add a new numbered file; never edit an applied one.** Keep `schema/schema.cypher` in step.
- **Tenancy:** every node carries `org_id`, and queries filter on it (ADR-005).
- **Source of truth:** `:Interaction` nodes are the source of truth for collaboration edges
  (ADR-008). Relationship counts are a projection that `pipelines.kafka.replay` can rebuild.
- **Cypher is always parameterised.** Queries live in `apps/api/services/` (mostly
  `graph_service.py`). The one exception is the small `:ValidationReport` read in
  `routers/admin.py`.

## Main labels

`Engineer` (with `team` and `org_id` properties), `Candidate`, `Interaction` (event log),
`Contribution` (commits), `GraphSnapshot`, `HireCohort` / `HireCohortObservation`,
`ValidationReport`, `ProcessedEvent` (consumer idempotency).

Collaboration relationships between engineers, by layer (ADR-009):

| Relationship | Layer | Kind |
|---|---|---|
| `REVIEWS_PR_OF` | review | affinity |
| `RESOLVES_DOUBT_FOR` | help | affinity |
| `PAIR_PROGRAMS_WITH` | pair | affinity |
| `BLOCKS_TICKET_OF` | dependency | dependency, never an affinity tie |
| `SHARES_DOMAIN_WITH` | — | candidate ties projected from skill overlap |
