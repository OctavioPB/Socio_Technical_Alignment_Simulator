# ADR-018 — Fairness Measurement, Network-Bias Mitigation and Bias-Audit Reporting

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Science Lead, Legal/Compliance  
**Workstream:** WS6 — Governance, Privacy & Compliance  
**Depends on:** ADR-012, ADR-013, ADR-016

---

## Context

STAS's main bias risk is **structural**, not a matter of explicitly using protected attributes:

- With homophily and unequal group sizes, centrality measures systematically under-rank the
  minority group (Karimi et al. 2018, Scientific Reports).
- Remote work made Microsoft's collaboration network more static and siloed, with roughly 25 %
  less cross-group collaboration time (Yang et al. 2021, *Nature Human Behaviour*).
  "Silo risk" can therefore encode work modality, disability or caring responsibilities.
- Part-time staff, people on leave, non-native speakers and people whose work happens in
  untracked channels are probably under-measured. This is a hypothesis, with no published
  measurement.
- The edge predictor (ADR-012) learns from a graph that already contains these patterns.
- The LLM extractor (ADR-013) may treat equivalent CVs differently.

Legally:

- the four-fifths rule and the Uniform Guidelines remain the US standard, even after the EEOC
  withdrew its AI guidance in Jan 2025;
- NYC LL144 requires impact ratios by sex and race/ethnicity (and intersections) in an annual
  independent audit;
- AI Act Art. 10 requires examining bias in training data.

## Decision

1. **Exposure normalisation (pipelines):** edge rates are normalised by *exposure*, meaning events
   per FTE-hour from HRIS working-time data. Leave periods are masked (ADR-016). Isolation is never
   inferred from absence.
2. **Null-model comparison (metrics):** for each team, centrality and brokerage values are also
   reported relative to a degree-preserving null model (configuration-model rewiring, 100 samples).
   This separates "structurally central" from "central because of high activity".
3. **Fair edge prediction:** group-balanced (FairWalk-style) sampling when training the ADR-012
   predictor, and a per-group calibration check.
4. **Extractor fairness:** counterfactual CV pairs (names and gendered or ethnic markers swapped)
   in the ADR-013 eval suite must yield equivalent skill profiles, within a tolerance.
5. **Separate demographic store:** self-reported demographic data, used **only** for auditing, sits
   in an isolated, access-controlled store. It is never a model feature, never joined in request
   paths, and is subject to k ≥ 5 (ADR-016).
6. **Bias-audit report generator** (an offline job plus an admin page) that produces:
   - selection/scoring rates and impact ratios by category and intersection, in the format NYC
     LL144 requires;
   - the four-fifths rule check, with exact tests (Fisher) where samples are small;
   - score distribution comparisons for the main metrics.

   Reports are versioned and attached to the model card (ADR-017). The **annual audit itself is
   done by an independent auditor**; STAS supplies the data and the tooling.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| "Fairness through unawareness" (just don't use protected attributes) | Network position is a proxy; it doesn't remove structural bias |
| Post-hoc score adjustment by group | Legally risky (US Title VII prohibits adjusting scores by group); mitigate at the data and model level instead |

## Consequences

- Needs HRIS working-time data and opt-in demographic data from deployers. The audit is only as
  good as that data, and the reports must say so.
- Null-model comparisons add compute; they run in workers (ADR-014).

## Acceptance Criteria

- [ ] Impact-ratio report generated on synthetic data with known disparities, and the
      disparities are detected.
- [ ] Counterfactual-CV test integrated in CI (ADR-013).
- [ ] Null-model-relative metrics exposed in `/analysis`.
- [ ] Leave masking verified: an engineer on leave for 4 weeks shows no isolation spike.
