"""An org API token may look a user up by UUID, and nothing else under /users.

Cloud grades a lab by calling ``GET /api/v1/users/uuid/{user_uuid}`` to turn
the uuid in the ``assignment_submitted`` webhook into the numeric id the
grading endpoints take. The whole ``/users`` router is mounted behind
``get_non_api_token_user``, which 403s every token, so that call failed and no
lab was ever graded (#109).

These tests mount the two routers the way ``src/router.py`` does and drive
them with a real ``APITokenUser``, so they fail if the uuid route is moved
back under the token-rejecting mount, if the second mount is dropped, or if
its dependency is swapped for one that refuses tokens.
"""

import re
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from src.core.events.database import get_db_session
from src.db.users import APITokenUser, UserReadPublic
from src.routers.users import router as users_router
from src.routers.users import token_readable_router
from src.security.api_token_utils import (
    require_authenticated_user_or_api_token,
    require_non_api_token_user,
)
from src.security.auth import get_authenticated_user, get_current_user


# Cloud's own token shape: it holds the ``assignments`` rights bucket, which is
# what reaches the grading endpoints and what the uuid lookup now also requires
# (see ``_verify_token_may_read_a_learner``). A token without it is refused by
# the service — pinned in ``test_users_uuid_token_org_scope.py``.
TOKEN_USER = APITokenUser(
    id=7,
    org_id=1,
    token_name="cloud",
    rights={"assignments": {"action_read": True}},
)

LOOKED_UP = UserReadPublic(
    id=42,
    username="trainee",
    first_name="Tra",
    last_name="Inee",
    user_uuid="user_trainee",
    email_verified=True,
    avatar_image="",
    bio="",
)


async def _non_api_token_user(user=Depends(get_current_user)):
    """The same helper src/router.py defines, over the same dependency."""
    return await require_non_api_token_user(user)


@pytest.fixture
def app(db):
    """The /users mounts, in the order and with the dependencies src/router.py uses."""
    app = FastAPI()
    app.include_router(
        token_readable_router,
        prefix="/api/v1/users",
        dependencies=[Depends(require_authenticated_user_or_api_token)],
    )
    app.include_router(
        users_router,
        prefix="/api/v1/users",
        dependencies=[Depends(_non_api_token_user)],
    )
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: TOKEN_USER
    # the handler takes the caller through its own Depends; the router-level
    # dependency calls the same function directly and is patched in `client`.
    app.dependency_overrides[get_authenticated_user] = lambda: TOKEN_USER
    yield app
    app.dependency_overrides.clear()


@pytest.fixture
async def client(app):
    # require_authenticated_user_or_api_token calls get_authenticated_user as a
    # plain function, not through Depends, so an override cannot reach it.
    with patch(
        "src.security.auth.get_authenticated_user",
        new_callable=AsyncMock,
        return_value=TOKEN_USER,
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c


class TestApiTokenUuidLookup:
    async def test_token_may_read_a_user_by_uuid(self, client):
        with patch(
            "src.routers.users.read_user_by_uuid",
            new_callable=AsyncMock,
            return_value=LOOKED_UP,
        ):
            response = await client.get("/api/v1/users/uuid/user_trainee")

        assert response.status_code == 200
        # the numeric id is the whole point of the call
        assert response.json()["id"] == 42

    async def test_the_restricted_view_is_what_comes_back(self, client):
        """A token learns no email and no superadmin flag from this route."""
        with patch(
            "src.routers.users.read_user_by_uuid",
            new_callable=AsyncMock,
            return_value=LOOKED_UP,
        ):
            response = await client.get("/api/v1/users/uuid/user_trainee")

        assert response.status_code == 200
        body = response.json()
        assert "email" not in body
        assert "is_superadmin" not in body
        assert "signup_method" not in body

    async def test_exactly_one_path_under_users_admits_a_token(self, client):
        """One door, not the wall: every other route under /users answers 403.

        Walks both mounted routers rather than naming a couple of paths, so a
        second route dropped onto ``token_readable_router`` later fails here
        instead of passing. It cannot see a THIRD mount added at ``/users`` in
        ``src/router.py``; ``tests/test_root_router.py`` asserts the mount list
        at that prefix is exactly these two routers. So this pins the routers,
        and that one pins the file that mounts them.
        """
        admitted = []
        for route in list(token_readable_router.routes) + list(users_router.routes):
            path = re.sub(r"\{[^}]+\}", "x", "/api/v1/users" + route.path)
            for method in sorted(route.methods):
                response = await client.request(method, path)
                if response.status_code == 403 and "API tokens cannot access this resource" in str(
                    response.json().get("detail", "")
                ):
                    continue
                admitted.append((method, path, response.status_code))

        assert [(m, p) for m, p, _ in admitted] == [("GET", "/api/v1/users/uuid/x")], admitted
