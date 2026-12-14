# STAS — Socio-Technical Alignment Simulator

Replaces subjective "culture fit" with graph-topology simulation: a candidate is inserted
into a team's collaboration graph and Monte Carlo simulation estimates the change in
closeness centrality, silo risk and time-to-value.

## Layout
- `apps/api/` — FastAPI (routers: graph, simulation, candidates, analysis, admin, telemetry)
- `apps/web/` — Next.js 14 App Router, react-force-graph-2d, Zustand, Clerk
- `simulation/` — pure metrics + Monte Carlo engine (math in `docs/math/closeness_centrality.tex`)
- `graph/` — Neo4j schema + numbered migrations
- `pipelines/` — Kafka consumers (Avro, DLQ, idempotent) + Airflow DAGs/operators
- `validation/` — ADR-019 backtest harness, stats, release gate (`baselines/synthetic.json`)
- `k8s/` (raw manifests + Helm chart), `docker/`, `scripts/` (`demo.ps1`, `pii_audit.py`)
- `docs/` — `README.md` (index), `development.md`, `architecture.md`, `ADR/`, `math/`,
  `model-card.md`, `validation/` (generated reports), `runbook.md`, `research/`
- Each main folder has a README with its module map and rules; keep it current when adding
  modules. User-visible changes go in `CHANGELOG.md` under *Unreleased*.

## Commands
- Stack: `make dev` (Docker Compose). Web app on :3001 locally; frontend edits need a
  web-container restart on Windows.
- `make help` lists all tasks; `make test`/`make lint` run on the host like CI.
- Airflow pins `numpy<2` (`docker-compose.yml`): the image's pyarrow needs NumPy 1.x.
- Python: `ruff check apps/api simulation pipelines validation`, `pytest tests/ simulation/tests/`
  (graph/telemetry tests need Neo4j via `NEO4J_URI` or testcontainers)
- Web: `cd apps/web && npm run lint && npx tsc --noEmit && npm run build`
- E2E: `cd apps/web && npx playwright test`

## Decisions that must not change silently
- Graph DB: Neo4j 5.x Community + GDS (ADR-001). NetworkX ≤ `SIMULATION_GDS_THRESHOLD`
  nodes, GDS above.
- Graph UI: `react-force-graph-2d`, client-only (`ssr: false`) (ADR-002).
- NLP agent model (ADR-013): `NLP_MODEL_ID`, default `claude-opus-5-5` in `apps/api/core/config.py`.
  Changing the default requires updating this file; the weekly `model-liveness` job in
  `security.yml` fails when the model stops answering. Extraction uses structured outputs
  (`output_config.format`, validated with Pydantic), never a forced `tool_choice`; a refusal or
  an invalid answer is `ExtractionError` → HTTP 422. The Airflow DAG uses the Batches API.
- Closeness uses Wasserman-Faust normalisation; simulations are deterministic per seed.
- Path metrics treat weight as strength: length `d = (w_ref / min(w, w_ref)) ** alpha`
  (default alpha 0.5, ADR-006). Never pass a strength as `weight=` to a NetworkX path
  algorithm. Monte Carlo edges with a sampled count of 0 disappear.
- Candidate edges (ADR-012, engine 2.4.0): `simulation/edge_model.py`, chosen by
  `SIMULATION_EDGE_MODEL`. The default stays `skill_overlap` (legacy rule) until the switch to
  `auto` is decided on validation evidence; changing it changes every result, so it needs the
  `validation/edge_eval.py` comparison and a deliberate gate-baseline update. The model uses only
  features a node without edges has, and trains by edge hold-out, never by leaving a node out
  (that leaks the label into the partner's degree).
- Simulation execution (ADR-014): `apps/api/services/sim_jobs.py` is the one execution path for
  both the API (`SIMULATION_EXECUTOR=inline`) and the worker (`queue`, `python -m apps.api.worker`).
  Every result carries a `RunManifest` (`simulation/manifest.py`). Its `inputs_sha256` is both
  the cache key and the result id, so anything that changes a result must be in
  `INPUT_FIELDS` (or the snapshot): otherwise a stale result is served as current.
  No new queue dependency (arq) without a reason; the Redis queue tests need an explicit
  `STAS_TEST_REDIS_URL` and must never flush a database.
- Team edge rates are empirical-Bayes Gamma-Poisson with a Poisson fallback (ADR-007); `w_ref`
  comes from team counts only. `compare()` uses common random numbers: a candidate's marginal
  must equal its stand-alone `run()` with the same seed (`test_uncertainty.py`).
- Collaboration model (ADR-009): build graphs only with `simulation.multiplex.affinity_graph`
  (engine, attrition/risk, centrality). `BLOCKS_TICKET_OF` is a dependency, never an affinity
  tie. Edge strength is `decayed_weight` (Σ exp(−age/τ), computed by `GraphService` from the
  interaction log) when present, else `weight`.
- Metric suite (ADR-010, engine 2.3.0): brokerage (`simulation/brokerage.py`), robustness,
  truck factor (Avelino DOA, `simulation/truck_factor.py`; must keep reproducing backbone = 2,
  less.js = 1) and congruence are pure. Current-flow metrics take strength as *conductance*
  (allowed: not a path algorithm). Δmodularity uses a partition frozen per snapshot.
  `bus_factor` is deprecated in favour of `truck_factor` + `robustness`.
- Validation (ADR-019, `validation/`): every backtest fold passes `check_leakage` (no evidence
  dated ≥ t0, none undated, hire absent from the as-of graph) before predicting. The release
  gate baseline `validation/baselines/synthetic.json` is regenerated only deliberately
  (`python -m validation.baseline`) in the PR that justifies it. Synthetic reports are never
  evidence about people (`docs/model-card.md`).
- `simulation/metrics.py` is the NetworkX reference; the hot loop uses
  `simulation/kernels.py`, and `simulation/tests/test_kernels.py` must keep them equal.
- Avro schemas are BACKWARD_TRANSITIVE (ADR-011): new fields need a default; never remove,
  rename or retype a field. Before editing a schema, copy it to
  `pipelines/kafka/schemas/history/<name>.vN.avsc`. CI runs
  `python -m pipelines.kafka.schema_compat --base origin/master`, and the registry (Karapace)
  rejects incompatible versions as well.
- The `:Interaction` log is the source of truth for collaboration edges (ADR-008). Never write
  `r.weight` directly: consumers call `record_interaction`, and
  `r.count = r.baseline_count + #interactions`, `r.weight = r.count` must hold.
  `python -m pipelines.kafka.replay [--rebuild-only]` rebuilds the projection.
- Airflow operators must not define `_log` (it shadows `LoggingMixin._log`).

## Conventions
- Default branch: `master`. CI gate: the `CI OK` check.
- Graph notation `G`, `G_base`, `G_with` is intentional (ruff N803/N806 disabled).
- Cypher is always parameterised. Auth (ADR-005):
  - every router is mounted with `require_auth` in `apps/api/main.py`; `/admin` needs
    `require_role("admin")`, and running or extracting needs `require_role("recruiter")`;
  - public routes (health, shared report, HMAC webhooks) are allowlisted in
    `tests/test_auth_coverage.py`, and a new unprotected route fails that test;
  - queries are tenant-scoped: `GraphService(driver, org_id)` matches only nodes with that
    `org_id`, Redis keys include the tenant, and another tenant's team is a 404, never a 403;
  - destructive admin calls need `X-Confirm-Destructive: <team_id|all>`.
- Clerk-less passthrough mode (no valid publishable key) is relied on by CI and local dev.

## Roadmap
Improvement work is organised in workstreams WS0–WS6 defined by ADR-005…ADR-019; see
`docs/ADR/README.md` (index, dependencies, phases) and `docs/research/research.md` (evidence). Reference the
ADR number in PR titles, e.g. `[ADR-006] weighted distances in closeness`.

## Subagents (`.claude/agents/`)
graph-math-reviewer · api-security-auditor · neo4j-cypher-specialist · pipeline-engineer ·
frontend-graph-engineer · ci-doctor
