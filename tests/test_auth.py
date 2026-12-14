"""ADR-005 — token verification, roles, destructive-action guard, startup check."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from apps.api.core import auth
from apps.api.core.config import settings
from apps.api.main import app
from apps.api.routers import admin as admin_router
from tests.auth_helpers import bearer, enable_auth, make_token

# ── Role mapping ──────────────────────────────────────────────────────────────


class TestRolesFromPayload:
    @pytest.mark.parametrize(
        ("org_role", "expected"),
        [
            ("org:admin", {"admin", "recruiter", "viewer"}),
            ("org:recruiter", {"recruiter", "viewer"}),
            ("org:viewer", {"viewer"}),
            ("org:member", {"viewer"}),
            ("org:something_custom", {"viewer"}),
        ],
    )
    def test_session_token_v1(self, org_role: str, expected: set[str]) -> None:
        assert auth.roles_from_payload({"org_id": "org_a", "org_role": org_role}) == expected

    def test_session_token_v2(self) -> None:
        payload = {"o": {"id": "org_a", "rol": "recruiter"}}
        assert auth.roles_from_payload(payload) == {"recruiter", "viewer"}

    def test_no_organization_uses_personal_role(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "auth_personal_role", "viewer")
        assert auth.roles_from_payload({"sub": "user_x"}) == {"viewer"}

    def test_tenant_is_org_or_user(self) -> None:
        assert auth.JWTClaims(sub="user_x", org_id="org_a").tenant_id == "org_a"
        assert auth.JWTClaims(sub="user_x").tenant_id == "user_x"


# ── Token verification ────────────────────────────────────────────────────────


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    enable_auth(monkeypatch)
    yield TestClient(app)


class TestTokenVerification:
    url = "/admin/stats"

    def test_missing_token(self, client: TestClient) -> None:
        r = client.get(self.url)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"

    def test_garbage_token(self, client: TestClient) -> None:
        assert client.get(self.url, headers=bearer("not-a-jwt")).status_code == 401

    def test_expired_token(self, client: TestClient) -> None:
        token = make_token(expires_in=-60)
        assert client.get(self.url, headers=bearer(token)).status_code == 401

    def test_wrong_issuer(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "clerk_issuer", "https://clerk.stas.example")
        token = make_token(iss="https://evil.example")
        assert client.get(self.url, headers=bearer(token)).status_code == 401

    def test_wrong_authorized_party(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "clerk_authorized_parties", ["https://stas.example"])
        token = make_token(azp="https://other-app.example")
        assert client.get(self.url, headers=bearer(token)).status_code == 401


# ── Admin: roles and destructive-action confirmation ─────────────────────────


@pytest.fixture()
def fake_clear(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []

    async def _clear_graph(driver, org_id, team_id=None) -> dict:  # noqa: ANN001
        calls.append((org_id, team_id))
        return {"nodes_deleted": 0, "edges_deleted": 0}

    monkeypatch.setattr(admin_router, "clear_graph", _clear_graph)
    monkeypatch.setattr(app.state, "neo4j_driver", None, raising=False)
    return calls


class TestDestructiveAdmin:
    url = "/admin/graph"

    def test_without_token_401(self, client: TestClient, fake_clear: list) -> None:
        assert client.delete(self.url).status_code == 401
        assert fake_clear == []

    def test_recruiter_403(self, client: TestClient, fake_clear: list) -> None:
        token = make_token(org_role="org:recruiter")
        r = client.delete(self.url, headers={**bearer(token), "X-Confirm-Destructive": "all"})
        assert r.status_code == 403
        assert fake_clear == []

    def test_admin_without_confirmation_428(self, client: TestClient, fake_clear: list) -> None:
        r = client.delete(self.url, headers=bearer(make_token()))
        assert r.status_code == 428
        assert "X-Confirm-Destructive: all" in r.json()["detail"]
        assert fake_clear == []

    def test_confirmation_must_name_the_target(
        self, client: TestClient, fake_clear: list
    ) -> None:
        headers = {**bearer(make_token()), "X-Confirm-Destructive": "all"}
        r = client.delete(self.url, params={"team_id": "payments"}, headers=headers)
        assert r.status_code == 428  # "all" does not confirm deleting team "payments"
        assert fake_clear == []

    def test_admin_confirmed_deletes_only_own_tenant(
        self, client: TestClient, fake_clear: list
    ) -> None:
        headers = {**bearer(make_token(org_id="org_a")), "X-Confirm-Destructive": "payments"}
        r = client.delete(self.url, params={"team_id": "payments"}, headers=headers)
        assert r.status_code == 200
        assert fake_clear == [("org_a", "payments")]

    def test_redis_flush_needs_confirmation(self, client: TestClient) -> None:
        r = client.delete("/admin/redis", headers=bearer(make_token()))
        assert r.status_code == 428


# ── Startup / dev bypass ──────────────────────────────────────────────────────


class TestBypass:
    def test_production_refuses_to_start_without_jwks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "clerk_jwks_url", "")
        monkeypatch.setattr(settings, "environment", "production")
        with pytest.raises(auth.AuthConfigurationError), TestClient(app):
            pass  # lifespan runs the check before touching Neo4j

    def test_production_with_jwks_passes_check(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "clerk_jwks_url", "https://clerk.test/jwks")
        monkeypatch.setattr(settings, "environment", "production")
        auth.check_auth_configuration()

    def test_bypass_never_serves_requests_in_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "clerk_jwks_url", "")
        monkeypatch.setattr(settings, "environment", "production")
        assert TestClient(app).get("/admin/stats").status_code == 503

    def test_dev_bypass_is_an_admin_of_the_dev_tenant(
        self, monkeypatch: pytest.MonkeyPatch, fake_clear: list
    ) -> None:
        monkeypatch.setattr(settings, "clerk_jwks_url", "")
        monkeypatch.setattr(settings, "environment", "development")
        r = TestClient(app).delete("/admin/graph", headers={"X-Confirm-Destructive": "all"})
        assert r.status_code == 200
        assert fake_clear == [(auth.DEV_TENANT, None)]
