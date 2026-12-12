# ADR-012 — Learned Candidate Edge Predictor Replacing the Skill-Overlap Rule

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS4 — AI & Machine Learning  
**Depends on:** ADR-006, ADR-008, ADR-009; benefits from ADR-013 (skill linking)

---

## Context

`_compute_candidate_edges` in [simulation/monte_carlo.py](../../simulation/monte_carlo.py)
connects the candidate to **every** engineer who shares at least one skill, with weight equal to
the number of shared skills. In the standard fixture this makes the candidate adjacent to everyone,
which yields `closeness = 1.0`. The rule probably inflates the closeness gain of any candidate, and
it is the single largest modelling assumption in the product.

The existing graph already gives free, self-supervised labels: existing edges are positives, and
held-out non-edges are negatives. No hiring-outcome data is needed to train an edge predictor.

## Decision

1. **Pairwise edge model** (`simulation/edge_model.py`): for each (candidate, engineer) pair,
   predict `P(edge)` per affinity layer and the expected count, using **only features available
   for a node with no edges**:
   - soft skill overlap (ADR-013) and seniority difference;
   - the engineer's degree and weighted closeness (a preferential-attachment prior);
   - repository and domain overlap from the candidate's GitHub profile;
   - the engineer's tenure, and timezone overlap when known.
2. **Model:** logistic regression as the baseline, then LightGBM. Trained per organisation on
   10–20 % held-out existing edges, with time-split validation (train on edges before t, test on
   edges formed after t), using ADR-008 timestamps.
   - Once the hire cohort has data (ADR-008), positives from **real new hires' first-90-day edges**
     are up-weighted: those are the exact target.
3. **Into the Monte Carlo:** each iteration draws each candidate edge as `Bernoulli(p_ij)` and its
   count from the rate model of ADR-007. This adds genuine topological uncertainty about the
   candidate, which is distinct from team noise.
4. **Explanations:** `shap.TreeExplainer` per predicted edge ("predicted to review with Alice
   because both maintain the Kafka consumers"), surfaced in the UI and stored with the run for the
   decision log (ADR-017).
5. **Fallback:** while an organisation has fewer than ~50 edges, use a calibrated heuristic
   (skill overlap × degree prior with a hard cap on candidate degree), clearly labelled as such.
6. **Scale path:** above `SIMULATION_GDS_THRESHOLD`, the Neo4j GDS link-prediction pipeline (node
   property steps + Hadamard/cosine features + LR/RF/MLP) is acceptable. It is a **beta**
   feature and undirected only, so it is behind a flag.
7. **Fairness constraint:** the predictor is trained with group-balanced sampling (FairWalk-style)
   and audited per ADR-018, because homophily makes centrality-based priors under-rank minority
   groups (Karimi et al. 2018).

## Out of Scope (for now)

- Inductive cold-start GNNs (GraphSAGE + Cold Brew / NodeDup / LEAP). These are only worth it
  once many team graphs are pooled; unlikely to beat a well-built GBM at 10–500 nodes.
- Temporal GNNs (TGN/TGAT). TGB benchmarks show recency heuristics are hard to beat.
- A weighted nested SBM (graph-tool) as the attachment model. It is statistically stronger, but
  conda-only. Revisit as an offline benchmark.

## Consequences

- New dependencies: `lightgbm`, `shap`, `scikit-learn`. Models are versioned in MLflow (ADR-014).
- Predicted candidate degree drops sharply versus today. **Expected headline numbers will fall**,
  and that must be communicated as a correction, not a regression.
- Calibration (reliability diagram) becomes a release gate for each model version.

## Acceptance Criteria

- [ ] Time-split AUC-PR beats the current skill-overlap rule on at least the seed dataset and one
      real organisation.
- [ ] Expected calibration error < 0.05 on held-out edges.
- [ ] Candidate edges are Bernoulli-sampled per iteration; covered by a determinism test.
- [ ] SHAP top-3 features stored per predicted edge.
