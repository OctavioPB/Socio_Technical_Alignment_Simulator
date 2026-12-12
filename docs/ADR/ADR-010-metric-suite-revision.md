# ADR-010 — Revised Metric Suite: Brokerage, Robustness, Truck Factor and Socio-Technical Congruence

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS3 — Metrics  
**Depends on:** ADR-006 (weighted distances), ADR-008 (file paths), ADR-009 (layers)

---

## Context

The current metrics are:

- closeness and betweenness deltas;
- **silo risk**, the change in average clustering;
- a **TTV heuristic**, `2 / C_C`;
- a **"bus factor"**: the count of engineers whose single removal drops mean closeness by more
  than 15 % (`_BUS_FACTOR_THRESHOLD` in `attrition_service.py`).

They have three weaknesses:

- **Silo risk is indirect.** A change in clustering does not directly measure whether a candidate
  bridges groups.
- **The bus factor is not a truck factor** in the software-engineering sense. It ignores code
  ownership, and the 15 % threshold is arbitrary.
- **Nothing measures "socio-technical alignment".** The product's name refers to the match
  between technical dependencies and communication (Cataldo & Herbsleb), and no metric computes it.

## Decision

All new metrics are pure functions in `simulation/` (no I/O), as `simulation/metrics.py` requires.

1. **Brokerage, replacing Δclustering as the headline silo metric:**
   - Burt's `constraint` and `effective_size` for the candidate (NetworkX `structuralholes`).
   - **Δmodularity** of a fixed partition (the team or sub-team labels, or Louvain on `G_base`
     frozen per snapshot): a direct measure of cross-group bridging.
   - Δclustering stays as a secondary metric for continuity.
2. **Diffusion-aware centrality:** current-flow closeness and current-flow betweenness, which count
   all paths rather than only shortest ones. Exposed alongside the geodesic versions.
3. **Robustness curve** (in `attrition_service.py`): remove engineers sequentially by targeted
   order and record the size of the largest component and the mean weighted closeness. Replaces
   the single 15 % threshold with an area-under-curve score.
4. **Avelino truck factor** (`simulation/truck_factor.py`), arXiv:1604.06766:
   - compute file authorship with Degree-of-Authorship from commits;
   - greedily remove the top authors until more than 50 % of files are orphaned.

   Needs `files_changed` per push (ADR-008). It is exposed as `truck_factor` and **replaces** the
   current `bus_factor` field after one release with both.
5. **Socio-technical congruence** (`simulation/congruence.py`):
   `C_R = T_A · T_D · T_Aᵀ`, where T_A is the developer×file assignment and T_D the file×file
   dependency matrix (from co-change). Congruence is the share of required coordination pairs that
   appear in the affinity graph.
   - For a candidate: the share of currently *uncovered* coordination pairs that their predicted
     edges would cover.
   - Presented as a **diagnostic, not a guarantee**: a 2021 longitudinal study (arXiv:2105.08198)
     found weaker effects than the original work.
6. **Group closeness** for candidate sets (multi-hire scenarios, ADR-012).

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Keep the 15 % bus-factor heuristic | Not comparable with the literature; the threshold is unjustified |
| Truck factor from Slack/Jira only | Truck factor is defined on code ownership; without paths it isn't one |
| Information centrality only | Current-flow is the same family, with better tooling in NetworkX |

## Consequences

- `SimulationResult` and `TeamRisk` gain fields. The API is versioned additively; `bus_factor` is
  deprecated before removal.
- Truck factor and congruence need GitHub file-level data and the CODEOWNERS / git-blame ingestion
  (ADR-008), which raises data-minimisation questions (paths only, never content: ADR-016).
- UI work: a brokerage panel, a robustness curve chart, a congruence heatmap.

## Acceptance Criteria

- [ ] Each metric has hand-computed tests on path, star and two-clique-bridge graphs.
- [ ] Truck factor reproduces the published value on at least one public repo from Avelino's dataset.
- [ ] Congruence equals 1.0 on a synthetic team where every required pair communicates.
- [ ] All metrics computed per Monte Carlo iteration, or explicitly marked deterministic.
