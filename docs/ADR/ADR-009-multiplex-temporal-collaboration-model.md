# ADR-009 — Multiplex, Time-Decayed Collaboration Model

**Date:** 2026-12-12  
**Status:** Accepted — implemented in engine 2.2.0 (2026-12-12)  
**Deciders:** Engineering Lead, Data Science Lead  
**Workstream:** WS2 — Temporal Graph Data  
**Depends on:** ADR-008

---

## Context

`_build_base_graph` in [simulation/monte_carlo.py](../../simulation/monte_carlo.py) and `_to_nx`
in [attrition_service.py](../../apps/api/services/attrition_service.py) sum the four relationship
types into one undirected weight:

- `REVIEWS_PR_OF`
- `RESOLVES_DOUBT_FOR`
- `BLOCKS_TICKET_OF`
- `PAIR_PROGRAMS_WITH`

That causes two problems:

- **`BLOCKS_TICKET_OF` is a dependency, not an affinity.** Being blocked by someone counts as a
  positive tie, the same as pairing with them.
- **Collapsing layers changes node rankings.** De Domenico et al. (arXiv:1311.2906) show that
  merging a multilayer network into one weighted graph generally produces relevant differences in
  how nodes rank. "Versatility" centrality predicts diffusion better than per-layer or merged
  rankings (Nature Comms 6:6868).

All interactions also weigh the same regardless of age. A review from 18 months ago counts as much
as one from last week.

## Decision

1. **Four explicit layers** in a new `simulation/multiplex.py`:

   | Layer | Source | Role |
   |---|---|---|
   | `review` | REVIEWS_PR_OF | Knowledge flow (affinity) |
   | `help` | RESOLVES_DOUBT_FOR | Knowledge flow (affinity) |
   | `pair` | PAIR_PROGRAMS_WITH | Strong affinity |
   | `dependency` | BLOCKS_TICKET_OF | Coordination requirement (**not** affinity) |

2. **Affinity graph** = weighted sum of `review`, `help` and `pair`, with per-layer coefficients
   in config (default 1 / 1 / 2). It feeds closeness, betweenness and clustering (ADR-006). The
   `dependency` layer feeds only the coordination and congruence metrics (ADR-010).
3. **Exponential decay:** `w_ij(t) = Σ_events exp(−(t − t_e) / τ_layer)`, with a default τ of one
   quarter (90 days), configurable per layer. Computed in the `graph_rebuild` DAG from the event
   timestamps (ADR-008).
   - τ is a **hypothesis**: no source validates a specific value. It is tuned by backtest
     (ADR-019), comparing τ ∈ {30, 90, 180, ∞} on how well it predicts next-quarter edges.
4. **Multiplex diagnostics** (read-only, in `/analysis`): per-layer degree, and versatility
   (PageRank on the supra-adjacency matrix) to flag people whose importance is invisible in the
   merged graph.
5. **Temporal reachability** (Holme & Saramäki, time-respecting paths), as a deterministic
   diagnostic: "how many days does information from X take to reach Y". It is the quantity TTV is
   meant to approximate, and it is used for TTV calibration in ADR-019.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Keep summing, just drop `BLOCKS_TICKET_OF` | Loses a real signal; it belongs in congruence |
| Sliding hard window (last 90 days) | Discontinuities at the window edge; decay is smooth and has one parameter |
| Temporal GNN (TGN/TGAT) | Benchmarks (TGB, arXiv 2307.01026) show simple recency heuristics are hard to beat at this scale |

## Consequences

- Affinity weights shrink for stale ties, so long-tenured but now-inactive collaborators matter
  less. That needs to be stated in the UI and the model card.
- Layer coefficients and τ become versioned model parameters in the run manifest (ADR-014).
- `attrition_service.py` and the simulation engine share one graph builder instead of two.

## Implementation Notes (engine 2.2.0)

1. **One builder.** `simulation/multiplex.py::affinity_graph(snapshot, config)` builds the
   graph for the Monte Carlo engine (`SimulationEngine(multiplex=…)`), attrition and risk
   (`attrition_service._to_nx`), and the in-process centrality endpoint
   (`graph_service._compute_centrality_networkx`). It replaced three copies of the summing
   code.
   - The centrality endpoint also passed collaboration strength as NetworkX `weight=` to
     betweenness, against ADR-006. It now uses ADR-006 lengths like the other two.
   - Its `degree` now counts affinity ties only.
2. **Layers and coefficients.** review / help / pair with coefficients 1 / 1 / 2; dependency
   never enters the affinity graph, and an edge with zero affinity is absent (never weight 0).
   Configured with `GRAPH_LAYER_COEFFICIENTS`; `MultiplexConfig` rejects a coefficient for
   `dependency`.
3. **Decay, computed at read time (deviation).** The ADR planned to compute decayed weights in
   the `graph_rebuild` DAG and store them. Instead, `GraphService` computes them in Cypher
   from the ADR-008 interaction log whenever it builds a snapshot:
   `Σ exp(−(ref − ts)/τ_type)` with `ref` = now for the current view, or `as_of` for
   historical snapshots.
   - Why: nothing to keep in sync, τ stays a pure model parameter (changing it needs no
     rebuild), and as-of snapshots decay from their own date.
   - The result is `GraphEdge.decayed_weight`; `weight` stays the raw count.
   - τ is 90 days for every layer by default (`GRAPH_DECAY_TAU_DAYS`; 0 disables decay).
     `MultiplexConfig` already accepts a τ per layer.
4. **Baselines.** Pre-log history (ADR-008 baseline) has no individual timestamps.
   - Legacy baselines decay as if all their events happened at `baseline_last_event_at`.
     This is an upper bound on their strength.
   - Seed baselines are synthetic "current state" and do not decay.
   - A relationship with neither log nor baseline (unmigrated data) keeps `decayed_weight`
     null, so consumers use the raw weight rather than dropping the edge.
5. **Engine semantics.** A decayed strength is an effective count over a window of about τ
   (for a steady rate λ, s → λτ). The Gamma-Poisson model of ADR-007 samples it unchanged, so
   stale ties are more often sampled at 0 and disappear.
   - Results record `layer_coefficients`, plus `decay_tau_days` when the snapshot's edges
     were decayed. `ENGINE_VERSION` is 2.2.0.
   - The UI says that recent collaboration weighs more and that blocks are excluded.
6. **Diagnostics (read-only, any role):**
   - `GET /analysis/teams/{id}/multiplex` returns, per engineer, ties and strength per layer
     and versatility next to merged PageRank.
     - Versatility is PageRank (d = 0.85) on the supra-adjacency matrix of the non-empty
       layers, with inter-layer coupling ω = mean intra-layer weight (scale invariant).
     - `hidden_importance` marks the top quartile by versatility that is not top quartile by
       merged PageRank.
     - With one layer it equals `networkx.pagerank` (tested).
   - `GET /analysis/teams/{id}/reachability?source_id=&since=&until=` returns the earliest
     arrival over time-respecting paths of logged review/help interactions. Contacts work
     in both directions, and same-instant contacts chain. The default window is the last
     90 days.
7. **τ backtest helper.** `multiplex.tau_backtest(contacts, nodes, cutoff, horizon_days, taus)`
   scores τ ∈ {30, 90, 180, ∞} by the ROC AUC of decayed strength at a cutoff for predicting
   which pairs interact in the next quarter. Producing the report on real data is left to the
   ADR-019 harness.
8. **Hire cohort aligned (ADR-008).** `HireCohortOperator` milestone graphs now use decayed
   affinity strengths (τ 90 d, same coefficients, blocks excluded) instead of a 90-day hard
   window. Metric version: `closeness-wf-adr006-affinity-decay-adr009-v2`.
9. **Not done.** Pairing has no event source yet: `PAIR_PROGRAMS_WITH` comes only from seeds
   or legacy data. Per-layer τ is not exposed in settings. The run manifest (ADR-014) will
   version these parameters.

## Acceptance Criteria

- [x] One graph builder used by both `monte_carlo.py` and `attrition_service.py` (and the
      centrality endpoint).
- [x] Test: `BLOCKS_TICKET_OF` edges do not change affinity-based closeness
      (`simulation/tests/test_multiplex.py`, `tests/graph/test_multiplex_graph.py`, and the
      cohort in `tests/airflow/test_hire_cohort.py`).
- [x] Test: an edge whose last event is 2τ old has weight ≤ e⁻² of a fresh one (unit test
      and Cypher integration test).
- [x] τ comparison report produced by the backtest harness (ADR-019). Each tenant report
      carries `tau_selection` (mean AUC by τ, best τ). Choosing τ from it still needs
      accumulated real hires.
