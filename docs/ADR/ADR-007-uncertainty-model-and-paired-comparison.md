# ADR-007 — Bayesian Edge-Rate Uncertainty, Monte Carlo Error and Paired A/B Comparison

**Date:** 2026-12-12  
**Status:** Proposed  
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

- [ ] A test with a synthetic overdispersed layer: NB posterior predictive interval coverage is
      ≥ 90 % on held-out weeks (simulated data).
- [ ] CRN test: on a fixture with A = B, the paired difference is exactly 0 in every iteration.
- [ ] Variance-reduction test: with CRN, var(A − B) is lower than with independent runs on the
      standard fixture.
- [ ] `MetricDistribution.mcse` populated; adaptive stopping covered by a test.
