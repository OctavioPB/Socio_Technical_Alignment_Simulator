# `apps/api/` — FastAPI backend

Async REST and SSE API: graph queries, simulations, candidate extraction, analysis, admin and
webhooks. Interactive docs are at http://localhost:8000/docs when the stack is running.

```bash
uvicorn apps.api.main:app --reload --port 8000     # from the repo root
```

## Layout

| Path | Contents |
|---|---|
| `worker.py` | Simulation worker (ADR-014): `python -m apps.api.worker`, takes jobs from Redis, metrics on `METRICS_PORT` (9100) |
| `main.py` | App factory: lifespan (Neo4j, Redis, Kafka), CORS, rate limits, router mounting with auth |
| `core/` | `config.py` (settings from env, see `.env.example`), `auth.py` (Clerk JWT, `require_auth`, `require_role`), `rate_limit.py`, `metrics.py` (Prometheus), `logging_config.py`, `neo4j_driver.py` |
| `routers/` | HTTP layer only: validation, auth, mapping to services |
| `services/` | Business logic and Cypher: `graph_service.py` (tenant-scoped reads, as-of snapshots), `simulation_engine.py` (snapshot, run manifest, content-addressed cache, inline or queued execution), `sim_jobs.py` (job model, execution shared with the worker, Redis queue), `nlp_agent.py` (Claude extraction), `attrition_service.py`, `multiplex_service.py`, `socio_technical_service.py`, `seeder.py` |
| `models/graph_models.py` | Pydantic request and response models |
| `data/skill_taxonomy.json` | Skill vocabulary for extraction |

## Routes

| Prefix | Routes | Access |
|---|---|---|
| `/graph` | teams, team graph, metrics, paths, candidates | authenticated |
| `/simulation` | `run`, `compare`, `run-stream` (SSE), `jobs` + `jobs/{run_id}` (ADR-014), `results/{id}`, `comparisons/{id}`, `share/{id}`; optional `edge_model` per request (ADR-012) | recruiter to run |
| `/simulation/report/{token}` | shared report | public, token-gated |
| `/candidates` | `extract` (Claude), list, get | recruiter to extract |
| `/analysis` | attrition, risk, multiplex layers, reachability, congruence | authenticated |
| `/admin` | stats, seed, purge, employment, `validation/latest` | admin |
| `/telemetry` | GitHub, Slack and Jira webhooks | public, HMAC-verified |
| `/health`, `/metrics` | liveness, Prometheus | public |

## Rules (ADR-005)

- Every router is mounted with `require_auth` in `main.py`. A new public route must be added to
  the allowlist in `tests/test_auth_coverage.py`, or that test fails.
- Every query goes through `GraphService(driver, org_id)`. Another tenant's resource is a
  **404**, never a 403. Redis keys include the tenant.
- Destructive admin calls require `X-Confirm-Destructive: <team_id|all>`.
- The NLP model ID is `NLP_MODEL_ID` (`core/config.py`) and is documented in `CLAUDE.md`.
  Change both together (ADR-013). Extraction failures the client can act on (a refusal, an
  invalid or truncated answer, a bad URL) are HTTP 422 with a `reason`, never a 500.

Tests: `pytest tests/` (the API tests use `httpx.AsyncClient`; graph tests need Neo4j, see
[docs/development.md](../../docs/development.md)).
