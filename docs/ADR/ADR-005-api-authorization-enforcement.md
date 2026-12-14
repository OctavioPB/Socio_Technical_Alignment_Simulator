# ADR-005 — Enforce Authentication and Role-Based Authorization on Every API Route

**Date:** 2026-12-12  
**Status:** Accepted — implemented 2026-12-12  
**Deciders:** Engineering Lead, Security Lead  
**Workstream:** WS0 — Security & Integrity (blocking)  
**Amends:** ADR-003

---

## Context

ADR-003 decided that all tenant-data routes are protected by the `require_auth` dependency in
[apps/api/core/auth.py](../../apps/api/core/auth.py). The dependency exists, but **no router uses
it**: `grep -rn require_auth apps/api` only finds its definition and its docstring example, and
[apps/api/main.py](../../apps/api/main.py) includes every router without a `dependencies=` argument.

As a result, every route is reachable without a token, including:

- `POST /admin/seed`, `DELETE /admin/graph` and `DELETE /admin/redis` in
  [routers/admin.py](../../apps/api/routers/admin.py), which wipe the graph or the cache;
- `/graph/*`, `/simulation/*`, `/candidates/*` and `/analysis/*`, which expose collaboration data
  about named employees and candidate profiles.

Rate limits keyed on `org_id` also fall back to the client IP, because claims are never populated.

Under the EU AI Act (Art. 15, robustness and cybersecurity; Art. 12, log integrity), a high-risk
system (see ADR-017) cannot ship with an unauthenticated mutation surface.

## Decision

1. **Router-level authentication.** Every router except `telemetry` (which keeps HMAC webhook
   verification) and the public `GET /simulation/report/{token}` gets
   `dependencies=[Depends(require_auth)]` at `include_router` time in `main.py`. The public report
   route moves to a separate `public_router` so that it is explicitly opted out.
2. **Roles from Clerk.** `JWTClaims` gains `roles: set[str]`, read from Clerk organization roles
   (`org_role`) or session claims. Three roles:

   | Role | Can |
   |---|---|
   | `viewer` | Read graphs, results and shared reports |
   | `recruiter` | `viewer` + run simulations and candidate extraction |
   | `admin` | `recruiter` + `/admin/*` and access to the decision log (ADR-017) |

3. **`require_role("admin")`** dependency, applied to the whole `admin` router.
4. **Tenant scoping.** Graph and candidate queries filter by `org_id` from the claims. A request
   for a team outside the caller's org returns 404, not 403, so that team IDs don't leak.
5. **Dev bypass is preserved** (`CLERK_JWKS_URL=""` → dummy claims with all roles). The bypass
   logs a `WARNING` at startup and is **refused** when `ENVIRONMENT=production`.
6. **Destructive admin actions** need a confirmation header (`X-Confirm-Destructive: <team_id|all>`)
   and are written to the audit log (ADR-017).

## Implementation Notes

1. **Two layers of route protection.**
   - Routers are mounted with `require_auth` (or `require_role("admin")`) in `main.py`.
   - The tenant-bound services (`GraphService`, `SimulationService`) also take `claims`, so
     their routes would stay authenticated even if a router were mounted without
     dependencies.
   - `public_router` in `routers/simulation.py` holds only `GET /simulation/report/{token}`.
2. **Coverage test without FastAPI internals.** FastAPI 0.165 stores included routers lazily
   (`_IncludedRouter`), so `app.routes` no longer lists the effective routes.
   `tests/test_auth_coverage.py` reads the OpenAPI schema instead and makes two checks:
   - every non-allowlisted operation declares the Bearer scheme;
   - an unauthenticated call to each of those operations returns 401.

   Both checks were verified by adding a deliberately unprotected route, which both caught.
   `/metrics` is hidden from the schema and documented as public.
3. **Roles per route.**
   - `viewer` (every authenticated user): reads.
   - `recruiter`: `/simulation/run`, `run-stream`, `compare` and `share`;
     `/candidates/extract`; `POST /analysis/attrition`; and writes to `/graph/candidates`.
   - `admin`: all of `/admin`.

   Roles map from both Clerk session-token formats: v1 `org_role: "org:admin"` and v2
   `o.rol`. `recruiter` is a custom Clerk organization role, and any other organization
   role is a viewer.
4. **Tenant = Clerk organization, or the user** when they act outside an organization (Clerk
   ids are prefixed `org_` / `user_`, so the two cannot collide). Users without an
   organization get `AUTH_PERSONAL_ROLE`, default `viewer`.
5. **Tenant scoping is in the data, not only in the check.**
   - Neo4j: `Engineer` and `Candidate` nodes carry `org_id`; migration
     `002_tenant_scoping.cypher` adds the `(org_id, team)` index.
   - Every `GraphService` query matches `org_id`. Cross-tenant edges are ignored and shortest
     paths cannot pass through another tenant's nodes. GDS projection names are random,
     because projection names are global.
   - Redis: simulation results (`stas:sim:{tenant}:{id}`) and candidate profiles are keyed by
     tenant.
   - A team of another tenant, or a run against it (`TeamNotFoundError`), is a 404.
   - **No automatic backfill.** Nodes without `org_id` are invisible until assigned (runbook
     §6). `POST /admin/seed` and `make graph-seed` re-adopt the demo data into the caller's
     tenant (`dev-org` under the dev bypass).
6. **Admin is tenant-scoped too.** `DELETE /admin/graph` deletes the caller's tenant, or one
   team with `?team_id=`. It never deletes the whole database.
   - `X-Confirm-Destructive` must name the exact target (`all` or the team id); otherwise the
     API returns 428.
   - `DELETE /admin/redis` deletes only the tenant's keys, found with `SCAN` (not `KEYS`).
   - The audit log is the `stas.audit` logger until ADR-017's decision log exists.
7. **Production guard.**
   - `check_auth_configuration()` runs first in the lifespan, before Neo4j, and raises
     `AuthConfigurationError` when `ENVIRONMENT=production` and `CLERK_JWKS_URL` is empty.
   - `require_auth` itself also answers 503 in that case.
   - Elsewhere the bypass logs a startup WARNING.
8. **Extra hardening.**
   - Optional `CLERK_ISSUER` (checks `iss`) and `CLERK_AUTHORIZED_PARTIES` (checks `azp`).
   - The 401 detail no longer echoes the JWT library's error.
   - `require_auth` stores the claims on `request.state`, so per-tenant rate limits now key
     on the tenant instead of the client IP.
9. **Frontend.**
   - `lib/api/http.ts` `authFetch` (client; waits for `window.Clerk` to load) and
     `lib/api/http-server.ts` `serverFetch` (Server Components; `auth().getToken()`) forward
     the Clerk token. Both are no-ops in passthrough mode.
   - The admin page sends the confirmation header.
   - The Next middleware now also protects `/admin`, `/attrition` and `/risk`.
10. **Not covered — follow-ups.**
    - Airflow DAGs and Kafka consumers are platform-internal and not tenant-aware:
      - consumers only connect engineers that already exist, so their edges inherit the
        tenant of the endpoints;
      - the candidate-extraction DAG writes `Candidate` nodes without `org_id`.
      - Propagating the tenant through Avro events belongs to ADR-008/011.
    - `Engineer.id` is still globally unique. Two tenants cannot share an engineer id, and
      the admin seed fails rather than take over another tenant's nodes. A composite
      `(org_id, id)` key is a follow-up.
    - Shared report tokens are not tenant-indexed: they stay valid until their 7-day TTL even
      after a tenant flush.

## Alternatives Considered

| Option | Rejected because |
|---|---|
| Global middleware auth | Harder to opt out the public report and webhooks explicitly; dependencies are visible per router in OpenAPI |
| Delete `/admin/*` in production builds | Seeding and reset are needed for demos and staging; RBAC is cheap |
| Rely on Next.js middleware only | The API is reachable directly (k8s Service, Ingress); this is the gap ADR-003 already identified |

## Consequences

- Frontend `lib/api/*` must forward the Clerk session token (`getToken()`) in `Authorization`.
- Playwright E2E and CI keep working through the dev bypass.
- OpenAPI shows the security scheme on every protected route.
- New routes must be added to a protected router by default. A test enumerates `app.routes` and
  fails if a non-allowlisted route lacks `require_auth`.

## Acceptance Criteria

- [x] `tests/test_auth_coverage.py`: every route except the allowlist (`/health`, `/metrics`,
      `/telemetry/*`, `/simulation/report/{token}`) depends on `require_auth`.
- [x] `DELETE /admin/graph` without a token → 401; with `recruiter` → 403; with `admin` but no
      confirmation header → 428 (`tests/test_auth.py::TestDestructiveAdmin`).
- [x] Startup fails when `ENVIRONMENT=production` and `CLERK_JWKS_URL` is empty
      (`tests/test_auth.py::TestBypass`).
- [x] Cross-org access to `/graph/teams/{id}` → 404
      (`tests/graph/test_tenant_isolation.py`; needs Neo4j, so it runs in CI).
- [x] CLAUDE.md "Known gap" line removed.
- [ ] Clerk dashboard: create the custom `org:recruiter` role; set `CLERK_ISSUER` and
      `CLERK_AUTHORIZED_PARTIES` in production.
- [ ] Assign `org_id` to existing production data (runbook §6) before deploying.
