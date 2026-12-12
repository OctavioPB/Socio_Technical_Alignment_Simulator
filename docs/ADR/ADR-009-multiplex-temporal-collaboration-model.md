# ADR-009 — Multiplex, Time-Decayed Collaboration Model

**Date:** 2026-12-12  
**Status:** Proposed  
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

## Acceptance Criteria

- [ ] One graph builder used by both `monte_carlo.py` and `attrition_service.py`.
- [ ] Test: `BLOCKS_TICKET_OF` edges do not change affinity-based closeness.
- [ ] Test: an edge whose last event is 2τ old has weight ≤ e⁻² of a fresh one.
- [ ] τ comparison report produced by the backtest harness (ADR-019).
