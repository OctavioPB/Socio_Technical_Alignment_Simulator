# ADR-014 — Asynchronous Simulation Workers, Vectorised Kernels and Reproducible Run Manifests

**Date:** 2026-12-12  
**Status:** Accepted (implemented 2026-12-14; MLflow deferred)  
**Deciders:** Engineering Lead, Platform Lead  
**Workstream:** WS5 — Platform  
**Related:** ADR-004 (observability), ADR-006, ADR-007

---

## Context

[apps/api/services/simulation_engine.py](../../apps/api/services/simulation_engine.py) runs
the CPU-bound Monte Carlo with `asyncio.to_thread` **inside the API process**. Because of the GIL,
two or three concurrent simulations starve request handling. ADR-006 and ADR-007 make each
iteration more expensive (weighted Dijkstra, per-iteration betweenness, Bernoulli candidate edges,
multi-candidate comparisons).

Results are cached in Redis by `result_id`. The cache key doesn't include the engine version, the
model parameters or the NLP model. After the ADR-006 fix, stale results would be served as if they
were current, and no record shows *what produced* a past result. EU AI Act Art. 12 logging and
the validation program (ADR-019) both need that provenance.

## Decision

1. **Job queue with arq** (asyncio-native, on the existing Redis):
   - `POST /simulation/run` and `/compare` enqueue a job and return `run_id`.
   - A separate **`worker` deployment** (new Helm template; HPA on queue depth) runs the engine.
   - Progress is published on Redis pub/sub `sim:{run_id}:progress` and relayed by the existing
     SSE endpoint.
   - In dev, `docker-compose.yml` gains a `worker` service.
2. **Vectorised kernels:**
   - all-pairs weighted distances via `scipy.sparse.csgraph.shortest_path` on a CSR matrix per
     iteration;
   - closeness computed from the distance matrix in NumPy;
   - NetworkX kept as the reference implementation in tests (equality to 1e-9).

   Igraph or graph-tool only if profiling shows SciPy is insufficient.
3. **Run manifest** stored with every result:
   `{run_id, snapshot_id, edge_list_sha256, candidate_profile_sha256, seed, n_iterations_used,
   engine_version (git SHA), model_versions (edge predictor, rate hyperparameters, τ, layer
   coefficients), nlp_model_id, prompt_sha256, created_at, requested_by}`.
4. **Cache key** = hash of every manifest input. A cache hit is only valid when all of them match.
5. **MLflow** (tracking + model registry) for edge-predictor versions and calibration runs. A
   feature store is **not** adopted: it is overkill at this scale.
6. **Observability:** queue depth, job duration and failures added to the Prometheus metrics and
   the Grafana dashboard (ADR-004).

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Celery | Sync-first, heavier; arq fits an asyncio FastAPI codebase and the existing Redis |
| Ray / Dask | Distributed overkill for ≤ 500-node graphs |
| GPU (nx-cugraph) | Doesn't implement closeness centrality; overkill |
| ProcessPoolExecutor inside the API | Still couples simulation load to API pods; no independent scaling |

## Consequences

- The frontend flow becomes enqueue → stream → fetch, though the existing SSE hook already fits.
- One more deployment to operate. Worker images reuse `Dockerfile.api` with a different command.
  This is a good moment to drop `--reload` and dev dependencies from the production image.
- Results become reproducible and auditable, which ADR-017 and ADR-019 build on.

## Implementation notes (2026-12-14)

### Deviations from the decision

1. **No arq.** New runtime dependencies could not be installed in this environment. A
   minimal queue on the existing `redis.asyncio` client does the same job
   (`apps/api/services/sim_jobs.py`, `apps/api/worker.py`):
   - a pending list, taken with `BLMOVE` into a processing list;
   - a per-job status hash with a heartbeat and an attempt count;
   - pub/sub for progress.
   A worker re-queues jobs whose heartbeat is older than 120 s, up to 3 attempts. arq can
   replace it later without changing the API.
2. **The HTTP contract is unchanged.** `POST /simulation/run`, `/compare` and `/run-stream`
   still return the result. `SIMULATION_EXECUTOR` (`inline` | `queue`) only decides where the
   CPU work runs:
   - in `inline` mode (default; tests, bare `uvicorn`), it runs in a thread of the API
     process;
   - in `queue` mode (compose, Helm and k8s), the API enqueues the job and waits on Redis
     while a worker runs it.
   So the frontend didn't need to change. Callers that don't want to wait use the new
   `POST /simulation/jobs` (202 with `run_id`), `GET /simulation/jobs/{run_id}`, then
   `GET /simulation/results/{id}` or `/simulation/comparisons/{id}`.
3. **The job carries the snapshot.** The API reads the graph, and the worker gets the frozen
   snapshot in the job. The worker needs only Redis, and the manifest's `edge_list_sha256`
   hashes exactly what ran.
4. **MLflow deferred.** It is a new dependency and service, and there is nothing to register
   yet: the edge model (ADR-012) is fitted per team at request time and is fully described by
   its config, which the manifest records (`model_versions`). Revisit when a model is trained
   offline.
5. **The kernels already existed.** ADR-006 and ADR-010 moved the hot loop to
   `simulation/kernels.py` (SciPy `csgraph` shortest paths, NumPy closeness). Its equality to
   the NetworkX reference was already tested on hypothesis-generated graphs
   (`simulation/tests/test_kernels.py`, closeness to 1e-9).

### Manifest and cache key

`simulation/manifest.py` builds a `RunManifest` that is stored on every result (and on every
comparison). It records:
- the inputs: snapshot hash, candidate hash, other candidates' hashes for a comparison,
  seed, requested iterations, MCSE tolerance;
- the versions: `engine_version`, `code_version` (git SHA from the `GIT_SHA` build arg) and
  `model_versions` (edge model config, multiplex coefficients and τ, alpha);
- provenance: the NLP model id and prompt hash, the executor, `created_at`, `requested_by`
  (JWT subject).

`inputs_sha256` hashes the inputs and versions. It is the cache key, and the result id is
derived from it. So:
- identical inputs give the same result id;
- a result from another engine, code or model version is never served as current;
- a comparison's marginal shares its id with the stand-alone run it equals (ADR-007).

The snapshot hash excludes only `snapshot_id`, a fresh UUID on every read. It keeps
`captured_at`, because tenure features are measured from it. `GraphService.get_team_graph`
now takes "now" at **minute resolution**. The capture time rounds down. The decay reference
rounds up, so the log query (`ts <= $ref`) still counts an event recorded seconds ago. Otherwise every
read would differ by microseconds and nothing would ever be reused. The effect on decayed
strengths is below 0.001 % at τ = 90 days.

### Load test (`tests/load/graph_latency_under_sim.js`)

Setup:
- local stack (Neo4j 5.19, Redis 7, API on uvicorn) on a 16-thread laptop;
- 10 virtual users run back-to-back 1 000-iteration simulations on `backend-api`, each with a
  fresh seed;
- `GET /graph/teams/{id}` and `/graph/metrics/{id}` run at a constant 5 requests/s;
- 45 s per run.

| Run | `/graph/*` p50 | `/graph/*` p95 | Simulations completed |
|---|---|---|---|
| No simulations (baseline) | 32 ms | 54 ms | — |
| 10 simulations, `inline` | 186 ms | **638 ms** | 40 |
| 10 simulations, `queue`, 2 workers | 39 ms | **76 ms** | 116 |

Inline simulations multiply the graph p95 by 12 (the GIL). With workers it stays close to the
baseline, and throughput is higher too.

## Acceptance Criteria

- [x] Load test (k6, `tests/load/graph_latency_under_sim.js`): API p95 latency for `/graph/*`
      unaffected while 10 simulations run (54 → 76 ms with workers; 638 ms without).
- [x] Vectorised closeness equals the NetworkX reference to 1e-9 on hypothesis-generated
      graphs (`simulation/tests/test_kernels.py`, since ADR-006).
- [x] Re-running a stored manifest reproduces the same `SimulationResult` byte for byte
      (`tests/test_sim_jobs.py::TestExecute`).
- [x] Production image runs without `--reload` and without `.[dev]` (`docker/Dockerfile.api`;
      compose adds both for development).
- [ ] MLflow tracking and model registry (deferred, see note 4).
- [ ] Worker HPA on queue depth in a real cluster (the template exists, off by default: it
      needs an external-metrics adapter).
