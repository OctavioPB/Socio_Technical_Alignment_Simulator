# ADR-014 — Asynchronous Simulation Workers, Vectorised Kernels and Reproducible Run Manifests

**Date:** 2026-12-12  
**Status:** Proposed  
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

## Acceptance Criteria

- [ ] Load test (k6, `tests/load/sim_load_test.js`): API p95 latency for `/graph/*` unaffected
      while 10 simulations run.
- [ ] Vectorised closeness equals the NetworkX reference to 1e-9 on hypothesis-generated graphs.
- [ ] Re-running a stored manifest reproduces the same `SimulationResult` byte for byte.
- [ ] Production image runs without `--reload` and without `.[dev]`.
