# ADR-005 — Enforce Authentication and Role-Based Authorization on Every API Route

**Date:** 2026-12-12  
**Status:** Proposed  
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

- [ ] `tests/test_auth_coverage.py`: every route except the allowlist (`/health`, `/metrics`,
      `/telemetry/*`, `/simulation/report/{token}`) depends on `require_auth`.
- [ ] `DELETE /admin/graph` without a token → 401; with `recruiter` → 403; with `admin` but no
      confirmation header → 428.
- [ ] Startup fails when `ENVIRONMENT=production` and `CLERK_JWKS_URL` is empty.
- [ ] Cross-org access to `/graph/teams/{id}` → 404.
- [ ] CLAUDE.md "Known gap" line removed.
