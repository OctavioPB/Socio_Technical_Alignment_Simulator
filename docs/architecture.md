# Architecture

This page shows how the pieces fit together. Each decision has an ADR in [ADR/](ADR/README.md);
the maths is in [math/closeness_centrality.tex](math/closeness_centrality.tex).

## System view

```
 GitHub · Slack · Jira
        │  webhooks (HMAC-verified)
        ▼
┌──────────────────────┐   Avro + Schema Registry (Karapace, ADR-011)
│ FastAPI  /telemetry  │──────────────────────────────┐
└──────────────────────┘                              ▼
                                            ┌───────────────────┐
                                            │ Kafka topics      │  stas.github.pr.reviewed
                                            │ (+ DLQ per group) │  stas.slack.thread.resolved
                                            └─────────┬─────────┘  stas.jira.ticket.blocked
                                                      │            stas.github.push
                                                      ▼
                                            ┌───────────────────┐
                                            │ telemetry service │  idempotent consumers
                                            │ record_interaction│  (pipelines/kafka)
                                            └─────────┬─────────┘
                                                      ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ Neo4j 5 (+ GDS)                                                              │
│  :Interaction log  ── source of truth (ADR-008), bitemporal (ts, recorded_at) │
│  relationship projection  r.count = r.baseline_count + #interactions         │
│  :Contribution (commits) · :HireCohort · :ValidationReport                   │
└───────────────┬──────────────────────────────────────────────────────────────┘
                │ GraphService.get_snapshot(team, as_of, window_days, known_at)
                ▼                  tenant-scoped by org_id (ADR-005)
┌──────────────────────────────────────────────────────────────────────────────┐
│ simulation/  (pure Python, no I/O)                                           │
│  multiplex.affinity_graph ── layers × coefficients × exp(−age/τ)  (ADR-009)   │
│  monte_carlo.SimulationEngine ── Gamma-Poisson edges, CRN compare  (ADR-007)  │
│  kernels (vectorised) ≡ metrics (NetworkX reference)               (ADR-006)  │
│  brokerage · robustness · truck_factor · congruence                (ADR-010)  │
└───────────────┬──────────────────────────────────────────────────────────────┘
                ▼
┌──────────────────────┐  REST + SSE   ┌──────────────────────────────┐
│ FastAPI routers      │◀─────────────▶│ Next.js 14 (apps/web)        │
│ graph · simulation · │               │ simulator · teams · risk ·   │
│ candidates · analysis│               │ attrition · admin · report   │
│ · admin              │               └──────────────────────────────┘
└──────┬───────────────┘
       │ Redis: results 24 h, profiles 7 d, shared reports 7 d (tenant-keyed)
       │ Claude API: candidate skill extraction (structured output)
```

## Request path: evaluating a candidate

1. **Profile.** `POST /candidates/extract` runs the NLP agent
   (`apps/api/services/nlp_agent.py`) on a GitHub repository and an optional transcript. It
   returns skills with evidence and a collaboration vector, cached in Redis.
2. **Snapshot.** `GraphService.get_snapshot` reads the team's projected edges, tenant-scoped
   and optionally as of a date. It attaches per-layer, decayed strengths and coordination
   requirements (congruence).
3. **Simulation.** `SimulationEngine.run` inserts the candidate. Ties come from skill overlap.
   The engine samples edge counts from Gamma-Poisson posteriors, turns strengths into lengths
   for path metrics, and computes the per-iteration metrics: closeness, Δbetweenness, silo
   risk, brokerage, Δmodularity, current flow and congruence coverage. It reports means,
   intervals and Monte Carlo standard errors. `compare` runs several candidates on the same
   random draws.
   The run executes in the API process (`SIMULATION_EXECUTOR=inline`) or on a worker that takes
   it from a Redis queue (`queue`, ADR-014). Each result carries a run manifest: input hashes,
   versions and requester. The manifest's input hash is the cache key and the result id.
4. **Delivery.** Results stream over SSE to the simulator. A shareable report gets a 7-day
   token.

## Batch path (Airflow)

| DAG | Schedule | What it does |
|---|---|---|
| `stas_graph_rebuild` | nightly 02:00 | Checks recently updated edges, takes an atomic centrality snapshot (Parquet), alerts on a > 15 % topology change. |
| `stas_candidate_profile_extract` | on demand | Candidate extraction through the Claude Message Batches API (ADR-013). |
| `stas_telemetry_health` | hourly | Consumer lag and DLQ checks. |
| `stas_hire_cohort` | Mondays 03:00 | Records each new hire's closeness at +30/60/90/180/365 days (ADR-008). |
| `stas_validation` | 1st of month 05:00 | Backtests the engine against past hires and stores a report (ADR-019). |

## Validation loop

```
 hire cohort (observed outcomes) ──┐
                                   ▼
 as-of snapshot (evidence < t0) ─▶ backtest ─▶ report (JSON/MD) ─▶ model card
                                   │              │
                     leakage check ┘              └─▶ release gate (CI) vs synthetic baseline
```

See [validation/README.md](../validation/README.md) and [model-card.md](model-card.md).

## Multi-tenancy and auth

- Clerk issues JWTs, and the API verifies them through JWKS.
- Without a valid publishable key, the stack runs in **passthrough mode** for local development
  and CI.
- Every node carries an `org_id`, and every query filters on it.
- Roles: `admin` for `/admin`, `recruiter` to run simulations and extractions.
- Webhooks and the shared report are the only unauthenticated routes. `tests/test_auth_coverage.py`
  enforces that list.

## Deployment

- **Local:** Docker Compose (`docker-compose.yml`).
- **Kubernetes:** raw manifests in `k8s/` or the Helm chart in `k8s/helm/`.
- **Images:** `docker/Dockerfile.api` (API, simulation worker and telemetry consumer; production
  build without dev extras) and `docker/Dockerfile.web`.
- **Simulation workers (ADR-014):** the compose `worker` service, `k8s/worker/`, or Helm
  `worker.*`. Scale them with simulation load; the API pods then only wait on Redis.
- **Observability:** Prometheus metrics plus Grafana dashboards (`docker/grafana/`) and Sentry
  (ADR-004).
- **Operations:** see the [runbook](runbook.md).
