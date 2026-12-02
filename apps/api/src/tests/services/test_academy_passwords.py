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
from sqlmodel import select

from src.db.organization_config import OrganizationConfig
from src.db.user_organizations import UserOrganization
from src.db.users import User
from src.security.security import security_hash_password
from src.services.auth.kuploy import (
    AMR_MAGIC_LINK,
    AMR_PASSWORD,
    AMR_SSO,
    may_renew_session,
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


def _request_carrying(refresh_token):
    """A real Request with the refresh cookie set.

    Not a Mock: `Request.cookies` is a read-only property, and the point of
    these rows is that the live route reads the live token.
    """
    from starlette.requests import Request

    from src.routers.auth import JWT_REFRESH_COOKIE_NAME

    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/auth/refresh",
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("1.2.3.4", 1234),
            "headers": [
                (b"host", b"testserver"),
                (
                    b"cookie",
                    f"{JWT_REFRESH_COOKIE_NAME}={refresh_token}".encode(),
                ),
            ],
        }
    )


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


class TestRefreshStopsRenewingAPasswordSession:
    """The blocker both reviewers measured (6142673946, 6142680253).

    Without this, turning the switch off takes the login form away and nothing
    else: a tab already open keeps calling `/auth/refresh` and gets a fresh
    pair for up to the refresh token's 30 days. Every row here drives the real
    route with a real token, because the bug was never in the rule -- it was in
    a door that never asked it.
    """

    async def _refresh(
        self, db, mock_request, *, amr, email="trainee@test.com", mark=None
    ):
        """Drive the real route. `mark` lets a row watch the jti be consumed."""
        from src.routers.auth import JWT_REFRESH_COOKIE_NAME, refresh
        from src.security.auth import create_refresh_token

        data = {"sub": email}
        if amr is not None:
            data["amr"] = amr
        request = _request_carrying(create_refresh_token(data))
        with patch(
            "src.routers.auth.check_refresh_rate_limit", return_value=(True, 0)
        ), patch(
            "src.routers.auth._is_token_revoked_for_user", return_value=False
        ), patch(
            "src.routers.auth._mark_refresh_jti_used",
            mark if mark is not None else Mock(return_value=True),
        ), patch(
            "src.routers.auth.get_cookie_domain_for_request", return_value=None
        ), patch("src.routers.auth.is_request_secure", return_value=False):
            return await refresh(
                request=request, response=Response(), db_session=db
            )

    @pytest.mark.asyncio
    async def test_a_password_session_stops_renewing_once_the_switch_is_off(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        await _member(db, org)
        with pytest.raises(HTTPException) as exc:
            await self._refresh(db, mock_request, amr=AMR_PASSWORD)
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_an_sso_session_keeps_renewing_while_the_switch_is_off(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        """The row that stops the obvious fix from being the wrong one.

        `/login` and `/oauth` used to mint the identical payload, so asking the
        password rule in `refresh` without reading `amr` would log out every
        instance-SSO session in an org that turned passwords off -- the exact
        people the switch exists to push through that door.
        """
        await _config(db, org, allow=False)
        await _member(db, org)
        body = await self._refresh(db, mock_request, amr=AMR_SSO)
        assert body["access_token"]

    @pytest.mark.asyncio
    async def test_a_magic_link_session_keeps_renewing_while_the_switch_is_off(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        await _member(db, org)
        body = await self._refresh(db, mock_request, amr=AMR_MAGIC_LINK)
        assert body["access_token"]

    @pytest.mark.asyncio
    async def test_an_unmarked_session_is_treated_as_a_password_one(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        """Every token minted before this shipped carries no `amr`.

        Refusing them is the deliberate call: read as SSO instead, the switch
        would do nothing for a month for anyone already signed in.
        """
        await _config(db, org, allow=False)
        await _member(db, org)
        with pytest.raises(HTTPException) as exc:
            await self._refresh(db, mock_request, amr=None)
        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_a_password_session_renews_while_the_switch_is_on(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=True)
        await _member(db, org)
        body = await self._refresh(db, mock_request, amr=AMR_PASSWORD)
        assert body["access_token"]

    @pytest.mark.asyncio
    async def test_the_rotated_pair_keeps_its_amr(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        """Dropping `amr` on rotation would refuse the SSO session one hop later.

        So this renews twice, feeding the SECOND call the refresh token the
        FIRST one handed back.
        """
        from src.routers.auth import JWT_REFRESH_COOKIE_NAME, refresh

        await _config(db, org, allow=False)
        await _member(db, org)
        first = await self._refresh(db, mock_request, amr=AMR_SSO)

        request = _request_carrying(first["refresh_token"])
        with patch(
            "src.routers.auth.check_refresh_rate_limit", return_value=(True, 0)
        ), patch(
            "src.routers.auth._is_token_revoked_for_user", return_value=False
        ), patch(
            "src.routers.auth._mark_refresh_jti_used", return_value=True
        ), patch(
            "src.routers.auth.get_cookie_domain_for_request", return_value=None
        ), patch("src.routers.auth.is_request_secure", return_value=False):
            second = await refresh(
                request=request, response=Response(), db_session=db
            )
        assert second["access_token"]

    @pytest.mark.asyncio
    async def test_a_refused_renewal_does_not_consume_the_jti(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        """The gate runs BEFORE the jti is spent, and that order is load-bearing.

        Both reviewers found this one surviving: moving the
        `may_renew_session` call below the jti block left every other row
        green, because they all stub the marker with a plain `return_value`
        and so cannot see whether it ran (review 6142860910 wrote the pin;
        review 6142845795 measured the same survivor).

        What the wrong order costs: the refused call spends the token, the tab
        retries with it, the retry is read as a replay, and
        `revoke_user_sessions_before` takes out every session the account has
        -- the instance-SSO ones this switch exists to keep included.
        """
        await _config(db, org, allow=False)
        await _member(db, org)
        mark = Mock(return_value=True)
        with pytest.raises(HTTPException):
            await self._refresh(db, mock_request, amr=AMR_PASSWORD, mark=mark)
        mark.assert_not_called()


class TestTheRenewalRuleItself:
    """`may_renew_session` on its own, so the two arms are pinned apart."""

    @pytest.mark.asyncio
    async def test_a_non_password_door_never_asks_the_switch(self, db):
        asked = Mock(side_effect=AssertionError("the switch was asked"))
        with patch("src.services.auth.kuploy.may_use_academy_password", asked):
            assert await may_renew_session(AMR_SSO, None, db) is True
            assert await may_renew_session(AMR_MAGIC_LINK, None, db) is True

    @pytest.mark.asyncio
    async def test_a_password_door_returns_whatever_the_switch_says(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        member = await _member(db, org)
        assert await may_renew_session(AMR_PASSWORD, member, db) is False
        assert await may_renew_session(None, member, db) is False


class TestTheInstallAdminExemptionNeedsBothHalves:
    """Reviewer A's surviving mutant (6142673946).

    Dropping `and getattr(user, "is_superadmin", False)` left all 90 green, so
    the exemption quietly became "whoever holds the name `admin`". That is the
    whole difference between Ed's "the operator's own account" and anyone who
    gets that username, so it needs its own row even though
    `services/users/users.py:134` refuses a second account with it today.
    """

    @pytest.mark.asyncio
    async def test_the_name_admin_without_superadmin_is_refused(
        self, db, org, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        impostor = await _member(
            db, org, uid=905, email="admin2@test.com", username="admin"
        )
        assert getattr(impostor, "is_superadmin", False) is not True
        assert await may_use_academy_password(impostor, db) is False


class TestTheConfigVersionDefault:
    """`[core] reviewer`'s nit (6142680253): every `_config` row wrote a version,
    so flipping the `"1.0"` default to `"2.0"` left 56/56 green."""

    @pytest.mark.asyncio
    async def test_a_row_with_no_config_version_is_read_as_v1(
        self, db, org, instance_is_the_sign_in
    ):
        db.add(
            OrganizationConfig(
                org_id=org.id,
                config={"features": {"members": {"allow_academy_passwords": True}}},
                creation_date="now",
                update_date="now",
            )
        )
        await db.commit()
        assert await org_allows_academy_passwords(org.id, db) is True


class TestTheMintsCarryTheMarker:
    """The refresh gate is only as good as what the doors stamp.

    Without these, dropping `amr` from a mint is invisible: the session simply
    becomes unmarked, and unmarked means "password", so an SSO or magic-link
    session would be refused the first time an org turns passwords off. That is
    the regression the marker was invented to avoid, so each mint is pinned at
    the mint.
    """

    def _amr(self, token):
        import jwt as _jwt

        from src.security.auth import ALGORITHM, SECRET_KEY

        return _jwt.decode(
            token, SECRET_KEY, algorithms=[ALGORITHM],
            options={"verify_exp": False},
        ).get("amr")

    @pytest.mark.asyncio
    async def test_the_instance_sso_door_stamps_sso(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        """Drives `/oauth` itself, so the stamp is read off the real mint."""
        from src.routers.auth import ThirdPartyLogin, third_party_login

        member = await _member(db, org)
        captured = {}

        def _capture(response, access, refresh_token, request):
            captured["access"] = access
            captured["refresh"] = refresh_token

        with patch(
            "src.routers.auth.set_auth_cookies", side_effect=_capture
        ), patch(
            "src.routers.auth.signWithKuploy",
            new_callable=AsyncMock,
            return_value=member,
        ):
            body = await third_party_login(
                request=mock_request,
                response=Response(),
                body=ThirdPartyLogin(provider="kuploy", id_token="t"),
                db_session=db,
                current_user=SimpleNamespace(id=0),
            )

        assert self._amr(body["tokens"]["access_token"]) == AMR_SSO
        assert self._amr(body["tokens"]["refresh_token"]) == AMR_SSO

    @pytest.mark.asyncio
    async def test_the_password_door_stamps_password(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        from src.routers.auth import login

        await _config(db, org, allow=True)
        await _member(db, org)
        with patch(
            "src.routers.auth.check_login_rate_limit", return_value=(True, 0)
        ), patch("src.routers.auth.set_auth_cookies"), patch(
            "src.routers.auth.update_login_info", new_callable=AsyncMock
        ), patch("src.routers.auth.get_deployment_mode", return_value="oss"):
            body = await login(
                request=mock_request,
                response=Response(),
                username="trainee@test.com",
                password=PASSWORD,
                db_session=db,
            )
        assert self._amr(body["tokens"]["access_token"]) == AMR_PASSWORD
        assert self._amr(body["tokens"]["refresh_token"]) == AMR_PASSWORD

    @pytest.mark.asyncio
    async def test_the_magic_link_door_stamps_magic_link(self):
        """Reads the `data` the mint was CALLED with.

        The magic-link path mints from `consume_magic_link_token`, whose own
        tests already stub `create_access_token`, so the token itself never
        exists here. Asserting the call's payload is what pins the stamp --
        drop it from the mint and this row reds.
        """
        from unittest.mock import MagicMock

        from src.services.admin.admin import consume_magic_link_token

        payload = {
            "sub": "someone@test.com",
            "purpose": "magic_link",
            "org_id": 1,
            "redirect_to": "/dashboard",
            "jti": "stamp-jti",
        }
        user_row = MagicMock(id=99, email=payload["sub"])
        rows = [user_row, MagicMock()]
        scalars = MagicMock()
        scalars.first.side_effect = lambda: rows.pop(0)
        execute_result = MagicMock()
        execute_result.scalars.return_value = scalars
        db_mock = AsyncMock()
        db_mock.execute.return_value = execute_result

        redis_client = MagicMock()
        redis_client.set.return_value = True
        fake_cfg = MagicMock()
        fake_cfg.redis_config.redis_connection_string = "redis://fake"

        with patch(
            "src.security.auth.decode_jwt", return_value=payload
        ), patch(
            "src.services.admin.admin._validate_magic_link_redirect",
            return_value="/dashboard",
        ), patch(
            "src.services.admin.admin.create_access_token",
            return_value="a",
        ) as mk_access, patch(
            "src.services.admin.admin.create_refresh_token",
            return_value="r",
        ) as mk_refresh, patch(
            "redis.Redis.from_url", return_value=redis_client
        ), patch(
            "config.config.get_learnhouse_config", return_value=fake_cfg
        ):
            await consume_magic_link_token(token="t", db_session=db_mock)

        assert mk_access.call_args.kwargs["data"]["amr"] == AMR_MAGIC_LINK
        assert mk_refresh.call_args.kwargs["data"]["amr"] == AMR_MAGIC_LINK


class TestVerifyEmailIsAPasswordDoorToo:
    """The fourth way in, found by review 6142845795 and measured there.

    Sign-up is not gated, so on an org with open sign-up anybody could
    register with an email and a password, click the link in their own inbox,
    and read the courses for the access token's eight hours -- never touching
    the instance button, on an org whose switch is off. The docs page and
    `MembersAdminToggle` both say the instance is the only door, so the code
    closes it rather than the sentences being softened.
    """

    async def _verify(self, db, mock_request, email="trainee@test.com"):
        from src.routers.auth import VerifyEmailRequest, api_verify_email

        member = (
            await db.execute(select(User).where(User.email == email))
        ).scalars().first()
        with patch(
            "src.routers.auth.check_email_verification_rate_limit",
            return_value=(True, None),
        ), patch(
            "src.routers.auth.verify_email_token",
            new_callable=AsyncMock,
            return_value=(member, "Email verified"),
        ), patch("src.routers.auth.set_auth_cookies") as cookies:
            body = await api_verify_email(
                request=mock_request,
                response=Response(),
                body=VerifyEmailRequest(
                    token="t", user_uuid="u", org_uuid="o"
                ),
                db_session=db,
            )
        return body, cookies

    @pytest.mark.asyncio
    async def test_no_session_is_issued_while_the_switch_is_off(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=False)
        await _member(db, org)
        body, cookies = await self._verify(db, mock_request)
        # The verification itself still happened -- only the free session is
        # withheld, and no cookie reaches the browser.
        assert body["message"] == "Email verified"
        assert body["tokens"] is None
        cookies.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_session_is_issued_and_stamped_while_it_is_on(
        self, db, org, mock_request, instance_is_the_sign_in
    ):
        await _config(db, org, allow=True)
        await _member(db, org)
        body, cookies = await self._verify(db, mock_request)
        assert body["tokens"]["access_token"]
        cookies.assert_called_once()
        # Stamped `password`, because that is what it is: without the stamp
        # the session is unmarked, unmarked means password anyway, and the
        # docstring's "every token minted before this shipped" stops being
        # the whole of it.
        assert (
            TestTheMintsCarryTheMarker()._amr(body["tokens"]["access_token"])
            == AMR_PASSWORD
        )
        assert (
            TestTheMintsCarryTheMarker()._amr(body["tokens"]["refresh_token"])
            == AMR_PASSWORD
        )
