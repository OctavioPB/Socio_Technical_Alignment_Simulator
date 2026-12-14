# ADR-007 — Bayesian Edge-Rate Uncertainty, Monte Carlo Error and Paired A/B Comparison

**Date:** 2026-12-12  
**Status:** Accepted — implemented in engine 2.1.0 (2026-12-12)  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS1 — Simulation Correctness  
**Depends on:** ADR-006

---

## Context

Even after ADR-006, the engine perturbs each edge as `w' ~ Poisson(w_observed)`. That treats the
observed count as the true rate. It ignores two things: how long the observation window was, and
overdispersion. Collaboration events are bursty (sprints, incidents), so the variance is larger
than the mean.

Three more gaps:

- There is no measure of the Monte Carlo error itself. With N = 1000, only ~50 samples sit beyond
  each of p5 and p95, so the tails are much noisier than the mean, and nothing tells the user.
- The A/B simulator ([SimulatorWorkspace](../../apps/web/app/simulate/SimulatorWorkspace.tsx))
  runs candidate A and candidate B as **independent** simulations. Team noise is not shared, so
  the difference between them is noisier than it needs to be. There is also no statement of
  "probability that A is better than B".

## Decision

1. **Gamma-Poisson (negative binomial) edge rates.** For each edge and layer (ADR-009),
   `y_ij ~ Poisson(λ_ij · T)` with `λ_ij ~ Gamma(α_layer, β_layer)`. The conjugate posterior is
   `Gamma(α + y_ij, β + T)`, where T is the observation window. Each iteration samples
   `λ_ij` from the posterior and then a count. Hyperparameters per layer and team are fitted
   offline (method of moments or empirical Bayes) in the `graph_rebuild` DAG and stored on the
   snapshot. No MCMC runs inside a request.
2. **Overdispersion check first.** The DAG logs the var/mean index per layer. If a layer is not
   overdispersed (index ≈ 1), it falls back to plain Poisson for that layer.
3. **Optional block bootstrap** (`simulation/bootstrap.py`): resample weeks of raw events from the
   event log (ADR-008) as a non-parametric cross-check. This is offline and diagnostic only.
4. **Monte Carlo standard error** (MCSE = s/√N) is reported for each metric's mean, plus a
   bootstrap MCSE for p5/p95. `MetricDistribution` gains `mcse: float`.
5. **Adaptive stopping.** `n_iterations` becomes a maximum. The engine stops early when the MCSE
   of the primary metric falls below a tolerance (default 0.005), checked every 100 iterations.
   The iterations actually used are reported.
6. **Common random numbers for A/B.** A new `SimulationEngine.compare(team, [candidates], seed)`
   uses the *same* per-iteration team perturbation for every candidate (the generator is indexed
   by iteration, not by candidate). It reports:
   - the paired difference distribution for each metric;
   - `P(A > B)` per metric;
   - for N candidates, `P(best)` per candidate.

   Exposed as `POST /simulation/compare`. **Antithetic variates are not combined with CRN**,
   because the combination can induce harmful negative cross-correlations (Kleijnen 1975).

## Implementation Notes (engine 2.1.0)

What was built, and where it departs from the decision above:

1. **Empirical Bayes in the engine, not in the DAG.** The snapshot does not yet carry layers
   (ADR-009), raw per-window counts or an observation window `T` (ADR-008). So
   `simulation/monte_carlo.py::fit_rate_prior` fits one `Gamma(a, b)` per run, by method of
   moments on the team's observed edge counts:
   - `a = μ² / (v − μ)` and `b = a / μ`, with one window (`T = 1`);
   - each iteration samples `λ_e ~ Gamma(a + y_e, b + 1)` and then `Poisson(λ_e)`.

   It is cheap: one vectorised call per iteration. When ADR-008/009 land, the hyperparameters
   move to the `graph_rebuild` DAG, per layer, with the real `T`. The fit is reported as
   `SimulationResult.rate_model` (`gamma_poisson` | `poisson`) and `rate_prior` (shape, rate,
   dispersion index, number of edges).
2. **Fallback rule.** Plain Poisson is used with fewer than 5 team edges or when `var ≤ mean`.
   The 10-engineer test fixture is *under*dispersed (mean 6.05, var 3.72) and falls back; the
   20- and 50-node fixtures are overdispersed and use Gamma-Poisson.
3. **Shrinkage moves means, not only spread.** The posterior mean `(a + y_e)/(b + 1)` pulls
   every team edge toward the team mean. Strong ties get weaker and weak ties stronger, so a
   candidate's mean closeness can shift slightly between engine 2.0 and 2.1 on overdispersed
   teams. This is the intended correction of an overconfident plug-in. Results carry
   `engine_version`, and 2.0 and 2.1 results must not be compared.
4. **Candidate edges stay Poisson** with the projected rate: there is no observation of the
   candidate to update a prior with. Uncertainty in the projection itself belongs to ADR-012.
5. **`w_ref` is computed from team counts only.** Engine 2.0 also used the candidate's
   projected edges. In 2.1 a candidate's result therefore does not depend on which other
   candidates it is compared with, and `compare()`'s marginal equals the stand-alone `run()`
   with the same seed.
6. **Adaptive stopping is opt-in** (`mcse_tolerance`, default `None`, accepted on `/run` and
   `/run-stream`). It is checked every 100 iterations, never before `min_iterations = 500`. It
   targets the MCSE of mean closeness, which converges much faster than p5/p95. A default
   tolerance of 0.005 would routinely stop at 500 and widen `percentile_mcse`. The early-stopped
   run is an exact prefix of the full run, and `n_iterations` / `n_iterations_requested`
   report both counts.
7. **Betweenness subsampling uses a fixed stride** `ceil(N / K)` instead of `K` evenly spaced
   positions. This keeps the subsample consistent with early stopping and shared across
   candidates.
8. **CRN mechanics.** Each iteration has its own generator. The engine draws the team counts,
   saves `bit_generator.state`, and restores it before each candidate's edge draw. The
   team-only quantities (team clustering and team betweenness) are computed once per iteration
   and shared. Two candidates take ≈ 2.2 s, against ≈ 2.8 s for two separate runs.
9. **API and UI.**
   - `POST /simulation/compare` takes 2–5 candidates. It returns 422 on duplicate ids, or when
     `n_iterations × candidates > 2000`, because the call is synchronous.
   - The A/B screen keeps its two progress streams. Once both finish, it calls `/compare` and
     `ComparisonPanel` shows `P(A better)` per metric; ties count half.
   - The betweenness Δ row is now lower-is-better, consistent with the engine's
     `METRIC_DIRECTIONS`.
   - `SimulationResultsPanel` shows the p5–p95 outcome range and, separately, the mean's
     95 % CI with its MCSE.
10. **Deferred:** the block bootstrap (decision 3) needs the event log of ADR-008, and moves
    there. A streaming `/compare` can replace the two streams if the 2000-iteration budget
    becomes limiting.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Full hierarchical model in PyMC per request | Seconds to minutes per fit; conjugate posterior gives the same predictive cheaply |
| Weighted SBM edge model (graph-tool) | Better long-term (see ADR-012 "later"), but conda-only and heavier |
| Fixed N = 10 000 instead of MCSE | Wastes compute on easy cases, still hides the tail error |

## Consequences

- The snapshot model must carry the observation window `T`, the per-layer hyperparameters and,
  per edge, the raw count (not only the summed weight).
- The UI shows MCSE next to the intervals, and `P(A > B)` in `ComparisonPanel`.
- The A/B flow changes from two streams to one comparison stream.

## Acceptance Criteria

- [x] A test with a synthetic overdispersed layer: NB posterior predictive interval coverage is
      ≥ 90 % on held-out weeks (simulated data)
      (`TestRatePrior::test_posterior_predictive_interval_coverage`).
- [x] CRN test: on a fixture with A = B, the paired difference is exactly 0 in every iteration
      (`TestPairedComparison::test_identical_candidates_differ_by_exactly_zero`).
- [x] Variance-reduction test: with CRN, var(A − B) is lower than with independent runs on the
      standard fixture (`TestPairedComparison::test_common_random_numbers_reduce_variance`).
- [x] `MetricDistribution.mcse` populated; adaptive stopping covered by tests
      (`TestMonteCarloError`, including the prefix property).
- [x] `POST /simulation/compare` covered by API tests (`tests/test_simulation_compare_api.py`).
- [x] `.tex` updated (Gamma-Poisson, paired comparison, MCSE, adaptive stopping).
- [ ] Independent review with the `graph-math-reviewer` agent.
