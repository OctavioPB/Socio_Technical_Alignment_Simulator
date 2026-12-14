# ADR-010 — Revised Metric Suite: Brokerage, Robustness, Truck Factor and Socio-Technical Congruence

**Date:** 2026-12-12  
**Status:** Accepted (implemented, engine 2.3.0)  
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

- [x] Each metric has hand-computed tests on path, star and two-clique-bridge graphs
  (`simulation/tests/test_brokerage.py`, `test_robustness.py`, `test_truck_factor.py`,
  `test_congruence.py`).
- [x] Truck factor reproduces the published value on at least one public repo from Avelino's
  dataset: jashkenas/backbone = 2 and less/less.js = 1, from their git logs up to 2015-07-15
  (frozen, pseudonymised fixtures; `TestPublishedValues`).
- [x] Congruence equals 1.0 on a synthetic team where every required pair communicates.
- [x] All metrics computed per Monte Carlo iteration, or explicitly marked deterministic
  (see note 2).

## Implementation Notes

1. **Modules.** `simulation/brokerage.py` (constraint, effective size, frozen-partition
   Δmodularity, current-flow closeness/betweenness, group closeness),
   `simulation/robustness.py`, `simulation/truck_factor.py`, `simulation/congruence.py`; dense
   kernels in `simulation/kernels.py`, equal to the references in `test_kernels.py` (hypothesis,
   connected and disconnected graphs). Maths: `docs/math/closeness_centrality.tex` §ADR-010.
2. **Per iteration vs deterministic.** Per Monte Carlo iteration: constraint, effective size,
   Δmodularity, current-flow closeness and congruence coverage; current-flow betweenness delta
   on the betweenness stride (reported `n_samples`). Deterministic: robustness curve, truck
   factor, team congruence (structural facts of the observed graph/log). All new paired metrics
   join `compare()`'s P(A better) / P(best) under common random numbers.
3. **Strength roles.** Constraint and modularity use the saturated strength `w_norm`
   (as clustering does); current-flow uses it as a conductance, so an edge's resistance is the
   ADR-006 length at alpha = 1 and current-flow closeness equals geodesic closeness on trees.
   It can exceed 1 (parallel paths), unlike Wasserman-Faust closeness.
4. **Δmodularity.** The partition is Louvain (seed 0) on the base team graph, nodes in canonical
   order, frozen per snapshot. The candidate joins the community that maximises Q (one Louvain
   move, closed form), with the singleton preferred on ties; nobody else moves. Isolated → 0.
5. **Truck factor fidelity.** Counting rules follow the reference tool (aserg-ufmg/Truck-Factor):
   the creating commit is neither a delivery nor an acceptance; creators bypass the absolute
   DOA threshold; renames carry history; deleted files leave; stop when coverage < 50 %.
   Ties between top authors are broken by id (the tool uses hash-map order).
   `python -m simulation.scripts.truck_factor_git <repo> --before <date>` runs it on any clone.
   **STAS data limits:** push events carry no per-file status, so "created" means first seen in
   STAS's log and deleted files are not removed; vendored paths are dropped by glob, not Linguist.
6. **Congruence.** T_D = identity + co-change (≥ 2 commits; commits touching > 30 files skipped);
   BLOCKS_TICKET_OF pairs are added as requirements (they are a dependency, never an affinity tie,
   ADR-009). Window: `CONGRUENCE_WINDOW_DAYS` (180). The candidate's coverage counts uncovered
   pairs it would be tied to on both ends (a two-step coordination path) — a diagnostic only.
   `GET /analysis/teams/{team_id}/congruence` returns the value and the 50 strongest gaps.
7. **API.** `SimulationResult` gains `constraint`, `effective_size`, `modularity_delta`,
   `current_flow_closeness`, `current_flow_betweenness_delta`, `team_congruence`,
   `n_coordination_gaps`, `congruence_coverage` (all optional; None on older results).
   `TeamRisk` gains `robustness` and `truck_factor`; `bus_factor` is kept and deprecated for one
   release. The simulation service loads coordination requirements (commit log + ticket blocks)
   into the snapshot before running.
8. **Performance.** The new per-iteration kernels add ≈ 0.3 ms per iteration on 50 nodes;
   modularity uses the closed-form move, Laplacian inversion skips the component search when the
   candidate's Dijkstra shows the graph is connected, and Dijkstra now runs on the symmetric
   matrix as a directed graph (no SciPy symmetrisation). The 1 000-iteration / 50-node contract
   (< 2 s) still holds.
9. **UI.** The risk page shows the truck factor (bus factor only as a labelled legacy fallback
   without commit data), the robustness curve (hover, table view, validated palette) and
   congruence with its top gaps; simulator results and the A/B comparison show constraint,
   Δmodularity, flow closeness and brokered gaps.

### Open items

- [ ] PR review events still carry no files (`files_changed: []`); enrich them from the GitHub
  API so reviews contribute to T_A.
- [ ] Group closeness is implemented and tested but not wired: it waits for multi-hire scenarios
  (ADR-012).
- [ ] Remove `bus_factor` from `TeamRisk` in the next release.
- [ ] graph-math-reviewer review of the new metrics.
