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
- `k8s/` (raw manifests + Helm chart), `docker/`, `docs/ADR/`, `docs/runbook.md`

## Commands
- Stack: `make dev` (Docker Compose). Web app on :3001 locally; frontend edits need a
  web-container restart on Windows.
- Python: `ruff check apps/api simulation pipelines`, `pytest tests/ simulation/tests/`
  (graph/telemetry tests need Neo4j via `NEO4J_URI` or testcontainers)
- Web: `cd apps/web && npm run lint && npx tsc --noEmit && npm run build`
- E2E: `cd apps/web && npx playwright test`

## Decisions that must not change silently
- Graph DB: Neo4j 5.x Community + GDS (ADR-001). NetworkX ≤ `SIMULATION_GDS_THRESHOLD`
  nodes, GDS above.
- Graph UI: `react-force-graph-2d`, client-only (`ssr: false`) (ADR-002).
- NLP agent model: `claude-sonnet-4-20250514` in `apps/api/services/nlp_agent.py`
  (structured output via tool use). Changing the model ID requires updating this file.
- Closeness uses Wasserman-Faust normalisation; simulations are deterministic per seed.
- Path metrics treat weight as strength: length `d = (w_ref / min(w, w_ref)) ** alpha`
  (default alpha 0.5, ADR-006). Never pass a strength as `weight=` to a NetworkX path
  algorithm. Monte Carlo edges with a sampled count of 0 disappear.
- `simulation/metrics.py` is the NetworkX reference; the hot loop uses
  `simulation/kernels.py`, and `simulation/tests/test_kernels.py` must keep them equal.
- Avro schema changes must be backward compatible.

## Conventions
- Default branch: `master`. CI gate: the `CI OK` check.
- Graph notation `G`, `G_base`, `G_with` is intentional (ruff N803/N806 disabled).
- Cypher is always parameterised. Routes that read or mutate team data require Clerk auth.
  Known gap: `require_auth` exists but no router applies it — the whole API, including
  `/admin/*` (seed, DELETE graph, flush Redis), is unauthenticated. Fix tracked in ADR-005.
- Clerk-less passthrough mode (no valid publishable key) is relied on by CI and local dev.

## Roadmap
Improvement work is organised in workstreams WS0–WS6 defined by ADR-005…ADR-019; see
`docs/ADR/README.md` (index, dependencies, phases) and `research.md` (evidence). Reference the
ADR number in PR titles, e.g. `[ADR-006] weighted distances in closeness`.

## Subagents (`.claude/agents/`)
graph-math-reviewer · api-security-auditor · neo4j-cypher-specialist · pipeline-engineer ·
frontend-graph-engineer · ci-doctor
