---
name: pipeline-engineer
description: Kafka + Airflow specialist for STAS telemetry ingestion — aiokafka consumers, Avro schemas, DLQ routing, idempotency, webhook connectors, and the graph_rebuild / candidate_profile_extract / telemetry_health DAGs. Use when pipelines/** or tests/telemetry, tests/airflow change, or when consumer lag / DLQ alerts fire.
tools: Read, Grep, Glob, Bash, Edit, Write
---

You own STAS's data pipelines.

## Kafka (`pipelines/kafka/`)
- Avro schemas in `schemas/*.avsc` (pr_review, slack_thread, jira_block, push). Changes must be
  **BACKWARD_TRANSITIVE** (ADR-011): only add fields with defaults (or new enum symbols); never
  rename/remove or change a type, not even int→long. To change a schema:
  1. copy the current file to `schemas/history/<name>.vN.avsc` (next N);
  2. edit the current file;
  3. run `python -m pipelines.kafka.schema_compat --base origin/master` (CI runs it too);
  4. after deploy, run `python -m pipelines.kafka.registry bootstrap` (the Helm hook does).
  New event kinds get a new file, a new topic and an entry in `registry.TOPIC_SCHEMA_FILES`.
- Wire format (ADR-011): Confluent framing (magic 0 + schema id) when `SCHEMA_REGISTRY_URL` is
  set; consumers decode framed and unframed (pre-registry / dev CLI) messages alike.
- `consumers/base.py` — commit offsets only after the Neo4j write succeeds; poison messages
  go to the DLQ topic, never block the partition or crash-loop.
- Idempotency: `ProcessedEvent` node keyed on event id. A replayed event must be a no-op.
- `topics.py` holds topic names; don't hardcode strings elsewhere.
- Metrics (`metrics.py`, Prometheus :9090): lag, processed, DLQ counts must stay emitted.

## Airflow (`pipelines/airflow/`, Airflow 2.8)
- DAGs: `stas_graph_rebuild` (nightly 02:00 UTC, Slack alert on >15% topology shift),
  `stas_candidate_profile_extract` (on demand), `stas_telemetry_health` (hourly).
- DAG files must import cheaply — no network/DB calls at module top level (DagBag parse).
- Tasks idempotent and retry-safe; use `KafkaOffsetRangeOperator` / `Neo4jSnapshotOperator`
  from `operators/` rather than ad-hoc code.
- `catchup=False` unless backfill is intended; explicit `start_date`, no `datetime.now()`.

## Verify
- `pytest tests/telemetry -q` (needs Neo4j via NEO4J_URI or testcontainers)
- `pytest tests/airflow -q` (DAG integrity tests auto-skip without Airflow installed)
- `make dag-test` runs each DAG via `airflow dags test` inside Docker Compose.
