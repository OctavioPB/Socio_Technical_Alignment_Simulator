"""Authentication and role-based authorization for FastAPI routes (ADR-005).

Verifies Clerk-issued JWTs against the Clerk JWKS and turns them into
``JWTClaims``: the user, the tenant (Clerk organization, or the user when they
act outside an organization) and an expanded role set.

Routers get authentication at ``include_router`` time in ``main.py``:

    app.include_router(graph.router, dependencies=[Depends(require_auth)])

Individual routes that need more than read access add a role:

    @router.post("/run", dependencies=[Depends(require_role("recruiter"))])

Handlers that need the tenant take ``claims: JWTClaims = Depends(require_auth)``;
FastAPI caches the dependency, so the token is verified once per request.

Roles (hierarchical — each includes the ones below it):

    admin      /admin/*, destructive actions
    recruiter  run simulations, extract candidate profiles
    viewer     read graphs, results and reports

Dev bypass: leave ``CLERK_JWKS_URL`` empty and every request gets dummy claims
with all roles in tenant ``dev-org``.  The bypass is refused when
``ENVIRONMENT=production`` (see ``check_auth_configuration``).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwk, jwt
from pydantic import BaseModel, Field

from apps.api.core.config import settings

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)

Role = Literal["viewer", "recruiter", "admin"]

# Each role implies the roles listed for it.
_ROLE_IMPLIES: dict[str, frozenset[str]] = {
    "viewer": frozenset({"viewer"}),
    "recruiter": frozenset({"viewer", "recruiter"}),
    "admin": frozenset({"viewer", "recruiter", "admin"}),
}

DEV_TENANT = "dev-org"

# JWKS key cache: {kid: public_key, "_fetched_at": timestamp}
_JWKS_CACHE: dict[str, object] = {}
_JWKS_CACHE_TTL = 3600  # 1 hour


class JWTClaims(BaseModel):
    sub: str
    org_id: str | None = None
    email: str | None = None
    exp: int = 0
    roles: frozenset[str] = Field(default_factory=frozenset)

    @property
    def tenant_id(self) -> str:
        """Data partition key: the Clerk organization, else the user's own space.

        Clerk ids are prefixed (``org_…`` / ``user_…``), so the two never collide.
        """
        return self.org_id or self.sub

    def has_role(self, role: Role) -> bool:
        return role in self.roles


class AuthConfigurationError(RuntimeError):
    """Raised at startup when authentication is misconfigured for the environment."""


def _is_production() -> bool:
    return settings.environment.strip().lower() == "production"


def check_auth_configuration() -> None:
    """Fail fast on an unsafe auth configuration; called from the app lifespan.

    Production must verify tokens.  Elsewhere the dev bypass is allowed but loud.
    """
    if settings.clerk_jwks_url:
        return
    if _is_production():
        raise AuthConfigurationError(
            "CLERK_JWKS_URL is empty while ENVIRONMENT=production: refusing to start "
            "with the authentication bypass enabled."
        )
    logger.warning(
        "AUTH BYPASS ENABLED: CLERK_JWKS_URL is empty, every request is treated as an "
        "admin of tenant '%s'. Never use this outside local development and CI.",
        DEV_TENANT,
    )


def expand_roles(granted: set[str]) -> frozenset[str]:
    roles: set[str] = set()
    for role in granted:
        roles |= _ROLE_IMPLIES.get(role, frozenset())
    return frozenset(roles)


def roles_from_payload(payload: dict[str, Any]) -> frozenset[str]:
    """Map Clerk claims to STAS roles.

    Supports both Clerk session-token formats:
      v1: ``org_id`` + ``org_role`` ("org:admin", "org:recruiter", "org:member")
      v2: ``o: {"id": ..., "rol": "admin"}``
    Custom organization roles named ``recruiter`` / ``viewer`` map directly; any
    other organization role is a viewer.  A user acting outside an organization
    gets ``settings.auth_personal_role``.
    """
    org_claim = payload.get("o") if isinstance(payload.get("o"), dict) else {}
    raw_role = payload.get("org_role") or org_claim.get("rol")
    org_id = payload.get("org_id") or org_claim.get("id")

    if not org_id:
        return expand_roles({settings.auth_personal_role})
    role = str(raw_role or "").removeprefix("org:")
    if role in _ROLE_IMPLIES:
        return expand_roles({role})
    return expand_roles({"viewer"})


def _dev_claims() -> JWTClaims:
    return JWTClaims(
        sub="dev-user",
        org_id=DEV_TENANT,
        roles=expand_roles({"admin"}),
    )


async def _fetch_jwks() -> dict[str, object]:
    """Fetch and cache the JWKS key set from Clerk."""
    now = time.time()
    fetched_at = _JWKS_CACHE.get("_fetched_at", 0)
    if _JWKS_CACHE and now - float(str(fetched_at)) < _JWKS_CACHE_TTL:
        return {k: v for k, v in _JWKS_CACHE.items() if k != "_fetched_at"}

    async with httpx.AsyncClient(timeout=5) as client:
        resp = await client.get(settings.clerk_jwks_url)
        resp.raise_for_status()
        data = resp.json()

    _JWKS_CACHE.clear()
    for key_data in data.get("keys", []):
        kid = key_data.get("kid", "default")
        _JWKS_CACHE[kid] = jwk.construct(key_data)
    _JWKS_CACHE["_fetched_at"] = now  # type: ignore[assignment]

    return {k: v for k, v in _JWKS_CACHE.items() if k != "_fetched_at"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _verify(token: str) -> dict[str, Any]:
    header = jwt.get_unverified_header(token)
    kid = header.get("kid", "default")
    keys = await _fetch_jwks()
    public_key = keys.get(kid)
    if public_key is None:
        # Try re-fetching once — key rotation
        _JWKS_CACHE.clear()
        keys = await _fetch_jwks()
        public_key = keys.get(kid)
    if public_key is None:
        raise _unauthorized("Unknown signing key.")

    payload: dict[str, Any] = jwt.decode(
        token,
        public_key,
        algorithms=["RS256"],
        issuer=settings.clerk_issuer or None,
        options={"verify_aud": False, "verify_iss": bool(settings.clerk_issuer)},
    )
    # Clerk puts the requesting origin in `azp`; reject tokens minted for other apps.
    allowed = settings.clerk_authorized_parties
    if allowed and payload.get("azp") not in allowed:
        raise _unauthorized("Token was issued for another application.")
    return payload


async def require_auth(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
) -> JWTClaims:
    """Dependency: verifies the Bearer JWT and returns parsed claims.

    Raises 401 if the token is missing, expired or has an invalid signature, and
    503 if the JWKS endpoint is unreachable.  The claims are also stored on
    ``request.state.jwt_claims`` so per-tenant rate limits key on the tenant.
    """
    if not settings.clerk_jwks_url:
        if _is_production():  # defence in depth; startup already refuses this
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication is not configured.",
            )
        claims = _dev_claims()
        request.state.jwt_claims = claims
        return claims

    if credentials is None:
        raise _unauthorized("Missing Authorization header.")

    try:
        payload = await _verify(credentials.credentials)
    except JWTError as exc:
        raise _unauthorized("Invalid or expired token.") from exc
    except httpx.HTTPError as exc:
        logger.warning("JWKS fetch failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auth service unavailable.",
        ) from exc

    org_claim = payload.get("o") if isinstance(payload.get("o"), dict) else {}
    claims = JWTClaims(
        sub=payload["sub"],
        org_id=payload.get("org_id") or org_claim.get("id"),
        email=payload.get("email"),
        exp=payload.get("exp", 0),
        roles=roles_from_payload(payload),
    )
    request.state.jwt_claims = claims
    return claims


def require_role(role: Role) -> Callable[..., Awaitable[JWTClaims]]:
    """Dependency factory: authenticated *and* holding ``role`` (or a higher one)."""

    async def _check(claims: Annotated[JWTClaims, Depends(require_auth)]) -> JWTClaims:
        if not claims.has_role(role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This action requires the '{role}' role.",
            )
        return claims

    _check.__name__ = f"require_role_{role}"
    return _check


# Shorthand for handlers: `claims: Claims`
Claims = Annotated[JWTClaims, Depends(require_auth)]
