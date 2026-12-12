# ADR-015 — AI Use Boundaries: Prohibited and Out-of-Score Techniques

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Product Lead, Legal/Compliance  
**Workstream:** WS6 — Governance, Privacy & Compliance (decide now: it constrains every other WS)

---

## Context

The research for extending STAS turned up several techniques that are attractive, but unlawful,
unvalidated, or harmful for a hiring and people-analytics product:

- **Emotion recognition at work** has been prohibited in the EU since 2 Feb 2025
  (AI Act Art. 5(1)(f)). A "Slack sentiment" attrition signal would be a prohibited practice
  today, not a 2027 risk.
- **Generative-agent team simulations** (LLM agents role-playing the team) have three problems:
  - behavioural variance far below that of real humans;
  - outputs that regress to an "average persona";
  - no validation on software-team communication.

  A candidate modelled from a CV is exactly the sparse-data regime where this bias is worst.
- **Individual attrition prediction** ("will this person quit?") is employee monitoring under
  Annex III 4(b). It is also low-validity without outcome data, and it creates obvious harm if
  surfaced to managers.

Writing these boundaries down prevents them from creeping in through feature requests.

## Decision

1. **Prohibited, never built:**
   - inferring emotions, sentiment, stress or personality of individuals from messages,
     calendars, voice or video;
   - storing message content: only interaction metadata (who, whom, when, type) is ingested.
2. **Out of the score:** outputs of LLM agent simulations never feed any metric, ranking or
   recommendation. If built later, they appear only as an "illustrative narrative" panel labelled
   *AI-generated, not a prediction*.
3. **Team-level only:** attrition, bus-factor and robustness analyses (ADR-010) are reported
   per **team** and per **knowledge area**. A named person can't be flagged as an attrition risk.
   Single-point-of-failure views list *knowledge areas* at risk, not people "likely to leave".
4. **No automated decisions:** STAS never auto-rejects, auto-ranks into a shortlist or emails
   candidates. Humans decide (ADR-017).
5. **Candidate data use:** candidate profiles are used only for the requisition they applied to,
   and they are deleted per the retention rules of ADR-016.
6. **Enforcement:**
   - CLAUDE.md lists these boundaries;
   - the `api-security-auditor` and PR-review agents check for them;
   - a CI grep guard fails on imports of sentiment/emotion libraries in `apps/api` and `pipelines`.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Allow sentiment "aggregated only" | Still emotion inference on individuals at ingestion; legal exposure for little signal |
| Individual attrition with opt-in | Power asymmetry makes consent questionable in employment (EDPB position) |

## Consequences

- Some roadmap items are removed permanently: sentiment, individual attrition and agent-based scoring.
- `routers/analysis.py` responses are reshaped so that they aggregate by team and knowledge area.

## Acceptance Criteria

- [ ] CLAUDE.md "AI use boundaries" section added.
- [ ] CI guard job in place.
- [ ] `/analysis/*` responses contain no per-person attrition score.
