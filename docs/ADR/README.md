# Architecture Decision Records

| ADR | Title | Status | Workstream |
|---|---|---|---|
| [001](ADR-001-graph-db-selection.md) | Graph database selection (Neo4j Community + GDS) | Accepted | — |
| [002](ADR-002-graph-library-selection.md) | Frontend graph library (react-force-graph-2d) | Accepted | — |
| [003](ADR-003-auth-hardening.md) | Authentication & authorization hardening | Accepted (amended by 005) | — |
| [004](ADR-004-observability.md) | Observability | Accepted | — |
| [005](ADR-005-api-authorization-enforcement.md) | Enforce auth + RBAC on every API route | Accepted (implemented) | WS0 |
| [006](ADR-006-weighted-stochastic-monte-carlo.md) | Weighted distances & stochastic topology in Monte Carlo | Accepted (engine 2.0.0) | WS1 |
| [007](ADR-007-uncertainty-model-and-paired-comparison.md) | Gamma-Poisson uncertainty, MCSE, paired A/B (CRN) | Accepted (engine 2.1.0) | WS1 |
| [008](ADR-008-bitemporal-graph-and-hire-cohort.md) | Bitemporal edges, event-sourced graph, new-hire cohort | Accepted | WS2 |
| [009](ADR-009-multiplex-temporal-collaboration-model.md) | Multiplex, time-decayed collaboration model | Accepted (engine 2.2.0) | WS2 |
| [010](ADR-010-metric-suite-revision.md) | Brokerage, robustness, truck factor, socio-technical congruence | Accepted | WS3 |
| [011](ADR-011-avro-schema-registry.md) | Schema Registry, BACKWARD_TRANSITIVE | Accepted | WS2 |
| [012](ADR-012-learned-candidate-edge-predictor.md) | Learned candidate edge predictor | Accepted (implemented; default switch pending) | WS4 |
| [013](ADR-013-nlp-agent-migration-and-skill-linking.md) | NLP agent migration, model pinning, taxonomy-linked skills | Accepted (steps 1–2) | WS4 |
| [014](ADR-014-async-simulation-workers-and-run-manifest.md) | Async workers, vectorised kernels, run manifests | Accepted (implemented; MLflow deferred) | WS5 |
| [015](ADR-015-ai-use-boundaries.md) | AI use boundaries (prohibited / out-of-score) | Proposed | WS6 |
| [016](ADR-016-privacy-by-design.md) | Privacy by design for workplace telemetry | Proposed | WS6 |
| [017](ADR-017-high-risk-ai-compliance-and-human-oversight.md) | EU AI Act compliance, decision log, human oversight | Proposed | WS6 |
| [018](ADR-018-fairness-and-bias-audit.md) | Fairness measurement & bias-audit reporting | Proposed | WS6 |
| [019](ADR-019-predictive-validation-program.md) | Predictive validation program | Accepted | WS3 / WS6 |

Background research for ADR-005 to ADR-019: [research.md](../research/research.md).

---

## Workstreams

| WS | Name | ADRs | Primary agent(s) in `.claude/agents/` |
|---|---|---|---|
| **WS0** | Security & Integrity | 005 | `api-security-auditor` |
| **WS1** | Simulation Correctness | 006, 007 | `graph-math-reviewer` |
| **WS2** | Temporal Graph Data | 008, 009, 011 | `neo4j-cypher-specialist`, `pipeline-engineer` |
| **WS3** | Metrics & Validation | 010, 019 | `graph-math-reviewer` |
| **WS4** | AI & Machine Learning | 012, 013 | `graph-math-reviewer`, `api-security-auditor` (013) |
| **WS5** | Platform | 014 | `ci-doctor`, `frontend-graph-engineer` (SSE/UI) |
| **WS6** | Governance, Privacy & Compliance | 015, 016, 017, 018 | `api-security-auditor` |

## Dependencies

```mermaid
flowchart LR
  A005[005 Auth/RBAC]:::now
  A013a[013 step 1: NLP restore]:::now
  A015[015 AI boundaries]:::now
  A006[006 Weighted MC]:::now
  A008[008 Bitemporal + hire cohort]:::now

  A007[007 Uncertainty + CRN]
  A009[009 Multiplex + decay]
  A011[011 Schema Registry]
  A010[010 Metric suite]
  A012[012 Edge predictor]
  A013b[013 steps 2-4: skills + evals]
  A014[014 Workers + manifest]
  A016[016 Privacy by design]
  A017[017 AI Act compliance]
  A018[018 Fairness + bias audit]
  A019[019 Validation program]

  A006 --> A007
  A008 --> A009
  A008 --> A011
  A006 --> A010
  A008 --> A010
  A009 --> A010
  A006 --> A012
  A009 --> A012
  A013b --> A012
  A013a --> A013b
  A006 --> A014
  A008 --> A016
  A005 --> A017
  A014 --> A017
  A012 --> A018
  A013b --> A018
  A016 --> A018
  A008 --> A019
  A014 --> A019
  A019 --> A017

  classDef now fill:#ffe9b3,stroke:#c98a00;
```

## Phases

| Phase | Window | ADRs | Exit criterion |
|---|---|---|---|
| **Now** | 0–4 weeks | 005, 006, 013 (step 1), 015, 008 (start: bitemporal edges + hire-cohort recording) | API authenticated; MC has non-zero variance; extraction works on a live model; hire data starts accumulating |
| **Next** | 1–3 months | 007, 009, 011, 010 (brokerage, current-flow, robustness), 012, 013 (steps 2–4), 014, 016 | Paired A/B with P(A>B); learned edge model calibrated; simulations run in workers with manifests; pseudonymised ingestion |
| **Later** | 3–12 months, before 2 Dec 2027 | 010 (truck factor, congruence), 017, 018, 019 | Decision log + oversight UX live; first bias-audit report; first validation report in the model card |

**Why WS2 starts now:** hire-cohort and bitemporal data cannot be recovered retroactively. Every
month without ADR-008 is a month of validation evidence (ADR-019) lost.

## Conventions

- New ADRs: next number, status `Proposed`, header fields as above (`Workstream`, `Depends on`).
- An ADR moves to `Accepted` when its PR series starts, and to `Implemented` when every
  acceptance criterion is checked.
- An ADR that changes a decision listed in CLAUDE.md updates CLAUDE.md in the same PR.
