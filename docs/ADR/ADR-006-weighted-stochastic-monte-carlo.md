# ADR-006 — Weighted Distances and Stochastic Topology in the Monte Carlo Engine

**Date:** 2026-12-12  
**Status:** Accepted — implemented in engine 2.0.0 (2026-12-12)  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS1 — Simulation Correctness (blocking)  
**Related:** `docs/math/closeness_centrality.tex`, ADR-007, [research.md](../research/research.md)

---

## Context

A local run of `simulation/monte_carlo.py` (500 iterations, seed 7, fixtures from
`simulation/tests/test_monte_carlo.py`) produced **std = 0 for all four metrics**:

| Metric | mean | std |
|---|---|---|
| `closeness_centrality` | 1.0 | 0.0 |
| `silo_risk_score` | 0.2315 | 0.0 |
| `betweenness_delta` | −0.08 | 0.0 (single observation) |
| `time_to_value_weeks` | 2.0 | 0.0 (single observation) |

The p5–p95 bands in the UI therefore carry no information. The causes are all in the code:

1. `closeness_centrality` in [simulation/metrics.py](../../simulation/metrics.py) uses
   `single_source_shortest_path_length`, i.e. **hop counts**. Edge weights are ignored.
2. `silo_risk_score` uses unweighted `nx.average_clustering`.
3. `_perturb` clamps every sampled weight with `max(w', 1)`, so **no edge can disappear** and the
   topology is identical in every iteration. Since metrics 1 and 2 read only topology, every
   sample is the same.
4. `betweenness_centrality_delta` passes `weight="weight"`. NetworkX reads that as **path length**,
   so stronger collaboration is treated as a *longer* path: the meaning is inverted.
5. Betweenness and TTV are computed once, on the mean graph, and wrapped as one-sample
   distributions. TTV = 2 / mean(C_C) is nonlinear, so TTV(mean) ≠ mean(TTV) (Jensen bias).

## Decision

1. **Weights become distances for path-based metrics:** `distance = 1 / w`, stored as a separate
   edge attribute `dist` at graph-build time. Closeness and betweenness use `weight="dist"`.
   The Wasserman-Faust normalisation is kept:
   `C_C(v) = ((n_r − 1) / (n − 1)) · ((n_r − 1) / Σ_u d_w(u, v))`.
2. **Edges can vanish.** `_perturb` removes the clamp: a sampled count of 0 removes the edge
   (on a copy). The candidate's edges follow the same rule, plus the Bernoulli draws of ADR-012.
3. **Clustering is weighted** (`nx.average_clustering(G, weight="w_norm")`, with
   `w_norm = w / max(w)`), so silo risk responds to weight changes even when topology doesn't.
4. **Every metric is computed per iteration**, including betweenness delta and TTV. To keep
   within budget for n > 200, betweenness may use `k`-pivot sampling
   (`nx.betweenness_centrality(..., k=min(n, 64), seed=iter_seed)`).
5. **Determinism stays**: same snapshot + candidate + seed → byte-identical result. Each
   iteration gets its own generator from `np.random.SeedSequence(seed).spawn(n_iterations)`,
   which ADR-007 also needs for paired comparisons.
6. `docs/math/closeness_centrality.tex` is updated in the same PR (weighted distances, edge
   removal, per-iteration TTV), as CLAUDE.md requires for formula changes.

## Implementation Notes (engine 2.0.0)

The implementation departs from the proposal above in three places, all found while building it:

1. **Distance is `(w_ref / min(w, w_ref)) ** alpha`, not `1 / w`** (Opsahl, Agneessens &
   Skvoretz 2010, *Social Networks* 32(3)). Plain `1 / w` gives lengths below 1, and
   Wasserman-Faust closeness then exceeds 1. Normalising by `w_ref` (the run's largest base
   weight, fixed across iterations; team edges only since engine 2.1.0, see ADR-007) keeps every hop ≥ 1, so `C_C ∈ [0, 1]` still holds.
   - `alpha = 0` is hop count and `alpha = 1` is inverse weight. The default is `alpha = 0.5`.
   - `alpha` is recorded in `SimulationResult.distance_alpha`.
2. **Clustering uses a fixed normalisation** (`ŵ = min(w, w_ref) / w_ref`) instead of
   `nx.average_clustering(weight=...)`, which rescales each graph by its own maximum and would
   make the with/without-candidate graphs incomparable.
3. **Betweenness is exact but subsampled.** A vectorised Brandes kernel
   (`simulation/kernels.py::betweenness_raw`) matches exact rational arithmetic, while NetworkX
   on floats misses some mathematically tied paths. It still costs ~4 ms per evaluation at
   n = 51. It therefore runs on `betweenness_samples = 100` evenly spaced iterations, and the
   sample count is reported per metric as `MetricDistribution.n_samples`. `k`-pivot
   approximation was rejected because it adds a second error source. Above 150 nodes the
   engine falls back to NetworkX, avoiding the O(n³) memory of the dense kernel.

Two further defects surfaced and were fixed in the same change. The suite already caught them
(6 tests failing on `master` before this ADR):

- **Closeness formula:** `n_r / Σd` instead of `(n_r − 1) / Σd`, which gave `C_C = 2.0` on a
  two-node graph.
- **Betweenness normalisation:** each graph was normalised by its own size, so an isolated
  candidate showed `ΔB = −0.13`. Both graphs now share the team-pair normalisation, so an
  isolated candidate gives exactly 0.

Other changes made alongside:

- `attrition_service.py` had the same inverted `weight="weight"` betweenness. It now uses
  `simulation.metrics.with_distances`.
- Performance: the 50-node, 1k-iteration contract went from 5.4 s (failing) to ≈ 1.3 s, using
  SciPy Dijkstra and NumPy clustering in `simulation/kernels.py`. `simulation/metrics.py` stays
  the readable NetworkX reference; `simulation/tests/test_kernels.py` asserts equality.
- Additive API fields:
  - on `SimulationResult`: `engine_version` (`"2.0.0"`), `distance_alpha`, and
    `edge_presence` (the share of iterations in which each candidate edge existed);
  - on `MetricDistribution`: `n_samples`.

  `topology_change_map` now holds each candidate edge's mean simulated weight; it was
  identically 0 before.
- Measured on the standard fixture (500 iterations, seed 7):

  | Metric | Before (mean ± std) | After (mean ± std) |
  |---|---|---|
  | closeness | 1.0 ± 0 | 0.393 ± 0.038 |
  | silo risk | 0.232 ± 0 | 0.013 ± 0.020 |
  | betweenness Δ | −0.08 ± 0 | 0.009 ± 0.007 |
  | TTV (weeks) | 2.0 ± 0 | 5.1 ± 0.5 |

**Open follow-ups:**

- The UI labels `ci_95` as "95% CI". It is the Monte Carlo error band of the *mean*. The outcome
  spread is p5–p95, which the UI does not show yet (ADR-007 adds MCSE and the outcome interval).
- GDS closeness in `GraphService` is not yet aligned with the weighted
  definition (`graph-math-reviewer` to check parity).

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Keep hop counts, perturb only weights | Produces zero variance by construction (the current bug) |
| `distance = −log(w / w_max)` | Defensible, but harder to explain; may be added later as an option |
| Remove Monte Carlo, report point estimates | Uncertainty is a core product promise; the fix is cheap |

## Consequences

- **Every number users see changes.** Results cached in Redis under the old engine must be
  invalidated: the cache key gains `engine_version` (ADR-014).
- Runtime per iteration increases (weighted Dijkstra, per-iteration betweenness). Must stay
  under the 2 s budget for 1k iterations on the 35-node seed graph; measured by a perf test.
- Existing seed-pinned tests that assert specific values are re-baselined, deliberately, in
  one PR.

## Acceptance Criteria

- [x] New test: on the standard fixture, `std > 0` for closeness, silo risk, betweenness delta
      and TTV (`TestStochasticTopology::test_every_metric_has_nonzero_spread`).
- [x] Property tests (hypothesis): a stronger edge is never longer; strengthening an edge never
      lowers closeness; closeness stays in [0, 1]; an isolated node scores 0.
- [x] Determinism test: two runs with the same seed produce identical `SimulationResult` JSON
      (apart from `result_id`), regardless of Neo4j return order.
- [x] Perf test: 1k iterations < 2 s on the 50-node fixture (≈ 1.3 s measured locally).
- [x] `.tex` and CLAUDE.md updated.
- [ ] Independent review with the `graph-math-reviewer` agent.
