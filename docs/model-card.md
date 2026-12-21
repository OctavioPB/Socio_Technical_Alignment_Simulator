# STAS model card

**Engine:** 2.4.0 · **Validation harness:** 1.0.0 · **Last updated:** 2026-12-13

> Only the validation section is written. Intended use, out-of-scope use, human oversight,
> fairness audit and data-protection sections are pending ADR-015, ADR-016, ADR-017 and ADR-018.
> Until those exist, this card must not be used as conformity documentation.

## Intended use (pending ADR-015 / ADR-017)

_Pending._

## Validation (ADR-019)

### Evidence status

| Evidence | Status |
|---|---|
| Backtest on real hires | **None yet.** The harness, data loader and monthly DAG (`stas_validation`) are in place. Reports appear in `GET /admin/validation/latest` once a tenant has hires older than 90 days with a hire-cohort record (ADR-008). |
| Synthetic harness check | Done. Report: [validation/synthetic-effect2.5-20261213.md](validation/synthetic-effect2.5-20261213.md). |
| Shadow mode | Not started (oversight design belongs to ADR-017). |
| Causal check (difference-in-differences) | Not started. |

**No claim about people can be made from this card yet.** The only report so far is on
synthetic data. It shows that the harness recovers an effect planted on purpose, and that it
finds nothing when there is nothing to find. It says nothing about whether STAS predicts
anything in a real team.

### How validation works

For every past hire with start date t₀, `validation.run` does the following:

1. It rebuilds the team graph from interactions dated strictly before t₀. This is an as-of
   snapshot with a 365-day window.
2. It inserts the hire using the skill profile recorded at hiring time.
3. It runs the engine version under test.
4. It compares the prediction with what was observed afterwards:
   - who the hire actually worked with in the first 90 days;
   - closeness at +30, +60 and +90 days (`:HireCohortObservation`);
   - ramp-up time.

An automated leakage check stops the run if a fold contains any of the following:
- evidence dated at or after t₀;
- undated evidence;
- the hire already present in the snapshot;
- a snapshot whose `as_of` is not before t₀.

Profiles that are not from hiring time are counted and excluded from claims.

The report covers:
- **Edges:** ROC AUC, AUC-PR and Brier score.
- **Closeness:** Spearman correlation, interval coverage and calibration slope.
- **Team baseline:** out-of-sample ΔR² over a baseline that uses only the team (no candidate
  information). Team structure drives both predicted and observed closeness, so the raw
  correlation alone is not evidence.
- **Ramp-up:** Kaplan–Meier curve, plus a Cox model once n ≥ 50.
- **Reliability:** ICC(2,1) between snapshots a week apart.
- **Incremental validity:** ΔR² over the structured-interview score.
- **Power:** an explicit power statement.

Every estimate carries a 95 % bootstrap interval over hires.

### Synthetic harness check (2026-12-13, 60 simulated hires, planted effect 2.5)

| Metric | Estimate [95 % CI] |
|---|---|
| Candidate-edge ROC AUC | 0.815 [0.773, 0.855] |
| Candidate-edge AUC-PR (base rate 0.353) | 0.733 [0.652, 0.808] |
| Closeness at +90 d, Spearman ρ | 0.721 [0.550, 0.834] |
| Team-only baseline, Spearman ρ | 0.280 [0.023, 0.502] |
| Out-of-sample ΔR² over team baseline | 0.261 [0.091, 0.496] |
| Test-retest ICC(2,1) | 0.994 [0.990, 0.997] |
| ΔR² over interview score | 0.166 [0.057, 0.368] |
| Power for r = 0.20 at n = 60 | 33 % (194 hires needed for 80 %) |

On a world with no planted effect, the edge-AUC interval contains 0.5 and the ΔR² interval
contains 0. The test suite checks this (`tests/validation/test_backtest.py::TestNullWorld`).

### Known weaknesses the harness already exposes

These were found on synthetic data. They are defects of the engine's uncertainty and
time-to-value outputs, not of the data:

1. **Prediction intervals are too narrow.** Observed +90-day closeness falls inside the
   predicted p5–p95 band for 50 % of hires against 90 % nominal; it is 65 % at +30 days.
   The Monte Carlo interval captures uncertainty about telemetry counts. With the default
   `skill_overlap` edge model it does not capture uncertainty about which ties a new hire will
   form. Until that is fixed, do not present the interval as "90 % likely". The ADR-012 edge
   models draw each candidate tie as Bernoulli(p): with `auto`, coverage at +90 days rises to
   78 % on the synthetic gate data, but the closeness ranking weakens (see the next section).
2. **Closeness is miscalibrated.** The calibration slope at +90 days is 1.50, against 1.0 for
   perfect calibration: the engine compresses differences between candidates. An isotonic map
   is fitted and reported (`isotonic_map_day_90`), but the engine does not apply it yet.
3. **Time-to-value is not validated.** On ramped-up hires, the `2 / C_C` heuristic does not
   correlate with observed ramp-up days: ρ = −0.06 [−0.48, 0.38], n = 21. A Cox model on
   predicted closeness does separate fast and slow ramp-up. Treat TTV as a rough indication
   until a survival model fitted on real hires replaces it (ADR-019 §2).

### Release gate

`python -m validation.gate` compares a candidate engine's synthetic backtest with
`validation/baselines/synthetic.json`. A drop of more than 0.02 in any gated metric fails the
gate. The gated metrics are edge AUC, AUC-PR, Brier, +90-day Spearman, ΔR² over the baseline,
and ICC. `tests/validation/test_backtest.py::TestGate` runs it in CI.

### Candidate edge model (ADR-012)

`SIMULATION_EDGE_MODEL` chooses how the candidate's ties are predicted. The default is still
the legacy rule (`skill_overlap`): it ties the candidate to every engineer sharing a skill, so
it over-predicts the number of ties by about 50 %. Each backtest report compares the models in
`metrics.edge_models`. Synthetic gate data (60 hires, effect 2.5):

| Model | Edge AUC | AUC-PR | Brier | ECE | Predicted / observed ties |
|---|---|---|---|---|---|
| `skill_overlap` (default) | 0.825 | 0.672 | 0.207 | 0.194 | 4.49 / 2.98 |
| heuristic (`auto` on small teams) | 0.781 | 0.672 | 0.180 | 0.064 | 3.52 / 2.98 |
| learned (logistic, edge hold-out) | 0.735 | 0.657 | 0.190 | 0.067 | 3.36 / 2.98 |

The new models are far better calibrated. They rank ties worse here, but this synthetic world
generates hires' ties from skill overlap alone, which is exactly the legacy rule. Neither has
yet been compared on a real organisation's hires.

The simulator shows the predictive model (`auto`) as a beta view next to the default for each
candidate. The default used everywhere else is unchanged.

## Fairness (pending ADR-018)

_Pending._

## Human oversight (pending ADR-017)

_Pending._
