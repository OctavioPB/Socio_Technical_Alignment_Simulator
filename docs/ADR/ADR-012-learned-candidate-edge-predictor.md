# ADR-012 — Learned Candidate Edge Predictor Replacing the Skill-Overlap Rule

**Date:** 2026-12-12  
**Status:** Accepted — implemented (engine 2.4.0, 2026-12-14); default switch pending evidence  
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

## Implementation notes (2026-12-14)

**What was built** ([simulation/edge_model.py](../../simulation/edge_model.py)):

- **Features (decision 1).** Only features a node without edges has: shared skills, skill
  Jaccard, the engineer's log degree, log strength, weighted closeness (ADR-006 lengths),
  seniority, log tenure and a tenure-known flag. Repository/domain overlap and timezone are not
  in the snapshot yet.
- **Model (decision 2).** L2 logistic regression fitted by Newton's method in NumPy, one model
  per team snapshot, fitted when the simulation runs (deterministic, about 0.05 s for 50
  members). LightGBM, SHAP and scikit-learn were **not** added: no new dependencies. For a
  linear model the per-feature contribution β_k·z_k is the exact linear-SHAP value, so
  decision 4 holds without `shap`.
- **Training scheme.** Edge hold-out in 5 parts: features recomputed on the graph without the
  held-out ties, positives = held-out ties, negatives = non-ties; large teams subsample
  negatives with weights. A first version left a whole node out. That leaks the label: a
  positive pair sees its partner's degree minus one, and the model learned a strongly *negative*
  degree effect (−0.83) on data with none. A test guards against it.
- **Monte Carlo (decision 3).** Each candidate tie is Bernoulli(p) per iteration. Its strength
  is max(1, Poisson(rate)) with the rate drawn from the team's Gamma prior (team mean count
  without one). Draws per call are fixed, so results are deterministic and common random
  numbers hold (`compare` marginal = `run`, tested). Pairs below p = 0.01 are not simulated.
- **Explanations (decision 4).** `candidate_edges[].top_features` (top 3 by |contribution|) in
  every result, with `edge_model` provenance (kind, config, coefficients).
- **Fallback (decision 5).** Below 50 team ties, `auto` uses the heuristic
  P = min(1, c·(shared + ½)·(degree + 1)^γ), γ = 0.5, capped at 8 expected ties. The scale c
  is set **once per team**, so that members taken as hypothetical candidates average the
  median degree. The first version scaled each candidate to the median. That gave every
  candidate the same expected degree and erased the "more overlap, more ties" signal: ΔR² over
  the team baseline fell from 0.26 to −0.02.
- **Not done.** Decision 6 (GDS link prediction) and decision 7 (group-balanced training,
  which needs ADR-018 group data). MLflow versioning waits for ADR-014. Up-weighting real hires'
  first-90-day ties needs enough hire-cohort data (ADR-008).

**Default.** `SIMULATION_EDGE_MODEL` stays `skill_overlap`, so results do not change and the
release-gate baseline is not regenerated. Every backtest report now includes the comparison
(`validation/edge_eval.py`, `metrics.edge_models`), so the monthly `stas_validation` DAG
measures the acceptance criteria on each real organisation.

**Evidence so far (synthetic only).** Synthetic folds, `compare_edge_models`:

| Data | Model | AUC | AUC-PR | Brier | ECE | Ties pred / obs |
|---|---|---|---|---|---|---|
| 60 hires, effect 2.5 (gate) | skill_overlap | 0.825 | 0.672 | 0.207 | 0.194 | 4.49 / 2.98 |
| | heuristic | 0.781 | 0.672 | 0.180 | 0.064 | 3.52 / 2.98 |
| | learned | 0.735 | 0.657 | 0.190 | 0.067 | 3.36 / 2.98 |
| 200 hires, effect 1.5 | skill_overlap | 0.769 | 0.558 | 0.234 | 0.230 | 4.39 / 2.76 |
| | heuristic | 0.747 | **0.590** | 0.185 | 0.072 | 3.31 / 2.76 |
| | learned | 0.680 | 0.524 | 0.199 | 0.061 | 3.18 / 2.76 |
| 200 hires, effect 0 (null) | skill_overlap | 0.510 | 0.311 | 0.367 | 0.383 | 4.64 / 2.62 |
| | heuristic | 0.512 | 0.316 | 0.275 | 0.199 | 3.55 / 2.62 |
| | learned | 0.502 | 0.313 | 0.247 | 0.155 | 3.26 / 2.62 |

Full backtest on the gate data, `skill_overlap` → `auto`:
- +90-day interval coverage: 48 % → 78 % (nominal 90 %);
- calibration slope: 1.51 → 0.47;
- Spearman: 0.71 → 0.52;
- ΔR² over the team baseline: 0.26 → 0.05.

How to read this:
1. The legacy rule over-predicts ties by about 50 % and is badly calibrated. The new models fix
   that, which is the main concern of the Context section.
2. The synthetic world generates hires' ties from skill overlap alone, exactly the legacy
   rule's ranking. So it can't show the new models ranking better. Their team-structure prior
   is pure noise there.
3. The *seed dataset* can't be used: the demo seeder ties every pair in a team
   (`REVIEWS_PR_OF` for all pairs), so it has no non-ties to predict.
4. A strength note: the legacy rule gave each tie strength Poisson(shared skills), usually 1–3,
   well below a typical team tie. With a typical-strength tie, predicted closeness can *rise*
   even though the predicted degree falls (50-member test team: degree 29 → 19,
   closeness 0.40 → 0.50). The Consequences section expected headline numbers to fall; that
   holds for degree, not necessarily for closeness.

### Simulator view (beta)

The deployment default stays `skill_overlap`. Recruiters see both models side by side instead:
- the simulator adds a "Two views" panel under each candidate's results;
- it re-runs the same candidate with `edge_model: "auto"` (1 000 iterations, seed 42);
- it shows the five most likely ties with their top contributions.

The optional `edge_model` request field picks the model for one request. Engines are cached per
kind in `apps/api/services/simulation_engine.py`. The panel says the view is not yet validated
on real hires.

On the seed dataset every pair in a team is tied. So the heuristic gives every engineer
P = 1, and the "most likely ties" all show 100 %. A real team graph doesn't do this.

## Acceptance Criteria

- [ ] Time-split AUC-PR beats the current skill-overlap rule on at least the seed dataset and one
      real organisation. Not met yet: synthetic only (tied at effect 2.5, better at 1.5); the
      seed dataset can't test it (complete graphs); the monthly DAG now measures it per
      organisation.
- [ ] Expected calibration error < 0.05 on held-out edges. Synthetic: 0.064 heuristic,
      0.061–0.067 learned (legacy 0.19–0.23).
- [x] Candidate edges are Bernoulli-sampled per iteration; covered by a determinism test.
- [x] Top-3 feature contributions stored per predicted edge (exact linear-SHAP values; no
      `shap` dependency).
