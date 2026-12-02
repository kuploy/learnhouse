"""
FORK (kuploy-learnhouse#58): tests for the `allow_academy_passwords` switch.

Every row here calls the rule and asserts the answer. None of them reads the
source of anything: a rule this one can be broken by a one-character edit that
leaves every name in place, and the switch's whole job is to decide who gets
into the courses.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException, Response

from src.db.organization_config import OrganizationConfig
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.security.security import security_hash_password
from src.services.auth.kuploy import (
    may_use_academy_password,
    org_allows_academy_passwords,
)

PASSWORD = "Correct-Horse-9!"


async def _config(db, org, *, allow=None, version="2.0", members=None):
    """An org config row, as `get_org_join_mechanism` would find one."""
    section = "admin_toggles" if version.startswith("2") else "features"
    body = dict(members or {})
    if allow is not None:
        body["allow_academy_passwords"] = allow
    db.add(
        OrganizationConfig(
            org_id=org.id,
            config={"config_version": version, section: {"members": body}},
            creation_date="now",
            update_date="now",
        )
    )
    await db.commit()


async def _member(db, org, *, uid=901, email="trainee@test.com", username="Trainee1"):
    user = User(
        id=uid,
        username=username,
        first_name="T",
        last_name="T",
        email=email,
        password=security_hash_password(PASSWORD),
        user_uuid=f"user_{uid}",
        email_verified=True,
        creation_date="now",
        update_date="now",
    )
    db.add(user)
    await db.commit()
    if org is not None:
        db.add(
            UserOrganization(
                user_id=uid,
                org_id=org.id,
                role_id=4,
                creation_date="now",
                update_date="now",
            )
        )
        await db.commit()
    return user


@pytest.fixture
def instance_is_the_sign_in():
    with patch(
        "src.services.auth.kuploy.instance_is_the_sign_in", return_value=True
    ):
        yield


class TestOrgAllowsAcademyPasswords:
    @pytest.mark.asyncio
    async def test_no_instance_sign_in_leaves_passwords_alone(self, db, org):
        # No config row either: an Academy standing on its own has nothing
        # else to sign in with, so the switch must not reach it.
        with patch(
            "src.services.auth.kuploy.instance_is_the_sign_in", return_value=False
        ):
            assert await org_allows_academy_passwords(org.id, db) is True

    @pytest.mark.asyncio
    async def test_no_config_row_refuses(self, db, org, instance_is_the_sign_in):
        assert await org_allows_academy_passwords(org.id, db) is False

    @pytest.mark.asyncio
    async def test_a_row_without_the_key_refuses(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, members={"signup_mode": "open"})
        assert await org_allows_academy_passwords(org.id, db) is False

    @pytest.mark.asyncio
    async def test_switched_on_allows(self, db, org, instance_is_the_sign_in):
        await _config(db, org, allow=True)
        assert await org_allows_academy_passwords(org.id, db) is True

    @pytest.mark.asyncio
    async def test_switched_on_in_a_v1_row_allows(
        self, db, org, instance_is_the_sign_in
    ):
        # A v1 row keeps members under `features`, not `admin_toggles`. Read
        # the wrong section and a tenant who turned passwords back on is
        # refused anyway.
        await _config(db, org, allow=True, version="1.0")
        assert await org_allows_academy_passwords(org.id, db) is True

    @pytest.mark.asyncio
    async def test_switched_off_refuses(self, db, org, instance_is_the_sign_in):
        await _config(db, org, allow=False)
        assert await org_allows_academy_passwords(org.id, db) is False


class TestMayUseAcademyPassword:
    @pytest.mark.asyncio
    async def test_one_allowing_org_is_enough_for_its_own_member(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, allow=True)
        user = await _member(db, org)
        assert await may_use_academy_password(user, db) is True

    @pytest.mark.asyncio
    async def test_one_refusing_org_refuses_the_whole_account(
        self, db, org, other_org, instance_is_the_sign_in
    ):
        # The account belongs to both. A password session is not scoped to one
        # org, so the org that says no decides. Flip this to "any org allows"
        # and a learner removed from the instance keeps the courses of the org
        # that removed them.
        await _config(db, org, allow=True)
        await _config(db, other_org, allow=False)
        user = await _member(db, org)
        db.add(
            UserOrganization(
                user_id=user.id,
                org_id=other_org.id,
                role_id=4,
                creation_date="now",
                update_date="now",
            )
        )
        await db.commit()
        assert await may_use_academy_password(user, db) is False

    @pytest.mark.asyncio
    async def test_an_account_in_no_org_is_refused(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, allow=True)
        user = await _member(db, None, uid=902, email="guest@test.com")
        assert await may_use_academy_password(user, db) is False

    @pytest.mark.asyncio
    async def test_an_unknown_email_is_refused(self, db, instance_is_the_sign_in):
        assert await may_use_academy_password(None, db) is False

    @pytest.mark.asyncio
    async def test_the_install_admin_keeps_its_password(
        self, db, org, instance_is_the_sign_in
    ):
        # Everything off, and `admin` still gets in: it is the way back if the
        # instance sign-in breaks.
        await _config(db, org, allow=False)
        admin = await _member(
            db, org, uid=903, email="owner@test.com", username="admin"
        )
        admin.is_superadmin = True
        db.add(admin)
        await db.commit()
        assert await may_use_academy_password(admin, db) is True

    @pytest.mark.asyncio
    async def test_a_superadmin_who_is_not_admin_is_refused(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        other = await _member(
            db, org, uid=904, email="other@test.com", username="Other1"
        )
        other.is_superadmin = True
        db.add(other)
        await db.commit()
        assert await may_use_academy_password(other, db) is False


class TestLoginRefusesThePassword:
    """The route, not the rule: `/login` is handed no org id."""

    async def _login(self, db, mock_request, email="trainee@test.com"):
        from src.routers.auth import login

        with patch(
            "src.routers.auth.check_login_rate_limit", return_value=(True, 0)
        ), patch("src.routers.auth.set_auth_cookies"), patch(
            "src.routers.auth.update_login_info", new_callable=AsyncMock
        ), patch(
            "src.routers.auth.get_deployment_mode", return_value="oss"
        ):
            return await login(
                request=mock_request,
                response=Response(),
                username=email,
                password=PASSWORD,
                db_session=db,
            )

    @pytest.mark.asyncio
    async def test_the_right_password_is_refused_while_the_switch_is_off(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        await _member(db, org)
        with pytest.raises(HTTPException) as exc:
            await self._login(db, mock_request)
        assert exc.value.status_code == 403
        assert exc.value.detail["code"] == "PASSWORD_SIGN_IN_DISABLED"

    @pytest.mark.asyncio
    async def test_the_same_password_works_once_it_is_on(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=True)
        await _member(db, org)
        body = await self._login(db, mock_request)
        assert body["tokens"]["access_token"]
        assert body["user"].email == "trainee@test.com"
