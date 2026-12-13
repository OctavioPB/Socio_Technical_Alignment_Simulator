# STAS predictive validation report — SYNTHETIC DATA (harness check, not evidence about people)

- Engine **2.3.0**, validation 1.0.0, 400 Monte Carlo iterations, seed 0
- Data source: `synthetic` · hires (folds): **60** · created 2026-12-13T07:17:28+00:00
- Graph model: `{"coefficients": {"help": 1.0, "pair": 2.0, "review": 1.0}, "tau_days": {"dependency": 90.0, "help": 90.0, "pair": 90.0, "review": 90.0}}`

## Power statement

60 hires have an observed +90-day outcome. Power to detect a correlation of r = 0.20 (two-sided, α = 0.05) is **33%**; 80 % power needs about 194 hires. Results below are therefore **underpowered**: intervals are wide and a null finding is not evidence of no effect.

## Candidate edges (who the hire actually worked with in the first 90 days)

| Metric | Estimate [95 % CI] | Reference |
|---|---|---|
| ROC AUC | 0.815 [0.773, 0.855] (n=60) | 0.5 = random |
| Average precision (AUC-PR) | 0.733 [0.652, 0.808] (n=60) | base rate 0.353 |
| Brier score | 0.208 [0.188, 0.229] (n=60) | lower is better |

507 hire–teammate pairs; intervals bootstrap hires, not pairs.

## Closeness after joining

| Day | Spearman ρ [95 % CI] | Observed inside predicted p5–p95 | Calibration slope |
|---|---|---|---|
| +30 | 0.684 [0.499, 0.809] (n=60) | 0.65 (nominal 0.90) | 0.910 |
| +60 | 0.715 [0.542, 0.830] (n=60) | 0.80 (nominal 0.90) | 1.267 |
| +90 | 0.721 [0.550, 0.834] (n=60) | 0.50 (nominal 0.90) | 1.499 |

**Gain over a team-only baseline** (mean closeness of the team at t0 (no candidate information)): baseline ρ = 0.280 [0.023, 0.502] (n=60); out-of-sample ΔR² of the STAS prediction = 0.261 [0.091, 0.496] (n=60). Team structure drives both predicted and observed closeness, so this — not the raw correlation — is the evidence that the *candidate* prediction adds information.

## Time to value

Ramp-up: first milestone (30/60/90 d) at which the hire's observed closeness reaches ramp_fraction × the median closeness of the team at t0; censored otherwise. 21 of 60 hires ramped up; Kaplan-Meier median n/a days. Spearman of predicted TTV with observed ramp-up days (ramped hires only): -0.059 [-0.479, 0.383] (n=21). Survival model: cox (one covariate: predicted closeness); log hazard ratio per unit predicted closeness 12.034 [2.254, 21.814] (n=60).

## Reliability (test-retest)

Predicted closeness on snapshots one week apart: ICC(2,1) 0.994 [0.990, 0.997] (n=60); Spearman 0.991 [0.983, 0.995] (n=60).

## Incremental validity over structured interviews

Out-of-sample ΔR² of STAS over the interview score for observed closeness at +90 d: 0.166 [0.057, 0.368] (n=60). If the interval includes 0, STAS has not been shown to add to the interview.

## Caveats

- Profiles taken from the current record instead of the hiring-time record: 0 (a leakage risk; excluded from claims).
- Folds passed the automated leakage check (no evidence dated at or after t0, no undated evidence, hire absent from the as-of graph).
- The observed outcomes are network positions, not job performance.
