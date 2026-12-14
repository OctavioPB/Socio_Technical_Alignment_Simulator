# Development guide

How to run STAS locally, run the tests and find your way around. For contribution rules, see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Prerequisites

| Tool | Version | Used for |
|---|---|---|
| Docker + Docker Compose | recent | the full local stack, and Neo4j for graph tests |
| Python | 3.11 | API, simulation, pipelines, validation |
| Node.js | 20 | web app |
| GNU make | optional | shortcuts in the `Makefile` (on Windows, use Git Bash or run the commands directly) |

## 1. Start the stack

```bash
cp .env.example .env          # local defaults work; Claude/Clerk keys are optional (see below)
make dev                      # = docker compose up --build -d
make graph-seed               # apply Neo4j migrations and seed demo teams
```

On Windows, `.\scripts\demo.ps1` does all of the above: it checks Docker, creates `.env`, starts
the stack, waits for health checks, seeds an empty graph and opens the browser.

| Service | URL | Notes |
|---|---|---|
| Web app | http://localhost:3001 | |
| API docs | http://localhost:8000/docs | OpenAPI / Swagger |
| Neo4j Browser | http://localhost:7476 | Bolt on `bolt://localhost:7688` |
| Airflow | http://localhost:8080 | `admin` / `admin` |
| Schema Registry | http://localhost:8081 | Karapace |
| Kafka (external) | `localhost:9094` | |
| Redis | `localhost:6379` | |
| Prometheus / Grafana | http://localhost:9091 / http://localhost:3002 | |

The host ports differ from the defaults (3000, 7474, 7687) to avoid clashes with other local
projects; see `docker-compose.yml`.

### Keys you may leave empty

- **Clerk:** without a valid `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, web and API run in
  **passthrough mode** and authentication is bypassed. CI relies on this. Never deploy that way.
- **Claude:** without `ANTHROPIC_API_KEY`, candidate extraction (`POST /candidates/extract`) fails;
  graphs, simulations and risk pages still work.

### Frontend changes on Windows

File watching does not cross the Docker bind mount reliably on Windows. After editing
`apps/web`, restart the container (`docker compose restart web`), or run the web app on the
host instead:

```bash
cd apps/web && npm ci && npm run dev     # http://localhost:3000, API at :8000
```

## 2. Run without Docker (API only)

```bash
pip install -e ".[dev]"                  # or: make install
uvicorn apps.api.main:app --reload --port 8000
```

This needs Neo4j and Redis reachable at the URLs in `.env`. The simplest way is to keep just those
containers running: `docker compose up -d neo4j redis`.

## 3. Tests

| Suite | Command | Needs |
|---|---|---|
| Python unit + API | `pytest tests/ simulation/tests/` | nothing |
| Graph / telemetry | `NEO4J_URI=bolt://localhost:7688 NEO4J_PASSWORD=<pw> pytest tests/graph tests/telemetry` | Neo4j 5 with GDS |
| Validation | `pytest tests/validation` (about 45 s) | nothing |
| Airflow DAG integrity | `pytest tests/airflow` | Airflow 2.8; skipped on Windows (see below) |
| Web unit | `cd apps/web && npm test` | |
| Web E2E | `cd apps/web && npx playwright test` | API on :8000 (Playwright starts the web dev server) |
| Simulation queue | `STAS_TEST_REDIS_URL=redis://localhost:16379/0 pytest tests/test_sim_jobs.py` | a Redis of your own (skipped without the variable) |
| Load | `make load-test` / `make load-test-graph` | k6, a running stack |

**Neo4j for graph tests.** Without `NEO4J_URI`, the graph fixtures start a throwaway container
through `testcontainers`. If you point the tests at your dev database, they create and delete
their own tenants. To keep things fully separate, use a dedicated container:

```bash
docker run --rm -d --name stas-test-neo4j -p 17687:7687 \
  -e NEO4J_AUTH=neo4j/testpassword \
  -e NEO4J_PLUGINS='["apoc","graph-data-science"]' \
  -e NEO4J_dbms_security_procedures_unrestricted='apoc.*,gds.*' \
  neo4j:5.19-community
NEO4J_URI=bolt://localhost:17687 pytest tests/ simulation/tests/
docker rm -f stas-test-neo4j
```

**Redis for queue tests.** The queue tests (ADR-014) run only when `STAS_TEST_REDIS_URL` is
set, because your default Redis may belong to another project. They delete only their own
keys. Use a throwaway container:

```bash
docker run --rm -d --name stas-test-redis -p 16379:6379 redis:7-alpine
STAS_TEST_REDIS_URL=redis://localhost:16379/0 pytest tests/test_sim_jobs.py
docker rm -f stas-test-redis
```

**Airflow tests.** Airflow does not import on Windows. Run them in the Airflow image:

```bash
docker run --rm -v "$PWD:/opt/airflow/repo:ro" -w /opt/airflow/repo --entrypoint bash \
  apache/airflow:2.8.0-python3.11 -c '
  pip install -q "neo4j>=5.19" "aiokafka>=0.11" "networkx>=3.3" "scipy>=1.13" "numpy>=1.26,<2" \
    "pydantic>=2.7" "pydantic-settings>=2.2" "anthropic>=0.96,<1" fastavro pytest pytest-asyncio pytest-mock
  airflow db migrate >/dev/null && PYTHONPATH=. python -m pytest tests/airflow -p no:cacheprovider'
```

Keep `numpy<2`: the image's pyarrow (Parquet snapshots) is built against NumPy 1.x, and
`docker-compose.yml` pins it for the same reason.

**Performance test.** `simulation/tests/test_monte_carlo.py` asserts that 1000 iterations on a
50-node team finish in under 2 s. It warms up, then keeps the best of three runs. CI raises the
limit to 3 s with `STAS_PERF_LIMIT_S`, because shared runners are slower and noisier. If it fails
locally, rerun on an idle machine before investigating.

## 4. Common tasks

| Task | Where to start |
|---|---|
| Add a metric to the simulation | `simulation/metrics.py` (reference) → `simulation/kernels.py` (hot loop) → `METRIC_DIRECTIONS` in `simulation/monte_carlo.py` → `test_kernels.py` equivalence. Bump `ENGINE_VERSION` and update `docs/math`. |
| Add an API endpoint | `apps/api/routers/<area>.py`, a model in `apps/api/models/`, and a tenant-scoped query through `GraphService`. Tests in `tests/`. |
| Change the Neo4j schema | A new `graph/migrations/00N_<name>.cypher`, then `python -m graph.migrations.runner`. |
| Add or change a Kafka event | `pipelines/kafka/schemas/*.avsc` (copy the old version to `history/` first) → `pipelines/kafka/models.py` → consumer, then `python -m pipelines.kafka.schema_compat`. |
| Add a DAG | `pipelines/airflow/dags/`, operators in `pipelines/airflow/operators/` (do not define `_log`), and add it to the expected set in `tests/airflow/test_operators.py`. |
| Run a validation report | `make validate` (synthetic), or `python -m validation.run --org <org_id>` against Neo4j. |
| Rebuild the graph from the event log | `python -m pipelines.kafka.replay [--rebuild-only]`. |

## 5. Configuration and deployment

All settings come from environment variables. [`.env.example`](../.env.example) lists every one
with its default; `apps/api/core/config.py` is the source of truth.

| Target | Command | Notes |
|---|---|---|
| Staging | `make deploy-staging VERSION=x.y.z` | Builds and pushes `ghcr.io/stas/{api,web}`, then `helm upgrade --install` with `k8s/helm/values.staging.yaml`. Needs `KUBECONFIG`. |
| Production | `make deploy-prod VERSION=x.y.z` | Asks for typed confirmation and uses `values.prod.yaml`. Secrets come from the `stas-secrets` Kubernetes Secret (Vault or CI injection), never from a committed `.env`. |
| Manifest diff | `make k8s-diff`, `make helm-lint` | |

`values.staging.yaml` and `values.prod.yaml` are **not in the repository**: they hold
environment-specific values. Create them next to `k8s/helm/values.yaml`, as overrides of it,
before the first deploy, and keep secrets out of them.

Production needs real Clerk keys (`CLERK_JWKS_URL`, so JWTs are verified) and the webhook
secrets (`GITHUB_WEBHOOK_SECRET`, `SLACK_SIGNING_SECRET`, `JIRA_WEBHOOK_SECRET`). Leaving them
empty disables those checks, which is acceptable only locally.

## 6. Troubleshooting

See the [runbook](runbook.md) for production incidents. Local issues:

- **API `ServiceUnavailable` on start-up:** Neo4j is still starting (GDS takes about 30 s).
  `docker compose logs neo4j`.
- **Ports already in use:** change the host side of the mapping in `docker-compose.yml`. Do not
  stop other projects' containers.
- **Empty graph in the UI:** run `make graph-seed`, or `POST /admin/seed` as admin.
