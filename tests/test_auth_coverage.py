"""ADR-005 — every API route requires authentication unless explicitly allowlisted.

Two independent checks, both driven by the app's OpenAPI schema so that they do
not depend on FastAPI's internal routing structures:

1. Declaration: every non-allowlisted operation declares the Bearer scheme,
   which only happens when ``require_auth`` is in its dependency tree.
2. Behaviour: with authentication enabled, calling every non-allowlisted
   operation without a token returns 401 — before any handler, database or body
   validation runs.

A new route therefore fails this test until it is mounted on a protected router
or added to ``PUBLIC_OPERATIONS`` with a reason.
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from tests.auth_helpers import enable_auth

# (method, path template) → why it is public
PUBLIC_OPERATIONS: dict[tuple[str, str], str] = {
    ("GET", "/health"): "liveness probe",
    ("GET", "/simulation/report/{token}"): "token-gated shared report",
    ("POST", "/telemetry/github/webhook"): "HMAC-signed webhook",
    ("POST", "/telemetry/slack/webhook"): "HMAC-signed webhook",
    ("POST", "/telemetry/jira/webhook"): "HMAC-signed webhook",
}
# Public routes hidden from the schema (include_in_schema=False): /metrics.

_METHODS = {"get", "post", "put", "patch", "delete"}


def _operations() -> list[tuple[str, str, dict]]:
    schema = app.openapi()
    return [
        (method.upper(), path, op)
        for path, item in schema["paths"].items()
        for method, op in item.items()
        if method in _METHODS
    ]


def _protected() -> list[tuple[str, str]]:
    return [(m, p) for m, p, _ in _operations() if (m, p) not in PUBLIC_OPERATIONS]


def test_schema_lists_the_expected_surface() -> None:
    ops = {(m, p) for m, p, _ in _operations()}
    # Sanity: the test is looking at the real app, including the admin router.
    assert ("DELETE", "/admin/graph") in ops
    assert ("POST", "/simulation/compare") in ops
    missing = set(PUBLIC_OPERATIONS) - ops
    assert not missing, f"allowlisted operations no longer exist: {missing}"


def test_every_non_public_operation_declares_bearer_auth() -> None:
    unprotected = [
        f"{m} {p}"
        for m, p, op in _operations()
        if (m, p) not in PUBLIC_OPERATIONS
        and not any("HTTPBearer" in req for req in op.get("security", []))
    ]
    assert not unprotected, f"routes without require_auth: {unprotected}"


def test_public_operations_do_not_require_bearer() -> None:
    for m, p, op in _operations():
        if (m, p) in PUBLIC_OPERATIONS:
            assert not op.get("security"), f"{m} {p} is allowlisted but requires auth"


@pytest.mark.parametrize(("method", "path"), _protected())
def test_unauthenticated_request_is_rejected(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_auth(monkeypatch)
    url = re.sub(r"\{[^}]+\}", "x", path)
    response = TestClient(app).request(method, url)
    assert response.status_code == 401, f"{method} {path} → {response.status_code}"
