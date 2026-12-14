# STAS Operations Runbook

**Last updated:** 2026-12-12 | **Version:** 0.4.0

This runbook covers the top 8 failure scenarios for the Socio-Technical Alignment Simulator in production. For each scenario: symptoms, diagnosis, immediate remediation, and root-cause fix.

---

## 1. Simulation Timeouts / p99 > 10s

### Symptoms
- Grafana: `stas_simulation_duration_seconds p99 > 10`
- Frontend shows "Extraction failed" after ~15s
- API logs: `asyncio.TimeoutError` or 504 from ingress

### Diagnosis
```bash
# Check CPU saturation on API pods
kubectl top pods -n stas -l app=stas-api

# Check HPA state
kubectl get hpa stas-api -n stas

# Check simulation duration histogram
# PromQL: histogram_quantile(0.99, rate(stas_simulation_duration_seconds_bucket[5m]))
```

### Immediate Remediation
```bash
# Queue mode (ADR-014): simulations run on workers. Check the queue first.
# PromQL: max(stas_simulation_queue_depth)  — jobs waiting
#         rate(stas_simulation_job_failures_total[5m])
kubectl get deploy stas-worker -n stas
kubectl scale deployment stas-worker -n stas --replicas=6   # a growing queue: add workers
kubectl logs -n stas -l app=stas-worker --tail=100            # failures: see the job error

# Jobs whose worker died are re-queued after 120 s without a heartbeat (3 attempts max).
# A 504 "still queued after 300 s" means no worker took the job: workers down or saturated.

# Inline mode: scale up API replicas manually
kubectl scale deployment stas-api -n stas --replicas=6

# If Neo4j is the bottleneck: check query times
kubectl exec -n stas neo4j-0 -- cypher-shell -u neo4j -p "$NEO4J_PASSWORD" \
  "CALL dbms.listQueries() YIELD elapsedTimeMillis, query ORDER BY elapsedTimeMillis DESC LIMIT 5"
```

### Root Cause Fix
- If CPU bound: increase HPA `maxReplicas` or pod CPU limit in `k8s/api/deployment.yaml`
- If Neo4j query bound: run `EXPLAIN` on the slow query, add missing index
- If iteration count: enforce `n_iterations ≤ 1000` for sync endpoint (already guarded at `_SYNC_ITER_LIMIT`)

---

## 2. Kafka Consumer Lag Spike

### Symptoms
- Grafana: `stas_kafka_consumer_lag_seconds` rising
- Graph not reflecting recent GitHub/Slack/Jira activity
- Telemetry service logs: `CommitFailedError` or consumer group rebalancing

### Diagnosis
```bash
# Check consumer group lag
kubectl exec -n stas kafka-0 -- kafka-consumer-groups.sh \
  --bootstrap-server localhost:9092 \
  --describe --group stas-telemetry-consumer

# Check telemetry pod status
kubectl get pods -n stas -l app=telemetry
kubectl logs -n stas -l app=telemetry --tail=50
```

### Immediate Remediation
```bash
# Restart telemetry consumer to clear rebalance deadlock
kubectl rollout restart deployment/stas-telemetry -n stas

# If DLQ is filling up:
kubectl exec -n stas kafka-0 -- kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 \
  --topic stas.dlq.telemetry-consumer \
  --from-beginning --max-messages 20
```

### Root Cause Fix
- Dead-letter messages: inspect payload, fix schema mismatch, replay via `make kafka-events`
- Consumer too slow: increase `fetch.max.bytes`, add consumer replicas

---

## 3. Neo4j Connectivity Loss

### Symptoms
- API health endpoint: `{"kafka": "connected"}` but `500` on graph routes
- API logs: `ServiceUnavailable: Unable to retrieve routing information`

### Diagnosis
```bash
# Check Neo4j pod
kubectl get pods -n stas -l app=neo4j
kubectl logs -n stas neo4j-0 --tail=50

# Test Bolt connectivity from API pod
kubectl exec -n stas deploy/stas-api -- \
  python -c "import neo4j; d=neo4j.GraphDatabase.driver('bolt://neo4j:7687'); d.verify_connectivity(); print('OK')"
```

### Immediate Remediation
```bash
# Restart Neo4j (StatefulSet — preserves volume)
kubectl rollout restart statefulset/neo4j -n stas

# If volume is full:
kubectl exec -n stas neo4j-0 -- df -h /data
# Expand PVC size in neo4j/statefulset.yaml and apply
```

### Root Cause Fix
- OOM kill: increase `NEO4J_dbms_memory_heap_max__size` and pod memory limit
- Disk full: expand PVC or prune old snapshots via graph migration

---

## 4. Redis Unavailability (Cache Miss Cascade)

### Symptoms
- API logs: `Redis unavailable — simulation results will not be cached`
- Repeated NLP extractions hitting Claude API (cost spike)
- Rate limiting not enforced (in-memory fallback active)

### Diagnosis
```bash
kubectl get pods -n stas -l app=redis
kubectl logs -n stas -l app=redis --tail=30

# Test Redis connectivity
kubectl exec -n stas deploy/stas-api -- \
  python -c "import redis; r=redis.Redis.from_url('redis://redis:6379'); print(r.ping())"
```

### Immediate Remediation
```bash
# Restart Redis (data is on PVC — no data loss)
kubectl rollout restart deployment/redis -n stas
```

### Root Cause Fix
- OOM: increase Redis memory limit; tune `maxmemory-policy allkeys-lru`
- PVC full: check data volume, reduce TTLs (`_CACHE_TTL`, `_CANDIDATE_TTL`, `_REPORT_TTL`)

---

## 5. NLP Extraction Failures (Claude API)

### Symptoms
- Frontend: "Extraction failed. Try again." after 30s
- `POST /candidates/extract` status:
  - **422** with `detail.reason`: the model refused (`detail.category` set), its answer was cut
    off, or it failed validation. Not an outage; nothing to retry blindly;
  - **503** "configured NLP model is unavailable": `NLP_MODEL_ID` is retired or wrong. The weekly
    `model-liveness` job in `security.yml` should have caught it first;
  - **429** / **502**: Claude rate limit / upstream API error.
- API logs: `anthropic.APIError` or `anthropic.RateLimitError`
- Grafana: `stas_nlp_extraction_latency_seconds p99` spiking

### Diagnosis
```bash
# Check NLP extraction errors
kubectl logs -n stas deploy/stas-api --tail=100 | grep "nlp_agent\|anthropic"

# Check rate limit headers from Anthropic (visible in DEBUG log mode)
kubectl set env deployment/stas-api -n stas LOG_LEVEL=DEBUG
kubectl rollout restart deployment/stas-api -n stas
# ... observe logs ...
kubectl set env deployment/stas-api -n stas LOG_LEVEL=INFO
```

### Immediate Remediation
- If `RateLimitError`: wait for Anthropic rate limit window (usually 60s). The semaphore(5) prevents thundering herd.
- If `APIError`: check [Anthropic status page](https://status.anthropic.com). No action needed — requests will fail gracefully with user-facing error.
- If the model is unavailable (503 above): set `NLP_MODEL_ID` to a current model, update
  CLAUDE.md in the same PR, and redeploy (ADR-013). Cached profiles are keyed by model, so the
  next extraction of each candidate re-runs on the new model.
- To re-extract many candidates cheaply, trigger `stas_candidate_profile_extract` with
  `{"candidates": [{"candidate_id": "...", "github_url": "..."}, ...]}`: it uses the Batches API.
- Cache check: the API logs `Claude usage: ... cache_read=N`. `cache_read=0` on every call means
  something in the system prompt changed per request.

### Root Cause Fix
- Persistent rate limits: reduce semaphore from 5 → 2 (`_SEMAPHORE = asyncio.Semaphore(2)` in `nlp_agent.py`)
- High latency: check `_README_CHAR_LIMIT` and `_FILE_CHAR_LIMIT` — reduce if GitHub content is too large

---

## 6. Authentication and Tenant Data (ADR-005)

### Symptoms
- The API pod crash-loops with `AuthConfigurationError: CLERK_JWKS_URL is empty while ENVIRONMENT=production`
- Every request returns 401, or 503 `Auth service unavailable`
- After upgrading, a team disappears from the UI (404 / empty team list)

### Diagnosis
```bash
# Is the JWKS URL configured, and reachable from the pod?
kubectl exec -n stas deploy/stas-api -- printenv CLERK_JWKS_URL
kubectl exec -n stas deploy/stas-api -- python -c "import httpx,os;print(httpx.get(os.environ['CLERK_JWKS_URL']).status_code)"

# Which tenant owns the team's nodes? (nodes without org_id are invisible to everyone)
# Cypher: MATCH (e:Engineer {team: $team}) RETURN e.org_id, count(*)
```

### Immediate Remediation
- **Crash-loop:** set `CLERK_JWKS_URL` in the `stas-secrets` secret. The dev bypass is never
  allowed in production.
- **503 from auth:** this is a Clerk JWKS outage. Keys are cached for 1 h, so only pods that
  started during the outage are affected. Restart them once Clerk recovers.
- **401 with `Token was issued for another application`:** add the web origin to
  `CLERK_AUTHORIZED_PARTIES`.
- **Missing teams after the ADR-005 upgrade:** data written before migration 002 has no
  `org_id`. Assign it to the owning Clerk organization (dev: tenant `dev-org`, or simply
  re-run `POST /admin/seed` / `make graph-seed`):
  ```cypher
  MATCH (e:Engineer) WHERE e.org_id IS NULL AND e.team IN $teams
  SET e.org_id = $org_id
  ```

### Roles
| Clerk organization role | STAS role | Can |
|---|---|---|
| `org:admin` | admin | everything, incl. `/admin/*` (with `X-Confirm-Destructive`) |
| `org:recruiter` (custom role) | recruiter | run simulations, extract candidates, attrition what-ifs |
| any other (`org:member`, …) | viewer | read teams, results, risk |
| no organization | `AUTH_PERSONAL_ROLE` (default viewer) | in their own personal tenant |

Destructive admin actions are logged on the `stas.audit` logger (actor, tenant, target, counts).

---

## 7. Graph Aggregates Wrong or Missing History (ADR-008)

### Symptoms
- A relationship's `weight` disagrees with the interactions behind it, or a team graph changed
  after a consumer bug, a partial restore or a manual edit.
- `GET /graph/teams/{id}?as_of=…` returns fewer edges than expected.
- `stas_hire_cohort` records no hires.

### Diagnosis
- The `:Interaction` log is the source of truth; relationships are a projection of it.
  Invariant: `r.count = r.baseline_count + #interactions` and `r.weight = r.count`.
  ```cypher
  MATCH (s:Engineer)-[r:REVIEWS_PR_OF]->(t:Engineer)
  OPTIONAL MATCH (i:Interaction {org_id: s.org_id, type: 'REVIEWS_PR_OF',
                                 source_id: s.id, target_id: t.id})
  WITH r, count(i) AS n
  WHERE r.count <> coalesce(r.baseline_count, 0) + n OR r.weight <> r.count
  RETURN count(r) AS broken
  ```
- `baseline_count` holds history from before ADR-008 (`origin: 'legacy'`) or seed data
  (`origin: 'seed'`). It has no timestamps: as-of queries only see it when there is no
  `window_days`, and `known_at` does not filter it.
- No cohort records: check that engineers have `hired_at`
  (`PUT /admin/engineers/{id}/employment`), and that hires are less than 379 days old.

### Immediate Remediation
- Recompute every aggregate from the Neo4j log (fast, no Kafka needed):
  `python -m pipelines.kafka.replay --rebuild-only`
- If the log itself is incomplete, replay the Kafka topics from offset 0 into the log
  (idempotent: duplicates are skipped by `event_id`): `python -m pipelines.kafka.replay`.
  Only offsets still retained by Kafka can be replayed.

### Root Cause Fix
- Migrations must run in order: `002_tenant_scoping` before `003_bitemporal_edges` (the 003
  backfill turns every existing weight into a `legacy` baseline; it is idempotent).
- Never write `r.weight` directly: consumers go through `record_interaction`, seeders set
  `baseline_count`.
- Parquet snapshots (`$STAS_SNAPSHOT_DIR/{team_id}/{snapshot_id}.parquet`, Airflow volume
  `airflow-snapshots`, kept 24 months) restore any past graph. Check one with
  `verify_parquet_snapshot(path)` from `pipelines/airflow/operators/neo4j_snapshot.py` before
  relying on it; a `False` means the file no longer matches the hash written at capture time.

---

## 8. Schema Registry / Avro Decoding Failures (ADR-011)

### Symptoms
- DLQ growth with `ValueError: message does not match the current or any historical schema
  version`, or `SchemaRegistryError` in consumer logs.
- API logs `Schema registry unavailable — publishing <topic> unframed`.
- A deploy's `schema-registry-bootstrap` Job fails with HTTP 409.

### Diagnosis
- `curl $SCHEMA_REGISTRY_URL/subjects` — registry up? Expected subjects: `<topic>-value` for the
  four telemetry topics.
- `curl $SCHEMA_REGISTRY_URL/config/<subject>` must say `BACKWARD_TRANSITIVE`.
- A 409 on bootstrap means a schema change that CI should have rejected: run
  `python -m pipelines.kafka.schema_compat --base <last released tag>`.
- DLQ entries carry `raw_b64` (exact bytes). Byte 0 = `0x00` plus a 4-byte id is a framed
  message; look the id up with `curl $SCHEMA_REGISTRY_URL/schemas/ids/<id>`.

### Immediate Remediation
- Registry down: consumers fail only on framed messages whose schema id they have not cached.
  Those go to the DLQ and can be re-driven once the registry is back. The API keeps publishing
  with embedded schemas, which every consumer can decode.
- Registry state lost (for example, the `_schemas` topic was deleted): run
  `python -m pipelines.kafka.registry bootstrap`. It re-registers every version in
  `schemas/history/` and the current one. Ids may change; framed messages written with the old
  ids then fail. Restore the `_schemas` topic from backup rather than re-bootstrapping when
  framed data must stay readable.

### Root Cause Fix
- Never edit a schema without first archiving it in `schemas/history/`, and keep the
  `schema-compat` CI check required.
- Keep `_schemas` with replication ≥ 3 in production (`schemaRegistry.replicationFactor`).

---

## 9. Validation Backtest Failing (ADR-019)

### Symptoms
- The monthly `stas_validation` DAG run is red (it does not retry).
- `GET /admin/validation/latest` returns 404 or an old report.

### Diagnosis
- `LeakageError` in the task log: a fold has evidence dated at or after the hire date, undated
  evidence, or the hire already in the as-of graph. Typical causes are a wrong `hired_at` in the
  HRIS import, or interactions imported with a missing or zero `ts`.
- "no tenant has mature hires": nobody was hired more than 90 days ago with a hire-cohort
  record. Check that `stas_hire_cohort` runs.
- `ModuleNotFoundError: simulation` / `scipy`: the Airflow container lacks the read-only mounts
  under `/opt/airflow/stas`, or `_PIP_ADDITIONAL_REQUIREMENTS` is incomplete (see `docker-compose.yml`).

### Immediate Remediation
- Do **not** skip or relax the leakage check. Fix the offending dates (an HRIS correction, or
  `python -m pipelines.kafka.replay --rebuild-only` after correcting interactions), then rerun:
  `cd /opt/airflow/stas && python -m validation.run --org <org_id> --store --out /opt/airflow/snapshots/validation`.
- If the release gate (`TestGate`) fails in CI after an engine change, the engine got worse on the
  synthetic backtest. Fix the engine, or regenerate the baseline (`python -m validation.baseline`)
  only with a written justification in the same PR.

## Useful Commands

```bash
# View all STAS pods
kubectl get pods -n stas

# Live logs from all API replicas
kubectl logs -n stas -l app=stas-api -f --max-log-requests 8

# Force a graph rebuild (triggers Airflow DAG via API)
curl -X POST https://api.stas.io/graph/rebuild \
  -H "Authorization: Bearer $TOKEN"

# Run PII audit against production logs
kubectl cp stas-api-<pod>:/var/log/stas /tmp/stas-logs -n stas
python scripts/pii_audit.py --log-dir /tmp/stas-logs --fail-on-match

# Run k6 load test against staging
k6 run --env BASE_URL=https://api.staging.stas.io tests/load/sim_load_test.js
```
