"""Test helpers for ADR-005: an in-process RSA key pair that stands in for Clerk.

``enable_auth(monkeypatch)`` turns authentication on (a non-empty JWKS URL) and
replaces the JWKS fetch with the test public key, so tokens from ``make_token``
verify exactly like Clerk-issued ones, with no network access.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt

from apps.api.core import auth
from apps.api.core.config import settings

KID = "test-kid"

_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = _private_key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
PUBLIC_PEM = (
    _private_key.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)


def enable_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "clerk_jwks_url", "https://clerk.test/.well-known/jwks.json")
    monkeypatch.setattr(settings, "environment", "test")

    async def _fake_jwks() -> dict[str, object]:
        return {KID: jwk.construct(PUBLIC_PEM, algorithm="RS256")}

    monkeypatch.setattr(auth, "_fetch_jwks", _fake_jwks)


def make_token(
    *,
    sub: str = "user_test",
    org_id: str | None = "org_a",
    org_role: str | None = "org:admin",
    expires_in: int = 300,
    **extra: Any,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {"sub": sub, "iat": now, "nbf": now - 5, "exp": now + expires_in}
    if org_id is not None:
        payload["org_id"] = org_id
    if org_role is not None:
        payload["org_role"] = org_role
    payload.update(extra)
    return jwt.encode(payload, PRIVATE_PEM, algorithm="RS256", headers={"kid": KID})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
