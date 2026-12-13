// Migration 002 — Tenant scoping (ADR-005)
// Idempotent: safe to run multiple times via IF NOT EXISTS guards.
//
// Every Engineer and Candidate now carries `org_id` (the Clerk organization, or
// the user id for users outside an organization). The API matches only nodes of
// the caller's tenant, so nodes WITHOUT org_id are invisible to every user.
//
// No backfill is done here on purpose: which tenant owns pre-existing data is a
// business decision. To assign legacy data, run once per tenant (see runbook):
//
//   MATCH (e:Engineer) WHERE e.org_id IS NULL AND e.team IN $teams
//   SET e.org_id = $org_id
//
// Demo data is re-adopted automatically by POST /admin/seed.

CREATE INDEX engineer_org_team_idx IF NOT EXISTS
FOR (e:Engineer) ON (e.org_id, e.team);

CREATE INDEX candidate_org_idx IF NOT EXISTS
FOR (c:Candidate) ON (c.org_id);
