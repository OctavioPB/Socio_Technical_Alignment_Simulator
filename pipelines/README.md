# `pipelines/` — telemetry ingestion (Kafka) and batch jobs (Airflow)

## Kafka (`pipelines/kafka/`)

Webhooks (`apps/api/routers/telemetry.py`) publish Avro events. Consumers turn them into
`:Interaction` records in Neo4j.

| Topic | Source | Consumer |
|---|---|---|
| `stas.github.pr.reviewed` | GitHub PR review | `consumers/pr_review.py` → `REVIEWS_PR_OF` |
| `stas.slack.thread.resolved` | Slack thread | `consumers/slack_thread.py` → `RESOLVES_DOUBT_FOR` |
| `stas.jira.ticket.blocked` | Jira block | `consumers/jira_block.py` → `BLOCKS_TICKET_OF` (a dependency, not an affinity tie) |
| `stas.github.push` | GitHub push | `consumers/push.py` → `:Contribution` (truck factor, congruence) |

Every consumer group has a DLQ (`stas.dlq.<group>`), and consumers are idempotent (see
`consumers/base.py`).

| Module | Role |
|---|---|
| `interactions.py` | `record_interaction`: appends to the log and updates the projection. **Never write `r.weight` directly** (ADR-008). |
| `replay.py` | `python -m pipelines.kafka.replay [--rebuild-only]`: rebuild the projection from the log |
| `registry.py`, `serialization.py` | Schema Registry client and Avro serde (Confluent wire format) |
| `schema_compat.py` | `python -m pipelines.kafka.schema_compat --base origin/master`: compatibility check run in CI |
| `schemas/` | Avro schemas; `history/` keeps every previous version |
| `produce_events.py` | Synthetic events for local development (`make kafka-events`) |
| `consumer_main.py` | Entry point of the `telemetry` service |

Schemas are **BACKWARD_TRANSITIVE** (ADR-011): give new fields a default, and never remove,
rename or retype a field.

## Airflow (`pipelines/airflow/`)

| DAG | Schedule (UTC) | Purpose |
|---|---|---|
| `stas_graph_rebuild` | daily 02:00 | Edge-weight check, centrality snapshot, topology alert |
| `stas_candidate_profile_extract` | on demand | Candidate extraction for one candidate or a `candidates` list, through the Claude Message Batches API (ADR-013) |
| `stas_telemetry_health` | hourly | Consumer lag and DLQ health |
| `stas_hire_cohort` | Mondays 03:00 | New-hire ramp-up observations (ADR-008) |
| `stas_validation` | 1st of month 05:00 | Predictive-validation backtest (ADR-019) |

Operators (`operators/`) are mounted as Airflow plugins. They must not define `_log`, which
would shadow `LoggingMixin._log`. Add a new DAG to the expected set in
`tests/airflow/test_operators.py`. To run the Airflow tests in the Airflow image, see
[docs/development.md](../docs/development.md#3-tests).
