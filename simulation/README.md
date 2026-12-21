# `simulation/` — Monte Carlo engine and graph metrics

Pure Python (NumPy, SciPy, NetworkX), with no I/O. It receives a team snapshot and candidate
profiles and returns distributions of network metrics. The engine version is `ENGINE_VERSION` in
`monte_carlo.py` and is recorded in every result.

| Module | Role | ADR |
|---|---|---|
| `monte_carlo.py` | `SimulationEngine.run` / `compare`: candidate insertion, Gamma-Poisson edge sampling, per-iteration metrics, intervals, MCSE, paired comparison with common random numbers | 006, 007 |
| `multiplex.py` | `affinity_graph`, the **only** way to build a collaboration graph: layer coefficients, time decay, dependency edges kept out of affinity; `tau_backtest` | 009 |
| `metrics.py` | NetworkX reference implementations (closeness with Wasserman-Faust normalisation, betweenness, silo risk, TTV) | 006 |
| `kernels.py` | Vectorised versions for the hot loop; must equal `metrics.py` (`tests/test_kernels.py`) | 006, 010 |
| `manifest.py` | Run manifests: canonical SHA-256 of the snapshot and candidate, model versions, `inputs_sha256` (cache key and result id), `verify` | 014 |
| `edge_model.py` | Candidate edge predictor: pair features of a node without edges, L2 logistic model trained by edge hold-out, exact per-edge contributions, calibrated heuristic for small teams, legacy `skill_overlap` rule | 012 |
| `brokerage.py` | Burt constraint, effective size, frozen-partition Δmodularity, current-flow closeness and betweenness | 010 |
| `robustness.py` | Targeted-removal robustness curve | 010 |
| `truck_factor.py` | Avelino truck factor from commit authorship | 010 |
| `congruence.py` | Socio-technical congruence (coordination requirements vs actual ties) | 010 |
| `models.py` | Pydantic result models | — |
| `scripts/` | `seed_graph.py` (demo data), `truck_factor_git.py` (truck factor of a local git clone) | — |

## Rules

- Path algorithms take a **length**: `d = (w_ref / min(w, w_ref)) ** alpha`. Never pass a
  strength as `weight=` to a NetworkX path function. Current-flow metrics use strength as
  conductance, which is allowed because they are not path algorithms.
- Results are deterministic for a given seed. `compare()` must equal a stand-alone `run()` for
  each candidate.
- A new metric goes into `metrics.py` first, then `kernels.py`, with an equivalence test. Then
  bump `ENGINE_VERSION` and update `docs/math/closeness_centrality.tex`.
- The performance test (1000 iterations, 50 nodes, < 2 s) is close to its limit.

## Quick use

```python
from simulation.monte_carlo import SimulationEngine

# snapshot: apps.api.models.graph_models.GraphSnapshot (from GraphService.get_snapshot)
# candidate: apps.api.models.graph_models.CandidateInsert
result = SimulationEngine().run(snapshot, candidate, n_iterations=1000, seed=42)
cc = result.closeness_centrality          # MetricDistribution
print(cc.mean, cc.ci_95, cc.percentiles["p95"], cc.mcse)
```

Tests: `pytest simulation/tests/`.
