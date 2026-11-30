"""
Router tests for src/routers/users.py

Uses httpx AsyncClient with a minimal FastAPI app containing only the
users router. The id/uuid/username endpoints use get_authenticated_user
(not get_current_user), so both dependencies are overridden.

Service functions are patched at the router import level to isolate
from database queries and external dependencies (Redis, config, etc.).
"""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from src.core.events.database import get_db_session
from src.db.users import UserReadPublic
from src.routers.users import router as users_router
from src.security.auth import get_current_user, get_authenticated_user


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(db, admin_user):
    app = FastAPI()
    app.include_router(users_router, prefix="/api/v1/users")
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: admin_user
    app.dependency_overrides[get_authenticated_user] = lambda: admin_user
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


def _mock_user_public(**overrides) -> UserReadPublic:
    """Build a minimal UserReadPublic for mocked service returns."""
    data = dict(
        id=1,
        username="admin",
        first_name="Admin",
        last_name="User",
        email="admin@test.com",
        user_uuid="user_admin",
        email_verified=False,
        avatar_image="",
        bio="",
    )
    data.update(overrides)
    return UserReadPublic(**data)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetProfile:
    async def test_get_profile(self, client):
        """GET /profile returns the current user (injected via dependency override)."""
        response = await client.get("/api/v1/users/profile")

        assert response.status_code == 200
        body = response.json()
        assert "username" in body
        assert body["username"] == "admin"


class TestGetUserById:
    async def test_get_user_by_id(self, client):
        mock_user = _mock_user_public()
        with patch(
            "src.routers.users.read_user_by_id",
            new_callable=AsyncMock,
            return_value=mock_user,
        ):
            response = await client.get("/api/v1/users/id/1")

        assert response.status_code == 200
        body = response.json()
        assert "user_uuid" in body
        assert body["user_uuid"] == "user_admin"

    async def test_get_user_by_id_not_found(self, client):
        with patch(
            "src.routers.users.read_user_by_id",
            new_callable=AsyncMock,
            side_effect=HTTPException(status_code=404, detail="User not found"),
        ):
            response = await client.get("/api/v1/users/id/999")

        assert response.status_code == 404


class TestGetUserByUuid:
    async def test_get_user_by_uuid(self, client):
        mock_user = _mock_user_public()
        with patch(
            "src.routers.users.read_user_by_uuid",
            new_callable=AsyncMock,
            return_value=mock_user,
        ):
            response = await client.get("/api/v1/users/uuid/user_admin")

        assert response.status_code == 200
        body = response.json()
        assert body["user_uuid"] == "user_admin"

    async def test_get_user_by_uuid_not_found(self, client):
        with patch(
            "src.routers.users.read_user_by_uuid",
            new_callable=AsyncMock,
            side_effect=HTTPException(
                status_code=404, detail="User not found"
            ),
        ):
            response = await client.get("/api/v1/users/uuid/nonexistent")

        assert response.status_code == 404


class TestGetUserByUsername:
    async def test_get_user_by_username(self, client):
        mock_user = _mock_user_public()
        with patch(
            "src.routers.users.read_user_by_username",
            new_callable=AsyncMock,
            return_value=mock_user,
        ):
            response = await client.get("/api/v1/users/username/admin")

        assert response.status_code == 200
        body = response.json()
        assert body["username"] == "admin"

    async def test_get_user_by_username_not_found(self, client):
        with patch(
            "src.routers.users.read_user_by_username",
            new_callable=AsyncMock,
            side_effect=HTTPException(
                status_code=404, detail="User not found"
            ),
        ):
            response = await client.get("/api/v1/users/username/nonexistent")

        assert response.status_code == 404


class TestSignupRateLimit:
    """kuploy/learnhouse#45: the two open sign-up endpoints are throttled."""

    @pytest.mark.parametrize("path", ["/api/v1/users/1", "/api/v1/users/"])
    async def test_over_limit_is_refused_before_creating(self, client, path):
        body = {
            "username": "limited",
            "first_name": "",
            "last_name": "",
            "email": "limited@test.com",
            "password": "Password123!",
        }
        with patch(
            "src.routers.users.check_signup_email_rate_limit", return_value=(False, 600)
        ) as limiter, patch(
            "src.routers.users.create_user", new_callable=AsyncMock
        ) as in_org, patch(
            "src.routers.users.create_user_without_org", new_callable=AsyncMock
        ) as without_org:
            response = await client.post(path, json=body)

        assert response.status_code == 429
        assert response.headers["Retry-After"] == "600"
        limiter.assert_called_once_with("limited@test.com")
        in_org.assert_not_awaited()
        without_org.assert_not_awaited()


@pytest.mark.parametrize("path", ["/api/v1/users/1", "/api/v1/users/"])
async def test_signup_over_the_instance_total_is_refused_before_creating(client, path):
    """FORK (kuploy): the open sign-up routes count toward the total."""
    body = {
        "username": "crowded",
        "first_name": "",
        "last_name": "",
        "email": "crowded@test.com",
        "password": "Password123!",
    }
    with patch(
        "src.routers.users.check_signup_email_rate_limit", return_value=(True, 0)
    ), patch(
        "src.routers.users.enforce_signup_total_rate_limit"
    ), patch(
        "src.routers.users.enforce_signup_total_rate_limit",
        side_effect=HTTPException(status_code=429),
    ), patch(
        "src.routers.users.create_user", new_callable=AsyncMock
    ) as in_org, patch(
        "src.routers.users.create_user_without_org", new_callable=AsyncMock
    ) as without_org:
        response = await client.post(path, json=body)

    assert response.status_code == 429
    in_org.assert_not_awaited()
    without_org.assert_not_awaited()


class TestSignupClosedByInstance:
    """kuploy/learnhouse#29: no password sign-up when an instance is the sign-in."""

    BODY = {
        "username": "newcomer",
        "first_name": "",
        "last_name": "",
        "email": "newcomer@test.com",
        "password": "Password123!",
    }
    ENV = (
        "LEARNHOUSE_KUPLOY_CLIENT_ID",
        "LEARNHOUSE_KUPLOY_CLIENT_SECRET",
        "LEARNHOUSE_KUPLOY_ISSUER",
    )

    @pytest.mark.parametrize("path", ["/api/v1/users/1", "/api/v1/users/"])
    async def test_refused_when_the_instance_is_wired(self, client, monkeypatch, path):
        for name in self.ENV:
            monkeypatch.setenv(name, "x")
        with patch(
            "src.routers.users.create_user", new_callable=AsyncMock
        ) as in_org, patch(
            "src.routers.users.create_user_without_org", new_callable=AsyncMock
        ) as without_org:
            response = await client.post(path, json=self.BODY)

        assert response.status_code == 403
        in_org.assert_not_awaited()
        without_org.assert_not_awaited()

    @pytest.mark.parametrize("missing", ENV)
    async def test_open_while_half_configured(self, client, monkeypatch, missing):
        for name in self.ENV:
            monkeypatch.setenv(name, "x")
        monkeypatch.delenv(missing)
        with patch(
            "src.routers.users.check_signup_email_rate_limit", return_value=(True, 0)
        ), patch(
            "src.routers.users.enforce_signup_total_rate_limit"
        ), patch(
            "src.routers.users.create_user_without_org",
            new_callable=AsyncMock,
            side_effect=HTTPException(status_code=418),
        ) as without_org:
            await client.post("/api/v1/users/", json=self.BODY)

        without_org.assert_awaited_once()

    async def test_invite_code_signup_stays(self, client, monkeypatch):
        for name in self.ENV:
            monkeypatch.setenv(name, "x")
        with patch(
            "src.routers.users.check_invite_acceptance_rate_limit",
            return_value=(True, 0),
        ), patch(
            "src.routers.users.get_org_join_mechanism",
            new_callable=AsyncMock,
            return_value="inviteOnly",
        ), patch(
            "src.routers.users.create_user_with_invite",
            new_callable=AsyncMock,
            side_effect=HTTPException(status_code=418),
        ) as with_invite:
            await client.post("/api/v1/users/1/invite/abc", json=self.BODY)

        with_invite.assert_awaited_once()
