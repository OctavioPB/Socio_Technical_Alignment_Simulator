# ADR-016 — Privacy by Design for Workplace Telemetry

**Date:** 2026-12-12  
**Status:** Proposed  
**Deciders:** Engineering Lead, Security Lead, Data Protection Officer  
**Workstream:** WS6 — Governance, Privacy & Compliance  
**Depends on:** ADR-008

---

## Context

STAS ingests GitHub, Slack and Jira interactions about identifiable employees, stores them in
Neo4j with names, and (per ADR-008) will keep history and a new-hire cohort. Several regimes apply:

- GDPR, including Art. 88 on employee data;
- German works-council co-determination: under §87(1) Nr. 6 BetrVG, the mere objective
  *capability* to monitor triggers it;
- Mexico's 2025 LFPDPPP;
- Microsoft Viva Insights is the established industry reference for privacy-preserving
  collaboration analytics.

Today identities flow in clear text from webhooks to Kafka to Neo4j, every aggregate is visible
whatever the group size, and there is no retention policy.

## Decision

1. **Pseudonymisation at ingestion.**
   - Connectors replace platform user IDs with `HMAC-SHA256(org_key, platform:user_id)` before
     producing to Kafka (`pipelines/kafka/models.py`).
   - The mapping to display names lives in a separate, access-controlled store (a Postgres table,
     or Vault for the key) and is resolved only in the API layer for authorised roles.
   - Key rotation is supported by a re-keying DAG.
2. **Metadata only:** no message bodies, PR diffs or ticket text are stored. File paths are kept
   (ADR-010) but are never file contents.
3. **Minimum group size k ≥ 5** for any aggregate shown to a manager-level role (team averages,
   robustness curves, layer statistics).
   - **Product decision:** teams below 5 get structural views (topology without per-person metric
     values) plus a "team too small for aggregates" notice.
   - Admins can lower k only per organisation, with a recorded justification.
4. **Edge-level differential privacy** for **organisation-wide** statistics (cross-team dashboards,
   benchmarks), using the Laplace/Gaussian mechanism on counts with a per-release privacy budget.
   It is **not** applied to the candidate simulation itself, where noise would destroy utility for
   a single team.
5. **Retention:**

   | Data | Retention |
   |---|---|
   | Raw interaction events | 18 months |
   | Parquet snapshots | 24 months |
   | Candidate profiles | Requisition close + 6 months (or local legal minimum) |
   | Decision logs (ADR-017) | As required by law for high-risk systems, at least 6 months |

   Enforced by an Airflow purge DAG with an audit record.
6. **Employee controls:**
   - per-person opt-out of telemetry ingestion (where the legal basis allows);
   - masking of leave periods so that absence doesn't read as isolation (ADR-018);
   - a data-subject access export endpoint.
7. **DPIA template** and a works-council information pack in `docs/compliance/`, delivered to
   customers (ADR-017).
8. **Third-party AI processing:** before CVs or GitHub content are sent to the Claude API, the
   data-retention terms / ZDR eligibility are confirmed and recorded in the DPIA.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Full anonymisation | Collaboration graphs are re-identifiable from structure; pseudonymisation plus access control is the honest framing |
| DP on everything | Destroys utility at team scale (n < 50) |
| k = 3 | Below the Viva Insights default; weak protection against differencing |

## Consequences

- Seeded demo data and fixtures must also go through the pseudonymiser so that dev mirrors prod.
- Small-team UX degrades by design, and that needs clear product copy.
- An extra secret (`org_key`) per organisation, managed via Vault (ADR-003).

## Acceptance Criteria

- [ ] No raw platform user ID present in Kafka topics or Neo4j (integration test scanning a
      replayed topic).
- [ ] Aggregate endpoints return the "too small" response for groups < k.
- [ ] Purge DAG removes expired data and logs counts.
- [ ] `scripts/pii_audit.py` extended to scan Kafka samples and Parquet snapshots.
