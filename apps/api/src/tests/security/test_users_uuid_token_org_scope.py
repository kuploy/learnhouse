"""A token resolving a user uuid stays inside its own organization.

#110 opened ``GET /api/v1/users/uuid/{user_uuid}`` to org API tokens so cloud
can turn the uuid in an ``assignment_submitted`` webhook into the numeric id
the grading endpoints take. Nothing else on that route holds the organization
boundary: ``_verify_api_token_org_boundary`` (``src/security/auth.py``) only
compares an ``org_id`` it finds in the path or the query string, and this route
carries neither. So a token for one org could resolve another org's learner —
name, username, avatar, bio — which is the one thing ``APITokenUser.org_id``
exists to prevent (learnhouse#111).

These run the real service against real tables, not a patch, because the
membership JOIN and the generic 404 are the whole fix.
"""

from datetime import datetime

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.db.organizations import Organization
from src.db.user_organizations import UserOrganization
from src.db.users import (
    AnonymousUser,
    APITokenUser,
    PublicUser,
    SuperadminAPITokenUser,
    User,
)
from src.services.users.users import read_user_by_uuid

ASSIGNMENTS_READ = {"assignments": {"action_read": True}}


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/", "headers": []})


async def _org(db, org_id: int, slug: str) -> Organization:
    org = Organization(
        id=org_id,
        name=slug,
        slug=slug,
        email=f"{slug}@example.com",
        org_uuid=f"org_{slug}",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(org)
    await db.commit()
    return org


async def _learner(db, user_id: int, org_id: int) -> User:
    user = User(
        id=user_id,
        username=f"trainee{user_id}",
        first_name="Tra",
        last_name="Inee",
        email=f"trainee{user_id}@example.com",
        password="hashed",
        user_uuid=f"user_trainee{user_id}",
    )
    db.add(user)
    await db.commit()
    db.add(
        UserOrganization(
            user_id=user_id,
            org_id=org_id,
            role_id=1,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
    )
    await db.commit()
    return user


@pytest.fixture
async def two_orgs(db):
    """Org 1 with learner 1, org 2 with learner 2. No shared membership."""
    await _org(db, 1, "kagny")
    await _org(db, 2, "other")
    await _learner(db, 1, 1)
    await _learner(db, 2, 2)


class TestTokenOrgScope:
    async def test_a_token_reads_its_own_organizations_learner(self, db, two_orgs):
        token = APITokenUser(id=7, org_id=1, token_name="cloud", rights=ASSIGNMENTS_READ)

        result = await read_user_by_uuid(_request(), db, token, "user_trainee1")

        # the numeric id is what the grading call needs
        assert result.id == 1

    async def test_a_token_cannot_read_another_organizations_learner(self, db, two_orgs):
        token = APITokenUser(id=7, org_id=1, token_name="cloud", rights=ASSIGNMENTS_READ)

        with pytest.raises(HTTPException) as refused:
            await read_user_by_uuid(_request(), db, token, "user_trainee2")

        assert refused.value.status_code == 404

    async def test_the_refusal_does_not_say_the_uuid_exists_elsewhere(self, db, two_orgs):
        """A foreign learner and a uuid nobody has answer identically.

        A 403 "not in this organization" would confirm the uuid is real, which
        is the same leak in miniature.
        """
        token = APITokenUser(id=7, org_id=1, token_name="cloud", rights=ASSIGNMENTS_READ)

        with pytest.raises(HTTPException) as foreign:
            await read_user_by_uuid(_request(), db, token, "user_trainee2")
        with pytest.raises(HTTPException) as absent:
            await read_user_by_uuid(_request(), db, token, "user_nobody")

        assert (foreign.value.status_code, foreign.value.detail) == (
            absent.value.status_code,
            absent.value.detail,
        )

    async def test_a_token_without_assignments_read_is_refused(self, db, two_orgs):
        """Any valid token reaches the route; only the grading right gets through it."""
        for rights in (None, {}, {"courses": {"action_read": True}}, {"assignments": {}}):
            token = APITokenUser(id=7, org_id=1, token_name="cloud", rights=rights)

            with pytest.raises(HTTPException) as refused:
                await read_user_by_uuid(_request(), db, token, "user_trainee1")

            assert refused.value.status_code == 403, rights
            assert "assignments" in refused.value.detail, rights


def _person(user_id: int, *, superadmin: bool = False) -> PublicUser:
    return PublicUser(
        id=user_id,
        username=f"trainee{user_id}",
        first_name="Tra",
        last_name="Inee",
        email=f"trainee{user_id}@example.com",
        user_uuid=f"user_trainee{user_id}",
        is_superadmin=superadmin,
    )


class TestSessionOrgScope:
    """A signed-in person is held to the organizations they are in (#111).

    The older half of the same gap: before this, any session turned any
    learner's uuid into name, username, avatar and bio, whatever organization
    that learner was in.
    """

    async def test_a_person_reads_a_learner_from_their_own_organization(self, db, two_orgs):
        result = await read_user_by_uuid(_request(), db, _person(1), "user_trainee1")

        assert result.id == 1

    async def test_a_person_cannot_read_another_organizations_learner(self, db, two_orgs):
        with pytest.raises(HTTPException) as refused:
            await read_user_by_uuid(_request(), db, _person(1), "user_trainee2")

        assert refused.value.status_code == 404

    async def test_a_session_refusal_does_not_say_the_uuid_exists_elsewhere(self, db, two_orgs):
        """Same reasoning as the token case: a 403 would confirm the uuid."""
        with pytest.raises(HTTPException) as foreign:
            await read_user_by_uuid(_request(), db, _person(1), "user_trainee2")
        with pytest.raises(HTTPException) as absent:
            await read_user_by_uuid(_request(), db, _person(1), "user_nobody")

        assert (foreign.value.status_code, foreign.value.detail) == (
            absent.value.status_code,
            absent.value.detail,
        )

    async def test_membership_of_the_targets_organization_is_what_opens_it(self, db, two_orgs):
        """The same caller and the same uuid, one membership apart.

        Nothing else about the caller changes, so a lookup that answered off
        some other column could not pass both halves of this.
        """
        caller = _person(1)
        with pytest.raises(HTTPException):
            await read_user_by_uuid(_request(), db, caller, "user_trainee2")

        db.add(
            UserOrganization(
                user_id=1,
                org_id=2,
                role_id=1,
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()

        assert (await read_user_by_uuid(_request(), db, caller, "user_trainee2")).id == 2

    async def test_a_superadmin_session_still_reads_any_organization(self, db, two_orgs):
        result = await read_user_by_uuid(
            _request(), db, _person(1, superadmin=True), "user_trainee2"
        )

        assert result.id == 2

    async def test_an_anonymous_caller_resolves_nothing(self, db, two_orgs):
        """Not reachable through the route, which 401s before the service runs.

        ``AnonymousUser.id`` is 0 and no membership row names it, so the scoped
        branch answers 404. Pinned because that is the branch it takes, not
        because the route can hand one in.
        """
        with pytest.raises(HTTPException) as refused:
            await read_user_by_uuid(_request(), db, AnonymousUser(), "user_trainee2")

        assert refused.value.status_code == 404

    async def test_a_person_in_no_organization_resolves_nothing_not_even_themselves(
        self, db, two_orgs
    ):
        """A signed-in session with no membership is ordinary, not exotic.

        Kuploy SSO signup calls ``create_user_without_org`` and then
        ``join_open_org`` (``services/auth/kuploy.py:381,391``), and that join
        returns without joining whenever the org cannot be resolved, has no
        config row, or is invite-only (``:514,523,531``) -- its own docstring
        says such a person "land[s] as a guest". For a caller like that the
        membership JOIN matches no row at all, so every uuid answers 404,
        their own included. Pinned so the next person to widen this route sees
        the case; no caller in ``apps/web`` exercises it today.
        """
        loner = User(
            id=9,
            username="trainee9",
            first_name="Tra",
            last_name="Inee",
            email="trainee9@example.com",
            password="hashed",
            user_uuid="user_trainee9",
        )
        db.add(loner)
        await db.commit()

        with pytest.raises(HTTPException) as own:
            await read_user_by_uuid(_request(), db, _person(9), "user_trainee9")
        with pytest.raises(HTTPException) as someone_elses:
            await read_user_by_uuid(_request(), db, _person(9), "user_trainee1")

        assert own.value.status_code == 404
        assert someone_elses.value.status_code == 404

    async def test_a_superadmin_token_reads_any_organization_by_its_type_alone(
        self, db, two_orgs
    ):
        """Reviewer B's finding: the ``isinstance`` half was unpinned.

        ``SuperadminAPITokenUser`` has no ``is_superadmin`` field and its
        ``id`` is 0, "NOT a user id" (``db/users.py:140-152``). So reducing the
        branch to the ``getattr`` alone drops this shape into the scoped
        branch, where id 0 matches no membership row and every uuid answers
        404 -- a cross-org token that reads nothing. The type test is what
        keeps it out of there, and this is the only test that says so.
        """
        token = SuperadminAPITokenUser(token_name="probe")

        assert token.id == 0
        assert not hasattr(token, "is_superadmin")
        assert (await read_user_by_uuid(_request(), db, token, "user_trainee1")).id == 1
        assert (await read_user_by_uuid(_request(), db, token, "user_trainee2")).id == 2
