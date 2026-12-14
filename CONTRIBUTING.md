# Contributing to STAS

Thanks for your interest. This guide covers what you need to make a change that passes review.
For setting up a machine, see [docs/development.md](docs/development.md).

## Before you start

- **Read the relevant ADR.** Architectural decisions live in [docs/ADR/](docs/ADR/README.md).
  If your change contradicts an accepted ADR, write or amend an ADR in the same PR.
- **Large changes start with an issue** that describes the problem and the approach.
- STAS scores people. Changes to scoring, data collection or what the UI shows a recruiter have
  ethical and legal weight, under the EU AI Act and GDPR (see ADR-015 to ADR-019). Say in the PR
  how your change affects them.

## Workflow

1. Branch from `master`: `feat/<topic>`, `fix/<topic>`, `docs/<topic>`.
2. Make the change, with tests.
3. Run the checks below locally.
4. Open a PR with the template filled in. Reference the ADR in the title when there is one,
   e.g. `[ADR-006] weighted distances in closeness`.
5. The `CI OK` check must be green before merge.

## Checks

```bash
ruff check apps/api simulation pipelines validation     # Python lint (CI uses the same paths)
pytest tests/ simulation/tests/                         # Neo4j tests skip unless NEO4J_URI is set
NEO4J_URI=bolt://localhost:7688 pytest tests/graph tests/telemetry   # with Neo4j running
cd apps/web && npm run lint && npx tsc --noEmit && npm run build
```

`make lint`, `make test` and `make typecheck` wrap the same commands.

## Rules that reviewers will enforce

These are summarised from [CLAUDE.md](CLAUDE.md), which lists every invariant with its ADR.

| Area | Rule |
|---|---|
| Graph math | Path algorithms take a *length*, never a strength: `d = (w_ref / min(w, w_ref)) ** alpha` (ADR-006). Change [docs/math/closeness_centrality.tex](docs/math/closeness_centrality.tex) when a formula changes. |
| Determinism | Simulations are deterministic per seed. `compare()` must equal stand-alone `run()` for the same seed (common random numbers, ADR-007). |
| Hot loop | `simulation/kernels.py` must equal the NetworkX reference in `simulation/metrics.py` (`test_kernels.py`). The 1000-iteration / 50-node performance test is close to its 2 s budget: profile before adding per-iteration work. |
| Graph model | Build graphs only with `simulation.multiplex.affinity_graph` (ADR-009). Never write `r.weight` directly; consumers call `record_interaction` (ADR-008). |
| Schema | Neo4j schema changes are a new numbered file in `graph/migrations/`; applied migrations are never edited. |
| Avro | Schemas are BACKWARD_TRANSITIVE (ADR-011). Copy a schema to `pipelines/kafka/schemas/history/` before editing it, and give every new field a default. |
| API security | Every router is mounted with `require_auth`. Cypher is parameterised and tenant-scoped (`GraphService(driver, org_id)`); another tenant's resource is a 404 (ADR-005). New public routes must be allowlisted in `tests/test_auth_coverage.py`. |
| Validation | Backtest folds must pass `check_leakage`. Regenerate `validation/baselines/synthetic.json` only on purpose, in the PR that justifies it (ADR-019). |
| Data | No secrets, personal data or real employee data in code, fixtures or logs. Fixtures from public repositories are pseudonymised. |
| Dependencies | Do not add a runtime dependency without discussing it in the issue. The numerics use NumPy, SciPy and NetworkX. |

## Code style

- Python 3.11, ruff, line length 100. The graph notation `G`, `G_base` and `G_with` is
  intentional (N803/N806 disabled).
- TypeScript strict mode. The graph canvas is client-only (`ssr: false`, ADR-002).
- Comments explain *why*. Tests name the behaviour they check.

## Commit messages

Use the imperative mood with a short subject (≤ 72 characters), and optionally a body that explains why:

```
Add current-flow betweenness delta to the engine

Closeness alone misses brokerage through parallel paths (ADR-010).
```

## Reporting security issues

Do not open a public issue. See [SECURITY.md](SECURITY.md).
