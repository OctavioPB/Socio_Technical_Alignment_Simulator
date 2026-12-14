# ADR-017 — EU AI Act High-Risk Compliance: Decision Log, Human Oversight and Documentation

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Product Lead, Legal/Compliance  
**Workstream:** WS6 — Governance, Privacy & Compliance  
**Deadline driver:** 2 Dec 2027 (Annex III obligations, as moved by the Digital Omnibus, Reg. (EU) 2026/1744; verify the exact date in the Official Journal)

---

## Context

STAS is very likely a **high-risk AI system** under the EU AI Act, on two grounds:

- **Annex III 4(a)** covers AI systems that evaluate candidates in recruitment.
- **Annex III 4(b)** covers systems that monitor and evaluate workers. The attrition and
  bus-factor analyses of current employees fall here.

The Art. 6(3) exemption does not apply to systems that profile natural persons.

As the **provider**, STAS must have the following in place for the Annex III obligations:

| Requirement | Article |
|---|---|
| Risk management system | Art. 9 |
| Data governance, including bias examination | Art. 10 |
| Technical documentation | Art. 11 + Annex IV |
| Automatic logging | Art. 12 |
| Transparency and instructions for use | Art. 13 |
| Human oversight | Art. 14 |
| Accuracy, robustness and cybersecurity | Art. 15 |
| Quality management system | Art. 17 |
| Registration and post-market monitoring | Art. 49, 72 |

Customers, as **deployers**, must inform workers' representatives before putting it into service
(Art. 26(7)).

Other regimes add overlapping duties:

- **GDPR:** CJEU C-203/22 (Dun & Bradstreet) requires explaining "the procedure and principles
  actually applied", and handing over the code is not enough.
- **NYC Local Law 144:** an annual independent bias audit, plus candidate notice 10 business days
  in advance.
- **California:** CPPA ADMT rules from 1 Jan 2027.
- **Illinois:** HB 3773, in force since 1 Jan 2026.

None of this is legal advice; requirements are summarised from the sources in
[research.md](../research/research.md).

## Decision

1. **Immutable decision log** (append-only Postgres table or WORM object storage) with one record
   per simulation used in a hiring decision:
   - the run manifest (ADR-014) and the result summary;
   - the SHAP edge explanations (ADR-012) and the AI-generated narrative, if any;
   - the human decision, the decider and their free-text rationale;
   - any override of the STAS output.

   Admin and destructive actions (ADR-005) are logged in the same place.
2. **Human-oversight UX** in `apps/web`:
   - **no automatic ranking**: candidates are shown side by side, ordered by the recruiter;
   - uncertainty (intervals, MCSE, `P(A>B)`) is always visible, and wide intervals trigger a
     "low confidence" banner;
   - a mandatory "decision and rationale" step before a result can be shared or exported;
   - explicit "disregard STAS output" and "flag a problem" actions, logged.
3. **Explanation and contest flow:**
   - a candidate-facing explanation (the inputs used, how the score was formed, the main factors);
   - a contest form that routes to a human reviewer, with an SLA.

   Implements Art. 86 AI Act, GDPR Art. 22 and the C-203/22 standard.
4. **Documentation set** in `docs/compliance/`, version-controlled and released with the product:
   - a **model card** per engine version (intended use, out-of-scope uses per ADR-015, metrics,
     validation evidence from ADR-019, known limitations);
   - **datasheets** for the telemetry sources;
   - the **Annex IV technical documentation** (architecture, `docs/math/`, data lineage, test
     results);
   - the **risk register** (Art. 9);
   - **instructions for use** for deployers, including a works-council / worker-information pack
     and an NYC LL144 notice template.
5. **Post-market monitoring:**
   - a Grafana dashboard plus a monthly job tracking override rate, contest rate, drift of input
     distributions, and the fairness metrics of ADR-018;
   - a serious-incident procedure added to `docs/runbook.md`.
6. **Quality management:** this ADR series, CI gates (the `CI OK` check), the PR template checklist
   and release sign-off are the QMS backbone and are documented as such.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Position STAS as "not used for decisions" to avoid high-risk status | Contradicts the product's purpose; regulators look at actual use |
| Defer until 2027 | Logging and validation need months of data before the deadline; retrofitting is costlier |

## Consequences

- New `compliance` area in the repo and in the frontend (decision log viewer for admins).
- Sharing a report (`/simulation/share`) requires a logged decision step first.
- A compliance owner is needed on the product side.

## Acceptance Criteria

- [ ] Every shared or exported result has a linked decision-log record (enforced server-side).
- [ ] The decision log is append-only (DB permissions test).
- [ ] Model card and Annex IV skeleton exist and are generated or updated in the release workflow.
- [ ] Contest flow implemented end to end with an audit trail.
