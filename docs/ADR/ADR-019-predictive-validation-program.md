# ADR-019 — Predictive Validation Program: Backtesting, Shadow Mode and Calibration

**Date:** 2026-12-12  
**Status:** Accepted (implemented: backtest, calibration report, release gate; shadow mode and causal check open)  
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

- [x] Backtest harness runs on seed data with an injected known effect and recovers it.
      `TestRecoversInjectedEffect` (effect recovered) and `TestNullWorld` (nothing found when
      nothing was planted).
- [x] Leakage check fails a deliberately leaky fold (test). `TestLeakage` covers six kinds of
      leak, plus `run_backtest` refusing a leaky fold.
- [x] First validation report (even with a small n) attached to the model card, with
      confidence intervals and an explicit power statement:
      [model-card.md](../model-card.md) and
      [validation/synthetic-effect2.5-20261213.md](../validation/synthetic-effect2.5-20261213.md).
      It is synthetic and labelled so; no real hires yet.

## Implementation Notes

1. **Package.** `validation/`:
   - `stats.py`: metrics implemented with NumPy and SciPy only, no new dependency. AUC, AP,
     Brier, correlations with Fisher-z CIs, power, bootstrap, isotonic (PAV), ICC(2,1),
     closed-form LOO R² and ΔR², Kaplan–Meier, and a one-covariate Breslow Cox model.
   - `backtest.py`: `Fold`, the leakage check and `run_backtest`.
   - `synthetic.py`: seed data with a known effect.
   - `data.py`: folds from Neo4j.
   - `report.py`: JSON and Markdown output.
   - `gate.py`: release gate.
   - `baseline.py`: synthetic baseline.
   - `run.py`: CLI.
2. **Leakage is checked, not assumed.** `check_leakage` runs on every fold before any
   prediction. Any of the following fails the run:
   - snapshot `as_of ≥ t₀`, or `known_at > t₀`;
   - an edge whose `last_ts` is missing or ≥ t₀;
   - the hire present in the snapshot;
   - a candidate-id collision.

   The same checks apply to the retest snapshot. To make edge dating possible, the loader
   always uses a 365-day window, so undated `baseline_count` ties are excluded (ADR-008).
3. **Business time, optionally system time.** The as-of snapshot uses event time.
   `known_at = t₀` is optional (`system_time=True`). Most history reaches STAS by backfill
   after t₀, and filtering on recording time would leave the snapshot empty. The leakage
   guarantee is about *when things happened*, which business time controls. System time is
   for auditing what a past prediction actually saw.
4. **Team-only baseline.** Under a null world, raw predicted-vs-observed closeness correlated
   at about 0.28, because team size and density drive both. The report therefore leads with
   **out-of-sample (LOO) ΔR²** over a team-only predictor: the team's mean closeness at t₀.
   In-sample ΔR² is ≥ 0 by construction and was rejected.
5. **Ramp-up definition.** A hire has ramped up at the first milestone (30/60/90 d) where
   observed closeness reaches the team's median closeness at t₀; hires that never do are
   censored. A fixed threshold (0.5) produced almost no events.
6. **Survival model.** Cox on predicted closeness is fitted only for n ≥ 50; below that the
   report shows Kaplan–Meier and keeps the `2/C_C` heuristic. A random survival forest was
   not built: it is not justified at these sample sizes.
7. **τ selection.** `data.load_folds` runs `simulation.multiplex.tau_backtest` per fold and
   reports `tau_selection` (mean AUC by τ, best τ). This closes ADR-009's open item for a
   τ backtest report. τ is reported, not changed automatically.
8. **Release gate.** `validation/baselines/synthetic.json` holds the synthetic gate run:
   60 hires, effect 2.5, 100 iterations, 200 bootstrap samples, seed 0. The baseline omits
   `created_at`. `TestGate` fails CI if the current engine is more than 0.02 worse on any
   gated metric. Regenerate it only deliberately (`python -m validation.baseline`), in the
   same PR as the engine change that justifies it.
9. **Operations.**
   - DAG `stas_validation` runs monthly (1st, 05:00 UTC) via BashOperator. It mounts
     `simulation/`, `validation/` and `apps/` read-only at `/opt/airflow/stas`, does not retry,
     and has been verified in the `apache/airflow:2.8.0-python3.11` image.
   - Each run writes `<org>-YYYYMMDD.{json,md}` and a `:ValidationReport` node.
   - `GET /admin/validation/latest` (admin) returns the tenant's latest report. Another
     tenant's report is a 404.
10. **Manifest.** ADR-014 is not implemented, so each report embeds a lightweight manifest:
    - engine and validation versions;
    - the multiplex config (coefficients, τ);
    - iterations, seed and bootstrap settings;
    - the ramp definition, data source and creation time.

## Findings from the first (synthetic) report

These are defects found in the engine's outputs, recorded here so they are not lost:

- **Interval coverage.** The p5–p95 band covers 0.65 / 0.80 / 0.50 of observed closeness at
  30 / 60 / 90 days, against 0.90 nominal. The Monte Carlo interval represents count noise,
  not uncertainty about which ties form. Follow-up: ADR-012 (learned edge predictor).
- **Calibration.** The slope at day 90 is 1.50, so the engine compresses differences between
  candidates. The isotonic map is reported but not applied.
- **TTV.** The `2/C_C` heuristic does not correlate with observed ramp-up days
  (ρ = −0.06, n = 21 ramped hires). Predicted closeness does work as a Cox covariate.

## Open Items

- Shadow mode (§3). Hiding scores from deciders is an oversight control and belongs to ADR-017.
- Causal difference-in-differences check (§6), once several hires per team exist.
- Observed change in team silo and brokerage after a hire: the cohort records closeness only.
- Apply the isotonic map and the Cox TTV model in the engine once fitted on real hires. A
  synthetic fit must never be shipped.
- Multilevel pooling across teams and organisations, needed to approach n ≈ 194.
- Replace the embedded manifest with ADR-014 run manifests.
- Per-fold frozen hyperparameters: today τ and the coefficients are global config, so they
  are frozen by construction.
