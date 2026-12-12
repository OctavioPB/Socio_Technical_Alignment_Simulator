# ADR-019 — Predictive Validation Program: Backtesting, Shadow Mode and Calibration

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Science Lead, Product Lead  
**Workstream:** WS3/WS6 — Metrics and Compliance (long-running)  
**Depends on:** ADR-008 (temporal data, hire cohort), ADR-014 (run manifests)

---

## Context

STAS scores are a **selection procedure**. The SIOP Principles (2018) and SIOP's AI guidance
(2023) require evidence of predictive accuracy, reliability, fairness and auditable documentation.
The EU AI Act asks for accuracy metrics in the technical documentation (Art. 15, Annex IV).

No published study validates network-position-based hiring scores, so STAS must produce its own
evidence. Today three things are missing:

- the time-to-value formula (`2 / C_C`) is an uncalibrated heuristic;
- the time-decay τ (ADR-009) and the layer coefficients are guesses;
- no study compares predicted and observed outcomes.

Detecting r ≈ 0.20 at 80 % power needs about 190 hires. A single organisation won't reach that
quickly, so pooling across teams and organisations and using multilevel models is necessary, and
the limitation must be declared.

## Decision

A `validation/` package plus an Airflow DAG (`stas_validation`), running on the hire-cohort
data from ADR-008:

1. **Temporal backtest** for each past hire h with start date t₀:
   - rebuild `G_base` from telemetry strictly **before** t₀ (as-of query, ADR-008);
   - use only the profile information available at hiring time (no post-hire GitHub);
   - run the engine version under test, then compare predicted against observed:
     - candidate edges (AUC-PR, calibration);
     - weighted closeness at +30, +60 and +90 days;
     - TTV;
     - team silo and brokerage change.
   - **Leakage controls:** a time-split everywhere, frozen hyperparameters per fold, and an
     automated check that no event with `ts ≥ t₀` enters the features.
2. **Calibration:**
   - isotonic regression from predicted to observed Δcloseness;
   - a survival model (Cox or random survival forest) of time-to-ramp-up, replacing the `2 / C_C`
     TTV heuristic once there are at least 50 hires;
   - τ and layer-coefficient selection by backtest (ADR-009).
3. **Shadow mode** for new deployments: scores are computed and logged but **hidden** from the
   people deciding for a defined period, which avoids criterion contamination. Outcomes are
   collected through the hire cohort.
4. **Incremental validity:** where structured-interview scores are available, report ΔR² of STAS
   over them. The structured interview is the strongest single predictor in recent meta-analytic
   work (Sackett et al. 2022). If STAS adds nothing, the model card says so.
5. **Reliability:** test-retest stability of scores across consecutive snapshots (same candidate,
   snapshots a week apart). Unstable metrics are not shown as headline numbers.
6. **Causal sanity check** (later): an exposure-mapping / staggered difference-in-differences
   design (Aronow–Samii) with team-weeks as units and hire dates as events. It estimates the
   effect of hires on team metrics and checks the direction the simulator predicts.
7. **Release gate:** a new engine or model version ships only if its backtest metrics are no worse
   than the current version's, within tolerance. Results go into the model card (ADR-017).

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Online A/B tests between engine versions on live hiring | Ethically and legally inappropriate for a high-risk selection system |
| Validate only on synthetic data | Necessary for unit tests, insufficient as evidence |
| Wait for ~190 hires before any validation | Backtests on historical hires and test-retest checks can start as soon as ADR-008 data exists |

## Consequences

- Validity claims in marketing and UI copy are limited to what this program has demonstrated.
- Needs HRIS hire dates and, for incremental validity, deployers' interview scores, under
  data-processing agreements.
- Becomes the main consumer of ADR-008's historical data and of ADR-014's run manifests.

## Acceptance Criteria

- [ ] Backtest harness runs on seed data with an injected known effect and recovers it.
- [ ] Leakage check fails a deliberately leaky fold (test).
- [ ] First validation report (even with a small n) attached to the model card, with
      confidence intervals and an explicit power statement.
