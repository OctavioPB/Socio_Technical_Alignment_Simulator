# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

There are two version numbers:
- the **API version** (`apps/api/main.py`);
- the **simulation engine version** (`ENGINE_VERSION` in `simulation/monte_carlo.py`). It is
  recorded in every simulation result and validation report, so results stay traceable to the
  maths that produced them.

## [Unreleased]

The ADR-005 to ADR-019 roadmap; see [docs/ADR/README.md](docs/ADR/README.md).

### Added
- **Simulation workers and run manifests (ADR-014).**
  - `python -m apps.api.worker` runs simulations from a Redis queue. With
    `SIMULATION_EXECUTOR=queue` (compose, Helm, k8s), `/simulation/run`, `/compare` and
    `/run-stream` wait for a worker instead of computing in the API process. Responses are
    unchanged. In a local load test, `/graph/*` p95 under 10 concurrent simulations was 76 ms
    with workers and 638 ms without (baseline 54 ms).
  - `POST /simulation/jobs` (202 with a `run_id`), `GET /simulation/jobs/{run_id}` and
    `GET /simulation/comparisons/{id}`, for callers that don't want to wait.
  - Every result and comparison carries a `manifest`. It records the input hashes (snapshot,
    candidate), seed and iterations, engine and code version (`GIT_SHA`), model parameters,
    NLP model and prompt hash, `created_at` and `requested_by`.
  - The result id is derived from the inputs, and so is the cache key: a cached result is
    reused only when every input and version matches.
  - Worker metrics (queue depth, job duration, failures, cache hits), Grafana panels, a worker
    service in compose, a worker Deployment and an optional queue-depth HPA in Helm and `k8s/`.
  - `tests/load/graph_latency_under_sim.js` (k6).
- **Candidate edge predictor (ADR-012, engine 2.4.0).**
  - `simulation/edge_model.py`: P(tie) per engineer from features a newcomer has (shared
    skills, Jaccard, the engineer's degree, strength, closeness, seniority, tenure).
  - An L2 logistic model fitted on the team's own graph by edge hold-out, with exact per-edge
    contributions (the top 3 are stored with each predicted tie).
  - A calibrated heuristic for teams with fewer than 50 ties.
  - In the engine, each candidate tie is drawn as Bernoulli(p) per iteration, with its strength
    from the team's rate model.
  - Results carry `edge_model` and `candidate_edges`.
  - Every backtest report compares the edge models (`metrics.edge_models`, with ECE).
  - Opt-in through `SIMULATION_EDGE_MODEL` (`auto`, `learned`, `heuristic`); the default
    stays `skill_overlap`, so results are unchanged.
- **Predictive view in the simulator (ADR-012, beta).**
  - Under each candidate's results, a "Two views" panel puts the current rule next to the
    predictive edge model (`auto`). It shows closeness, the p5–p95 range, expected ties, silo
    risk and weeks to value, plus the five most likely ties with plain-language reasons.
  - `POST /simulation/run`, `/compare` and `/run-stream` accept an optional `edge_model`
    (`skill_overlap`, `auto`, `learned`, `heuristic`) for that request only. Without it, the
    deployment default (`SIMULATION_EDGE_MODEL`) applies, so existing results don't change.
- **Weekly model-liveness check (ADR-013).** A `security.yml` job makes one tiny call with
  `NLP_MODEL_ID` (`scripts/model_liveness.py`) and fails when the model no longer answers. It
  skips with a notice when the `ANTHROPIC_API_KEY` secret is not set.
- **Predictive validation (ADR-019).**
  - The `validation/` package:
    - temporal backtest of past hires, with an automated leakage check;
    - a synthetic world with a known effect;
    - out-of-sample ΔR² over a team-only baseline;
    - calibration, test-retest ICC, incremental validity, survival and power statements.
  - A release gate against `validation/baselines/synthetic.json`.
  - The monthly `stas_validation` DAG and `GET /admin/validation/latest`.
  - A [model card](docs/model-card.md) with a validation section.
- **Metric suite (ADR-010, engine 2.3.0).**
  - Brokerage: Burt constraint and effective size.
  - Δmodularity on a frozen partition, and current-flow closeness and betweenness.
  - The robustness curve.
  - The Avelino truck factor, which reproduces the published values for backbone and less.js.
  - Socio-technical congruence, with `GET /analysis/teams/{id}/congruence`.
  - The risk-page panel.
- **Avro Schema Registry (ADR-011).**
  - Karapace, with BACKWARD_TRANSITIVE compatibility and Confluent wire framing.
  - The CI compatibility check `python -m pipelines.kafka.schema_compat`.
  - Schema history under `pipelines/kafka/schemas/history/`.
- **Multiplex, time-decayed collaboration model (ADR-009, engine 2.2.0).**
  - Per-layer coefficients and exponential decay τ.
  - `affinity_graph` as the single graph builder.
  - A τ backtest helper.
- **Event-sourced, bitemporal graph (ADR-008).**
  - The `:Interaction` log as the source of truth, with as-of snapshots (`as_of`,
    `window_days`, `known_at`).
  - Replay and rebuild (`python -m pipelines.kafka.replay`).
  - The hire cohort, with `stas_hire_cohort`.
  - Parquet snapshots.
- **Uncertainty model (ADR-007, engine 2.1.0).**
  - Empirical-Bayes Gamma-Poisson edge rates.
  - Monte Carlo standard errors.
  - Paired A/B comparison with common random numbers.
- **Weighted, stochastic Monte Carlo (ADR-006, engine 2.0.0).**
  - Strength-to-length transform for path metrics.
  - Edges disappear when their sampled count is 0.
  - Vectorised kernels checked against the NetworkX reference.
- **API authorization (ADR-005).**
  - `require_auth` on every router, plus roles (`admin`, `recruiter`).
  - Tenant-scoped Cypher and Redis keys; another tenant's resource is a 404.
  - A route-coverage test.
- CI and delivery: GitHub Actions workflows (CI, Docker, E2E, infra, security, release, Claude
  review) and Dependabot.
- Contributor documentation: `CONTRIBUTING.md`, `SECURITY.md`, a docs index, a development
  guide, an architecture overview and per-module READMEs.

### Fixed
- **Candidate extraction works again (ADR-013).** It called `claude-sonnet-4-20250514`, retired on
  2026-06-15, with a forced `tool_choice` that current models reject.
  - The model is `NLP_MODEL_ID` (default `claude-opus-5-5`), with `NLP_EFFORT` (default `medium`).
  - Structured outputs (`output_config.format`) replace forced tool use; answers are validated
    with Pydantic.
  - A refusal, a truncated or an invalid answer, or an unparsable GitHub URL is HTTP 422 with a
    `reason` (and the refusal `category`), never a 500. A retired model is a 503, a Claude rate
    limit a 429. Error responses no longer echo exception text.
  - Interactive calls opt into server-side refusal fallbacks (`NLP_FALLBACKS`).
- The extraction DAG imported the API code from a path that does not exist in the Airflow
  container, so it always fell back to static skills. It now uses the `/opt/airflow/stas` mount.

### Changed
- The API image is production-only: no `--reload`, no `[dev]` extras, and `GIT_SHA` is set at
  build time. Compose builds it with `INSTALL_EXTRAS="[dev]"` and runs `--reload` (ADR-014).
- Current team snapshots take "now" at minute resolution (capture time rounded down, decay
  reference rounded up). Identical simulations within a
  minute share a cached result; decayed strengths move by less than 0.001 % (ADR-014).
- Simulation result ids are derived from the inputs instead of being random, so a repeated
  run returns the same id.
- Candidate extraction caches its system prompt and skill vocabulary (prompt caching).
- `stas_candidate_profile_extract` accepts a `candidates` list and runs all extractions in one
  Message Batches API call (about half the price); the interactive endpoint stays synchronous.
- The NLP profile cache key includes the model, so a model change re-extracts profiles.
- The `anthropic` SDK floor is 0.96 (below 1.0).
- The Monte Carlo performance test warms up and keeps the best of three runs; CI allows 3 s
  (`STAS_PERF_LIMIT_S`) instead of 2 s, since shared runners measured 2.0–2.9 s.
- `bus_factor` is deprecated in favour of `truck_factor` and `robustness` (ADR-010).
- Research notes moved to `docs/research/`, and the demo launcher to `scripts/demo.ps1`.
- `make test` and `make lint` run on the host, as in CI. The old targets ran inside the API
  container, which does not contain `tests/` or `validation/`.

### Removed
- `make sim-run`, which called a module that no longer exists.

## [0.4.0] - 2026-05-31

First public version:
- graph simulator with Monte Carlo closeness;
- candidate extraction with the Claude API;
- telemetry ingestion through Kafka;
- Airflow DAGs;
- dashboard, risk, attrition and admin pages;
- shareable reports.
