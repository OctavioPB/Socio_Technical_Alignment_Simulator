# `validation/` — predictive validation program (ADR-019)

This package checks whether STAS predictions match what actually happened after past hires. It
produces the evidence behind the [model card](../docs/model-card.md).

## Modules

| Module | Role |
|---|---|
| `backtest.py` | `Fold`, `check_leakage`, `run_backtest` → `BacktestReport` (metrics, folds, manifest) |
| `data.py` | `load_folds(driver, org_id)`: folds from Neo4j, using an as-of snapshot before each hire date and the observed hire-cohort outcomes |
| `synthetic.py` | `make_folds(effect=…)`: synthetic hires with a known planted effect, to test the harness |
| `edge_eval.py` | `compare_edge_models`: every candidate edge model scored on the folds (AUC, AUC-PR, Brier, ECE, predicted vs observed ties); added to every backtest report as `metrics.edge_models` (ADR-012) |
| `stats.py` | AUC, AP, Brier, ECE, correlations with CIs, bootstrap, isotonic calibration, ICC(2,1), LOO ΔR², Kaplan–Meier, Cox, power |
| `report.py` | JSON and Markdown rendering |
| `gate.py` | Release gate: compares two reports and fails on a regression |
| `baseline.py` | Regenerates `baselines/synthetic.json`, the gate baseline |
| `run.py` | CLI |

## Usage

```bash
python -m validation.run --synthetic --out validation-reports          # harness check
python -m validation.run --org <org_id> --out reports/ [--store]      # one tenant (Neo4j via NEO4J_URI)
python -m validation.run --all-orgs --store --out /path                # what the monthly DAG runs
python -m validation.gate --baseline a.json --candidate b.json         # exit 1 on regression
python -m validation.baseline                                          # regenerate the gate baseline (deliberately!)
```

`--store` writes a `:ValidationReport` node. `GET /admin/validation/latest` returns it.

## Guarantees

- **No leakage.** `check_leakage` runs on every fold before any prediction. Evidence dated at or
  after the hire date, undated evidence, or the hire already in the as-of graph abort the run.
- **Honest comparison.** The headline is out-of-sample ΔR² over a *team-only* baseline, because
  team structure alone correlates with outcomes.
- **Honest uncertainty.** Every estimate has a bootstrap CI over hires, and each report states
  its statistical power.
- **Synthetic is labelled.** Synthetic reports say so in their title and are never evidence
  about people.

Tests: `pytest tests/validation` (about 45 s) and `tests/graph/test_validation_graph.py` (Neo4j).
