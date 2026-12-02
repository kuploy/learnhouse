"""Tests for src/services/users/users.py."""

import json
import time

from datetime import datetime
from io import BytesIO
from unittest.mock import AsyncMock, Mock, patch

import jwt
from types import SimpleNamespace
import pytest
from fastapi import HTTPException, UploadFile
from sqlmodel import select

from src.db.organizations import Organization
from src.db.roles import RoleRead
from src.db.user_organizations import UserOrganization
from src.db.users import (
    AnonymousUser,
    InternalUser,
    PublicUser,
    User,
    UserCreate,
    UserReadPublic,
    UserUpdate,
    UserUpdatePassword,
)
from src.security.security import security_hash_password
from src.services.auth.kuploy import signWithKuploy
from src.services.auth.utils import signWithGoogle
from src.services.users.users import (
    authorize_user_action,
    create_user,
    create_user_without_org,
    create_user_with_invite,
    delete_user_by_id,
    get_user_session,
    read_user_by_id,
    read_user_by_username,
    read_user_by_uuid,
    security_get_user,
    update_user,
    update_user_avatar,
    update_user_password,
    rbac_check,
)


def _user_create(
    username: str,
    email: str,
    *,
    password: str = "Password123!",
    first_name: str = "New",
    last_name: str = "User",
):
    return UserCreate(
        username=username,
        first_name=first_name,
        last_name=last_name,
        email=email,
        password=password,
    )


# ---------------------------------------------------------------------------
# read_user_by_id
# ---------------------------------------------------------------------------


class TestReadUserById:
    @pytest.mark.asyncio
    async def test_read_user_by_id_found(self, mock_request, db, admin_user):
        result = await read_user_by_id(mock_request, db, admin_user, 1)

        assert isinstance(result, UserReadPublic)
        assert result.id == 1
        assert result.username == "admin"
        assert result.user_uuid == "user_admin"

    @pytest.mark.asyncio
    async def test_read_user_by_id_not_found(self, mock_request, db, admin_user):
        with pytest.raises(HTTPException) as exc_info:
            await read_user_by_id(mock_request, db, admin_user, 999)

        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# read_user_by_uuid
# ---------------------------------------------------------------------------


class TestReadUserByUuid:
    @pytest.mark.asyncio
    async def test_read_user_by_uuid_found(self, mock_request, db, admin_user):
        result = await read_user_by_uuid(mock_request, db, admin_user, "user_admin")

        assert isinstance(result, UserReadPublic)
        assert result.user_uuid == "user_admin"
        assert result.username == "admin"

    @pytest.mark.asyncio
    async def test_read_user_by_uuid_not_found(self, mock_request, db, admin_user):
        with pytest.raises(HTTPException) as exc_info:
            await read_user_by_uuid(mock_request, db, admin_user, "user_nonexistent")

        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# read_user_by_username
# ---------------------------------------------------------------------------


class TestReadUserByUsername:
    @pytest.mark.asyncio
    async def test_read_user_by_username_found(self, mock_request, db, admin_user):
        result = await read_user_by_username(mock_request, db, admin_user, "admin")

        assert isinstance(result, UserReadPublic)
        assert result.username == "admin"
        assert result.id == 1

    @pytest.mark.asyncio
    async def test_read_user_by_username_not_found(self, mock_request, db, admin_user):
        with pytest.raises(HTTPException) as exc_info:
            await read_user_by_username(mock_request, db, admin_user, "nonexistent")

        assert exc_info.value.status_code == 404


# ---------------------------------------------------------------------------
# delete_user_by_id
# ---------------------------------------------------------------------------


class TestDeleteUserById:
    @pytest.mark.asyncio
    @patch(
        "src.services.users.users.authorization_verify_if_user_is_anon",
        new_callable=AsyncMock,
    )
    @patch(
        "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
        new_callable=AsyncMock,
    )
    async def test_delete_user_by_id(
        self, mock_rbac_roles, mock_rbac_anon, mock_request, db, admin_user, org
    ):
        # Create a separate user to delete (id=10)
        user_to_delete = User(
            id=10,
            username="deleteme",
            first_name="Delete",
            last_name="Me",
            email="deleteme@test.com",
            password="hashed",
            user_uuid="user_deleteme",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(user_to_delete)
        await db.commit()

        uo = UserOrganization(
            user_id=10,
            org_id=org.id,
            role_id=1,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(uo)
        await db.commit()

        seen = []

        async def forget(org_id, user_ids, db_session):
            email = (
                await db_session.exec(select(User.email).where(User.id == 10))
            ).first()
            seen.append((org_id, user_ids, email))

        with patch("src.services.orgs.invites.forget_invitations", forget):
            result = await delete_user_by_id(mock_request, db, admin_user, 10)
        assert result == {"detail": "User deleted successfully"}
        # Cleared while the address could still be read.
        assert seen == [(org.id, [10], "deleteme@test.com")]

        # Verify the user no longer exists
        assert (await db.exec(select(User).where(User.id == 10))).first() is None

        # Verify the UserOrganization link is also gone
        assert (
            (await db.exec(
                select(UserOrganization).where(UserOrganization.user_id == 10)
            )).first()
            is None
        )

        # The org still has another admin (admin_user), so it must be kept.
        assert (
            await db.exec(select(Organization).where(Organization.id == org.id))
        ).first() is not None

    @pytest.mark.asyncio
    @patch(
        "src.services.users.users.authorization_verify_if_user_is_anon",
        new_callable=AsyncMock,
    )
    @patch(
        "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
        new_callable=AsyncMock,
    )
    async def test_delete_user_deletes_sole_admin_org_only(
        self, mock_rbac_roles, mock_rbac_anon, mock_request, db, admin_user, org
    ):
        """Deleting a user wipes orgs they solely administer, keeps the rest."""
        # org (id=1) already has admin_user as admin. Add a second org where the
        # user-to-delete is the ONLY admin — that one should be deleted with them.
        solo_org = Organization(
            id=777,
            name="Solo Org",
            slug="solo-org",
            email="solo@org.com",
            org_uuid="org_solo",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(solo_org)
        await db.commit()

        user_to_delete = User(
            id=20,
            username="soloadmin",
            first_name="Solo",
            last_name="Admin",
            email="soloadmin@test.com",
            password="hashed",
            user_uuid="user_soloadmin",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(user_to_delete)
        await db.commit()

        # Sole admin of solo_org, and a plain (non-admin) member of the shared org.
        db.add(UserOrganization(
            user_id=20, org_id=solo_org.id, role_id=1,
            creation_date=str(datetime.now()), update_date=str(datetime.now()),
        ))
        db.add(UserOrganization(
            user_id=20, org_id=org.id, role_id=3,
            creation_date=str(datetime.now()), update_date=str(datetime.now()),
        ))
        await db.commit()

        result = await delete_user_by_id(mock_request, db, admin_user, 20)
        assert result == {"detail": "User deleted successfully"}

        # The sole-admin org is gone...
        assert (
            await db.exec(select(Organization).where(Organization.id == solo_org.id))
        ).first() is None
        # ...while the shared org (still has admin_user) survives.
        assert (
            await db.exec(select(Organization).where(Organization.id == org.id))
        ).first() is not None
        # And no dangling memberships for the deleted user remain.
        assert (
            await db.exec(select(UserOrganization).where(UserOrganization.user_id == 20))
        ).first() is None

    @pytest.mark.asyncio
    @patch(
        "src.services.users.users.authorization_verify_if_user_is_anon",
        new_callable=AsyncMock,
    )
    @patch(
        "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
        new_callable=AsyncMock,
    )
    async def test_delete_user_skips_missing_admin_org(
        self, mock_rbac_roles, mock_rbac_anon, mock_request, db, admin_user
    ):
        """An admin membership pointing at a missing org is safely skipped."""
        user_to_delete = User(
            id=30,
            username="orphanadmin",
            first_name="Orphan",
            last_name="Admin",
            email="orphanadmin@test.com",
            password="hashed",
            user_uuid="user_orphanadmin",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(user_to_delete)
        await db.commit()

        # Admin membership referencing an org row that does not exist. FK
        # enforcement is off in the test engine, so this orphaned link exercises
        # the defensive "org already gone" guard in delete_user_by_id.
        db.add(UserOrganization(
            user_id=30, org_id=99999, role_id=1,
            creation_date=str(datetime.now()), update_date=str(datetime.now()),
        ))
        await db.commit()

        result = await delete_user_by_id(mock_request, db, admin_user, 30)
        assert result == {"detail": "User deleted successfully"}

        assert (await db.exec(select(User).where(User.id == 30))).first() is None
        assert (
            await db.exec(select(UserOrganization).where(UserOrganization.user_id == 30))
        ).first() is None


class TestCreateAndUpdateUser:
    @pytest.mark.asyncio
    async def test_create_user_and_update_flows(
        self, mock_request, db, admin_user, org
    ):
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.track",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.dispatch_webhooks",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.send_account_creation_email"
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.get_deployment_mode",
            return_value="oss",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user(
                mock_request,
                db,
                admin_user,
                UserCreate(
                    username="newuser",
                    first_name="New",
                    last_name="User",
                    email="newuser@test.com",
                    password="Password123!",
                ),
                org.id,
            )

            updated = await update_user(
                mock_request,
                db,
                created.id,
                admin_user,
                UserUpdate(
                    username="updateduser",
                    first_name="Updated",
                    last_name="User",
                    email="updateduser@test.com",
                    avatar_image="",
                    bio="bio",
                    details={},
                    profile={},
                ),
            )

        assert created.email_verified is True
        assert updated.username == "updateduser"

    @pytest.mark.asyncio
    async def test_create_user_branch_modes_and_duplicate_guards(
        self, mock_request, db, admin_user, org
    ):
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch("src.services.users.users.check_limits_with_usage"), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.track",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.dispatch_webhooks",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ) as mock_verification_email, patch(
            "src.services.users.users.send_account_creation_email"
        ) as mock_account_email, patch(
            "src.services.users.users.get_deployment_mode",
            return_value="saas",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("saas-user", "saas-user@test.com"),
                org.id,
            )

            oauth_created = await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("oauth-user", "oauth-user@test.com"),
                org.id,
                is_oauth=True,
                signup_provider="google",
            )

            with pytest.raises(HTTPException) as username_exc:
                await create_user(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("saas-user", "duplicate-user@test.com"),
                    org.id,
                )

            with pytest.raises(HTTPException) as email_exc:
                await create_user(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("duplicate-email", "saas-user@test.com"),
                    org.id,
                )

        assert created.email_verified is False
        assert created.signup_method == "email"
        assert oauth_created.email_verified is True
        assert oauth_created.signup_method == "google"
        assert mock_verification_email.await_count == 1
        mock_account_email.assert_called_once()
        assert username_exc.value.status_code == 400
        assert email_exc.value.status_code == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["oss", "ee"])
    async def test_password_signup_into_org_sends_welcome(
        self, mock_request, db, admin_user, org, mode
    ):
        """kuploy/learnhouse#45: outside SaaS a password sign-up got no email."""
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch("src.services.users.users.check_limits_with_usage"), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.track", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.dispatch_webhooks", new_callable=AsyncMock
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ) as mock_verification_email, patch(
            "src.services.users.users.send_account_creation_email"
        ) as mock_account_email, patch(
            "src.services.users.users.get_deployment_mode", return_value=mode
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("pw-user", "pw-user@test.com"),
                org.id,
            )

        mock_account_email.assert_called_once()
        assert mock_account_email.call_args.kwargs["email"] == created.email
        mock_verification_email.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_create_user_missing_org(self, mock_request, db, admin_user):
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch("src.services.users.users.check_limits_with_usage"), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.track",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.dispatch_webhooks",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.get_deployment_mode",
            return_value="saas",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await create_user(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("missing-org", "missing-org@test.com"),
                    999,
                )

        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_create_user_without_org_and_duplicate_guards(
        self, mock_request, db, admin_user
    ):
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch(
            "src.services.users.users.send_account_creation_email"
        ), patch(
            "src.services.users.users.get_deployment_mode",
            return_value="oss",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user_without_org(
                mock_request,
                db,
                admin_user,
                UserCreate(
                    username="solo",
                    first_name="Solo",
                    last_name="User",
                    email="solo@test.com",
                    password="Password123!",
                ),
            )

            with pytest.raises(HTTPException) as dup_exc:
                await create_user_without_org(
                    mock_request,
                    db,
                    admin_user,
                    UserCreate(
                        username="solo",
                        first_name="Solo",
                        last_name="User",
                        email="solo2@test.com",
                        password="Password123!",
                    ),
                )

        assert created.username == "solo"
        assert dup_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_create_user_rejects_missing_org_and_weak_password(
        self, mock_request, db, admin_user
    ):
        weak_validation = Mock(
            is_valid=False,
            errors=["too short"],
            requirements=["length"],
        )
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=weak_validation,
        ):
            with pytest.raises(HTTPException) as weak_exc:
                await create_user(
                    mock_request,
                    db,
                    admin_user,
                    UserCreate(
                        username="weak",
                        first_name="Weak",
                        last_name="User",
                        email="weak@test.com",
                        password="weak",
                    ),
                    999,
                )

        assert weak_exc.value.status_code == 400


class TestUserPasswordAvatarSession:
    @pytest.mark.asyncio
    async def test_update_password_avatar_and_session(
        self, mock_request, db, admin_user, org
    ):
        user = await db.get(User, admin_user.id)
        user.password = security_hash_password("old-password")
        db.add(user)
        await db.commit()
        upload = UploadFile(filename="avatar.png", file=BytesIO(b"avatar"))

        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.upload_avatar",
            new_callable=AsyncMock,
            return_value="avatar.png",
        ):
            avatar_updated = await update_user_avatar(
                mock_request, db, admin_user, upload
            )

        updated_password = await update_user_password(
            mock_request,
            db,
            admin_user,
            admin_user.id,
            UserUpdatePassword(
                old_password="old-password",
                new_password="NewPassword123!",
            ),
        )
        session = await get_user_session(mock_request, db, admin_user)

        assert avatar_updated.avatar_image == "avatar.png"
        assert updated_password.id == admin_user.id
        assert len(session.roles) == 1
        assert isinstance(session.roles[0].role, RoleRead)

    @pytest.mark.asyncio
    async def test_update_password_guards(self, mock_request, db, admin_user, regular_user):
        weak_validation = Mock(
            is_valid=False,
            errors=["too short"],
            requirements=["length"],
        )
        with pytest.raises(HTTPException) as own_exc:
            await update_user_password(
                mock_request,
                db,
                admin_user,
                regular_user.id,
                UserUpdatePassword(old_password="x", new_password="NewPassword123!"),
            )
        assert own_exc.value.status_code == 403

        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=weak_validation,
        ):
            with pytest.raises(HTTPException) as weak_exc:
                await update_user_password(
                    mock_request,
                    db,
                    admin_user,
                    admin_user.id,
                    UserUpdatePassword(old_password="hashed_password", new_password="weak"),
                )
        assert weak_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_update_user_avatar_failure_and_wrong_password(
        self, mock_request, db, admin_user
    ):
        user = await db.get(User, admin_user.id)
        user.password = security_hash_password("old-password")
        db.add(user)
        await db.commit()
        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.upload_avatar",
            new_callable=AsyncMock,
            side_effect=Exception("boom"),
        ):
            with pytest.raises(HTTPException) as avatar_exc:
                await update_user_avatar(
                    mock_request,
                    db,
                    admin_user,
                    UploadFile(filename="avatar.png", file=BytesIO(b"avatar")),
                )
        assert avatar_exc.value.status_code == 400

        with pytest.raises(HTTPException) as password_exc:
            await update_user_password(
                mock_request,
                db,
                admin_user,
                admin_user.id,
                UserUpdatePassword(old_password="wrong", new_password="NewPassword123!"),
            )
        assert password_exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_create_user_without_org_branch_modes_and_duplicate_email(
        self, mock_request, db, admin_user
    ):
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ) as mock_verification_email, patch(
            "src.services.users.users.send_account_creation_email"
        ) as mock_account_email, patch(
            "src.services.users.users.get_deployment_mode",
            return_value="saas",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user_without_org(
                mock_request,
                db,
                admin_user,
                _user_create("platform-user", "platform-user@test.com"),
            )

            oauth_created = await create_user_without_org(
                mock_request,
                db,
                admin_user,
                _user_create("platform-oauth", "platform-oauth@test.com"),
                is_oauth=True,
                signup_provider="google",
            )

            with pytest.raises(HTTPException) as dup_email_exc:
                await create_user_without_org(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("platform-email-dup", "platform-user@test.com"),
                )

        assert created.email_verified is False
        assert oauth_created.email_verified is True
        assert mock_verification_email.await_count == 1
        mock_account_email.assert_called_once()
        assert dup_email_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_create_user_without_org_weak_password_and_email_failure(
        self, mock_request, db, admin_user
    ):
        weak_validation = Mock(
            is_valid=False,
            errors=["too short"],
            requirements=["length"],
        )

        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=weak_validation,
        ):
            with pytest.raises(HTTPException) as weak_exc:
                await create_user_without_org(
                    mock_request,
                    db,
                    admin_user,
                    _user_create(
                        "weak-platform",
                        "weak-platform@test.com",
                        password="weak",
                    ),
                )
        assert weak_exc.value.status_code == 400

        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
        ) as mock_send, patch(
            "src.services.users.users.get_deployment_mode",
            return_value="saas",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            created = await create_user_without_org(
                mock_request,
                db,
                admin_user,
                _user_create("weak-platform-ok", "weak-platform-ok@test.com"),
            )

        assert created.email_verified is False
        mock_send.assert_awaited_once()

        # Surface that send-email failures are intentionally not swallowed —
        # callers may need to react (e.g., roll back analytics, notify ops).
        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ), patch(
            "src.services.users.email_verification.send_verification_email",
            new_callable=AsyncMock,
            side_effect=Exception("boom"),
        ), patch(
            "src.services.users.users.get_deployment_mode",
            return_value="saas",
        ), patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            with pytest.raises(Exception, match="boom"):
                await create_user_without_org(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("weak-platform-fail", "weak-platform-fail@test.com"),
                )

    @pytest.mark.asyncio
    async def test_create_user_with_invite_success_and_redis_update(
        self, mock_request, db, admin_user, org
    ):
        fake_redis = Mock()
        fake_redis.get.return_value = json.dumps({"pending": True})
        fake_redis.ttl.return_value = 90

        with patch(
            "src.services.users.users.get_invite_code",
            new_callable=AsyncMock,
            return_value={"usergroup_id": 12},
        ), patch(
            "src.services.users.users.create_user",
            new_callable=AsyncMock,
            return_value=Mock(id=77, email="invite@test.com"),
        ) as create_mock, patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.add_users_to_usergroup",
            new_callable=AsyncMock,
        ) as mock_add_users_to_usergroup, patch(
            "src.services.users.users.get_learnhouse_config",
            return_value=Mock(redis_config=Mock(redis_connection_string="redis://test")),
        ), patch(
            "src.services.users.users.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            result = await create_user_with_invite(
                mock_request,
                db,
                admin_user,
                _user_create("invite-user", "invite@test.com"),
                org.id,
                "INVITE123",
            )

        assert result.id == 77
        # FORK (kuploy): without the code, the sign-up counts in the open total.
        assert create_mock.await_args.kwargs["invite_code"] == "INVITE123"
        mock_add_users_to_usergroup.assert_awaited_once()
        args = mock_add_users_to_usergroup.await_args.args
        assert isinstance(args[2], InternalUser)
        assert args[3] == 12
        assert args[4] == "77"
        fake_redis.set.assert_called_once()
        assert fake_redis.set.call_args.kwargs["ex"] == 90
        assert json.loads(fake_redis.set.call_args.args[1])["pending"] is False

    @pytest.mark.asyncio
    async def test_create_user_with_invite_missing_code_and_redis_failure(
        self, mock_request, db, admin_user, org
    ):
        with patch(
            "src.services.users.users.get_invite_code",
            new_callable=AsyncMock,
            return_value=None,
        ):
            with pytest.raises(HTTPException) as missing_code_exc:
                await create_user_with_invite(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("invite-missing", "invite-missing@test.com"),
                    org.id,
                    "BADCODE",
                )

        assert missing_code_exc.value.status_code == 400

        with patch(
            "src.services.users.users.get_invite_code",
            new_callable=AsyncMock,
            return_value={"usergroup_id": None},
        ), patch(
            "src.services.users.users.create_user",
            new_callable=AsyncMock,
            return_value=Mock(id=78, email="invite-redis@test.com"),
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.get_learnhouse_config",
            return_value=Mock(redis_config=Mock(redis_connection_string="redis://test")),
        ), patch(
            "src.services.users.users.redis.Redis.from_url",
            side_effect=Exception("boom"),
        ), patch(
            "src.services.users.users.logging.getLogger"
        ) as mock_get_logger:
            mock_logger = Mock()
            mock_get_logger.return_value = mock_logger

            result = await create_user_with_invite(
                mock_request,
                db,
                admin_user,
                _user_create("invite-redis", "invite-redis@test.com"),
                org.id,
                "CODE2",
            )

        assert result.id == 78
        mock_logger.warning.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_org", [True, False])
    async def test_signup_total_counts_only_a_signup_that_creates_an_account(
        self, mock_request, db, admin_user, regular_user, org, with_org
    ):
        """FORK (kuploy)"""

        async def sign_up(username, email):
            body = _user_create(username, email)
            if with_org:
                return await create_user(mock_request, db, admin_user, body, org.id)
            return await create_user_without_org(mock_request, db, admin_user, body)

        with patch(
            "src.services.users.users.rbac_check", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.enforce_signup_total_rate_limit",
            side_effect=HTTPException(status_code=429),
        ) as total:
            with pytest.raises(HTTPException) as taken:
                await sign_up("someone-new", regular_user.email)
            assert taken.value.status_code == 400
            total.assert_not_called()

            with pytest.raises(HTTPException) as full:
                await sign_up("capped", "capped@test.com")
            assert full.value.status_code == 429

        total.assert_called_once_with()
        found = await db.execute(select(User).where(User.email == "capped@test.com"))
        assert found.scalars().first() is None

    @pytest.mark.asyncio
    async def test_invite_signup_counts_its_code_and_not_the_open_total(
        self, mock_request, db, admin_user, org
    ):
        """FORK (kuploy)"""
        with patch(
            "src.services.users.users.rbac_check", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.users.users.enforce_invite_signup_rate_limit",
            side_effect=HTTPException(status_code=429),
        ) as per_code:
            with pytest.raises(HTTPException) as full:
                await create_user(
                    mock_request,
                    db,
                    admin_user,
                    _user_create("invited", "invited@test.com"),
                    org.id,
                    signup_provider="invite",
                    invite_code="CODE1234",
                )

        assert full.value.status_code == 429
        per_code.assert_called_once_with(org.id, "CODE1234")
        total.assert_not_called()
        found = await db.execute(select(User).where(User.email == "invited@test.com"))
        assert found.scalars().first() is None

    @pytest.mark.asyncio
    async def test_update_user_and_related_missing_and_duplicate_paths(
        self, mock_request, db, admin_user, regular_user
    ):
        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ), patch(
            "src.services.users.users.authorization_verify_if_user_is_anon",
            new_callable=AsyncMock,
        ):
            with pytest.raises(HTTPException) as missing_user_exc:
                await update_user(
                    mock_request,
                    db,
                    999,
                    admin_user,
                    UserUpdate(
                        username="missing",
                        first_name="Missing",
                        last_name="User",
                        email="missing@test.com",
                        avatar_image="",
                        bio="",
                        details={},
                        profile={},
                    ),
                )

            with pytest.raises(HTTPException) as email_dup_exc:
                await update_user(
                    mock_request,
                    db,
                    regular_user.id,
                    regular_user,
                    UserUpdate(
                        username="regular-unique",
                        first_name="Regular",
                        last_name="User",
                        email=admin_user.email,
                        avatar_image="",
                        bio="",
                        details={},
                        profile={},
                    ),
                )

            with pytest.raises(HTTPException) as username_dup_exc:
                await update_user(
                    mock_request,
                    db,
                    regular_user.id,
                    regular_user,
                    UserUpdate(
                        username="admin",
                        first_name="Regular",
                        last_name="User",
                        email="regular-unique@test.com",
                        avatar_image="",
                        bio="",
                        details={},
                        profile={},
                    ),
                )

        assert missing_user_exc.value.status_code == 400
        assert email_dup_exc.value.status_code == 400
        assert username_dup_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_update_user_avatar_and_password_missing_users(
        self, mock_request, db, admin_user
    ):
        ghost_user = PublicUser(
            id=999,
            username="ghost",
            first_name="Ghost",
            last_name="User",
            email="ghost@test.com",
            user_uuid="user_ghost",
        )

        with pytest.raises(HTTPException) as avatar_exc:
            await update_user_avatar(mock_request, db, ghost_user, None)
        assert avatar_exc.value.status_code == 400

        user_row = await db.get(User, admin_user.id)
        await db.delete(user_row)
        await db.commit()

        with patch(
            "src.services.users.users.validate_password_complexity",
            return_value=Mock(is_valid=True),
        ):
            with pytest.raises(HTTPException) as password_exc:
                await update_user_password(
                    mock_request,
                    db,
                    admin_user,
                    admin_user.id,
                    UserUpdatePassword(
                        old_password="old-password",
                        new_password="NewPassword123!",
                    ),
                )

        assert password_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_get_session_authorize_and_delete_missing_user(
        self, mock_request, db, admin_user
    ):
        user_row = await db.get(User, admin_user.id)
        await db.delete(user_row)
        await db.commit()

        with pytest.raises(HTTPException) as session_exc:
            await get_user_session(mock_request, db, admin_user)
        assert session_exc.value.status_code == 400

        with pytest.raises(HTTPException) as auth_exc:
            await authorize_user_action(
                mock_request,
                db,
                admin_user,
                "resource_x",
                "read",
            )
        assert auth_exc.value.status_code == 400

        with pytest.raises(HTTPException) as delete_exc:
            await delete_user_by_id(mock_request, db, admin_user, admin_user.id)
        assert delete_exc.value.status_code == 400

    @pytest.mark.asyncio
    async def test_rbac_check_anonymous_and_self_and_other_paths(
        self, mock_request, db, admin_user, regular_user
    ):
        anonymous = AnonymousUser()

        assert await rbac_check(mock_request, anonymous, "create", "user_x", db)
        assert await rbac_check(mock_request, anonymous, "read", "user_x", db)

        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_auth_verify, patch(
            "src.services.users.users.authorization_verify_if_user_is_anon",
            new_callable=AsyncMock,
        ) as mock_anon_verify:
            assert await rbac_check(
                mock_request,
                admin_user,
                "update",
                admin_user.user_uuid,
                db,
            )
            mock_anon_verify.assert_awaited_once_with(admin_user.id)
            mock_auth_verify.assert_not_awaited()

            await rbac_check(
                mock_request,
                admin_user,
                "delete",
                regular_user.user_uuid,
                db,
            )

        mock_auth_verify.assert_awaited_once_with(
            mock_request,
            admin_user.id,
            "delete",
            regular_user.user_uuid,
            db,
        )


class TestSecurityHelpers:
    @pytest.mark.asyncio
    async def test_authorize_user_action_and_security_get_user(
        self, mock_request, db, admin_user
    ):
        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
            return_value=True,
        ):
            assert await authorize_user_action(
                mock_request, db, admin_user, "resource_x", "read"
            ) is True

        fetched = await security_get_user(mock_request, db, admin_user.email)
        missing = await security_get_user(mock_request, db, "missing@test.com")

        assert fetched is not None
        assert fetched.email == admin_user.email
        assert missing is None

    @pytest.mark.asyncio
    async def test_authorize_user_action_denied_and_duplicate_update(
        self, mock_request, db, admin_user, regular_user
    ):
        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
            return_value=False,
        ):
            with pytest.raises(HTTPException) as auth_exc:
                await authorize_user_action(
                    mock_request, db, admin_user, "resource_x", "delete"
                )
        assert auth_exc.value.status_code == 403

        with patch(
            "src.services.users.users.authorization_verify_based_on_roles_and_authorship",
            new_callable=AsyncMock,
        ):
            with pytest.raises(HTTPException) as update_exc:
                await update_user(
                    mock_request,
                    db,
                    regular_user.id,
                    admin_user,
                    UserUpdate(
                        username="admin",
                        first_name="Regular",
                        last_name="User",
                        email=regular_user.email,
                        avatar_image="",
                        bio="",
                        details={},
                        profile={},
                    ),
                )
        assert update_exc.value.status_code == 400


class TestWelcomeEmailFailure:
    """kuploy/learnhouse#34: a welcome email must not decide whether someone can sign in."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_org", [True, False])
    # KeyError: the sender can also fail while building the message, before send_email.
    @pytest.mark.parametrize(
        "error",
        [
            HTTPException(status_code=503, detail="Email service temporarily unavailable"),
            KeyError("account_creation.heading"),
        ],
        ids=["send_fails", "build_fails"],
    )
    async def test_kuploy_sign_in_survives_a_throwing_sender(
        self, mock_request, db, org, with_org, error, monkeypatch
    ):
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_ID", "academy-sso")
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_SECRET", "s" * 32)
        email = f"trainee-{with_org}@test.com".lower()
        id_token = jwt.encode(
            {
                "sub": "user-1",
                "aud": "academy-sso",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "email": email,
                "email_verified": True,
            },
            "s" * 32,
            algorithm="HS256",
        )

        with patch("src.services.users.users.check_limits_with_usage"), patch(
            "src.services.users.users.increase_feature_usage"
        ), patch(
            "src.services.users.users.track", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.dispatch_webhooks", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.send_account_creation_email",
            side_effect=error,
        ) as sender:
            signed_in = await signWithKuploy(
                mock_request,
                id_token,
                org.id if with_org else None,
                AnonymousUser(),
                db,
            )

        sender.assert_called_once()
        assert signed_in.email == email
        assert (await db.exec(select(User).where(User.email == email))).first()


class TestSignupCapOrderAndExemption:
    """FORK (kuploy-cloud#1476): per-organization first, then the instance.

    The order is the decided behaviour and not an accident of where the lines
    sit. A tenant that has taken its 30 for the hour must be told so by its own
    cap, not by the instance total that every other tenant shares -- otherwise
    one busy tenant spends the ceiling and the refusal a second tenant sees
    came from someone else's intake.
    """

    @pytest.mark.asyncio
    async def test_an_open_signup_takes_the_org_cap_then_the_instance_total(
        self, mock_request, db, admin_user, org
    ):
        """FORK (kuploy-cloud#1476)"""
        order = Mock()
        with patch(
            "src.services.users.users.rbac_check", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.users.users.enforce_signup_total_rate_limit"
        ) as total:
            order.attach_mock(org_cap, "org")
            order.attach_mock(total, "total")
            await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("ordered", "ordered@test.com"),
                org.id,
            )

        assert [name for name, _, _ in order.mock_calls] == ["org", "total"]
        org_cap.assert_called_once_with(org.id)
        total.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_an_invited_learner_is_counted_against_neither_cap(
        self, mock_request, db, admin_user, org
    ):
        """FORK (kuploy-cloud#1476): the exemption covers the per-org cap too.

        The caps exist to stop a stranger minting accounts. An invited learner
        was let in by the tenant itself, so failing them at learner 31 would
        break the tenant's own intake -- and the invite code has a cap of its
        own, which is what counts them.
        """
        with patch(
            "src.services.users.users.rbac_check", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.users.users.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.users.users.enforce_invite_signup_rate_limit"
        ) as per_code:
            await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("invited", "invited@test.com"),
                org.id,
                invite_code="CODE1234",
            )

        per_code.assert_called_once_with(org.id, "CODE1234")
        org_cap.assert_not_called()
        total.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_invited_learner_arriving_by_sso_is_exempt_too(
        self, mock_request, db, admin_user, org
    ):
        """FORK (kuploy-cloud#1476): round 2 got this backwards.

        An SSO sign-up only reaches `create_user` WITH an org id when the
        router found a pending invite for that address — `routers/auth.py:574`
        sets `org_id = None` otherwise, and `services/auth/kuploy.py:217`
        branches on exactly that. So this shape is an invited learner, and it
        carries no `invite_code` of its own to be counted by the per-code cap.

        Round 2 counted it, which refused a school's invited cohort at 31 in an
        hour: the kuploy-learnhouse#45 lockout the exemption exists to avoid.
        This test fails if that is done again.
        """
        with patch(
            "src.services.users.users.rbac_check", new_callable=AsyncMock
        ), patch(
            "src.services.users.users.check_limits_with_usage"
        ), patch(
            "src.services.users.users.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.users.users.enforce_signup_total_rate_limit"
        ) as total:
            await create_user(
                mock_request,
                db,
                admin_user,
                _user_create("invitedsso", "invitedsso@test.com"),
                org.id,
                is_oauth=True,
            )

        org_cap.assert_not_called()
        total.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_uninvited_sso_signup_is_capped_before_the_account_exists(
        self, mock_request, db, org, monkeypatch
    ):
        """FORK (kuploy-cloud#1476): the pin sits where the ROUTE decides.

        Asking `create_user` with an org id and `is_oauth=True` cannot see this
        — that shape only happens when a pending invite was found. An UNINVITED
        SSO sign-up arrives with `org_id = None` and goes to
        `create_user_without_org`, which has no per-org call at all, so the one
        open intake on an Academy took no cap until this landed.

        Driven through `signWithKuploy`, because a mutation cannot measure a
        call that is absent: the only thing that proves the cap is on this path
        is walking the path.

        The order is asserted, not just the call. The welcome email goes out
        inside `create_user_without_org`, so a cap charged afterwards has
        already let the thing it bounds happen.
        """
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_ID", "academy-sso")
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_SECRET", "s" * 32)
        id_token = jwt.encode(
            {
                "sub": "user-uninvited",
                "aud": "academy-sso",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "email": "stranger@test.com",
                "email_verified": True,
            },
            "s" * 32,
            algorithm="HS256",
        )

        order = Mock()
        with patch(
            "src.services.auth.kuploy.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.kuploy.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.kuploy.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=1, email="stranger@test.com"),
        ) as created, patch(
            "src.services.auth.kuploy.join_open_org", new_callable=AsyncMock
        ):
            order.attach_mock(org_cap, "cap")
            order.attach_mock(created, "created")
            await signWithKuploy(
                mock_request,
                id_token,
                None,
                AnonymousUser(),
                db,
                requested_org_id=org.id,
            )

        org_cap.assert_called_once_with(org.id)
        total.assert_not_called()
        assert [name for name, _, _ in order.mock_calls] == ["cap", "created"]

    @pytest.mark.asyncio
    async def test_an_uninvited_sso_signup_with_no_org_takes_the_instance_total(
        self, mock_request, db, monkeypatch
    ):
        """FORK (kuploy-cloud#1476): a bound rather than a hole.

        Where no organization resolves there is nothing to charge a per-org cap
        against, so the instance total stands in. Without this the uncapped
        case comes back by the side door.
        """
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_ID", "academy-sso")
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_SECRET", "s" * 32)
        id_token = jwt.encode(
            {
                "sub": "user-noorg",
                "aud": "academy-sso",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "email": "noorg@test.com",
                "email_verified": True,
            },
            "s" * 32,
            algorithm="HS256",
        )

        with patch(
            "src.services.auth.kuploy.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.kuploy.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.kuploy.resolve_signup_org_id",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "src.services.auth.kuploy.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=2, email="noorg@test.com"),
        ), patch(
            "src.services.auth.kuploy.join_open_org", new_callable=AsyncMock
        ):
            await signWithKuploy(
                mock_request, id_token, None, AnonymousUser(), db
            )

        org_cap.assert_not_called()
        total.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_the_cap_is_charged_against_the_org_the_join_resolves(
        self, mock_request, db, org, monkeypatch
    ):
        """FORK (kuploy-cloud#1476): a surviving mutant found this missing.

        Replacing `resolve_signup_org_id(...)` with a bare `requested_org_id`
        left every other test green. On a single-tenancy instance those two are
        NOT the same: the browser's org id rides on a cookie that can fail to
        arrive, and `join_open_org` ignores it and takes the default org. So the
        cap would have been charged against one organization while the account
        landed in another -- and the lifting of that helper out of
        `join_open_org` exists precisely so the two cannot drift.

        The requested id here is deliberately an organization that does not
        exist, so passing it through unresolved cannot accidentally agree.
        """
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_ID", "academy-sso")
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_SECRET", "s" * 32)
        id_token = jwt.encode(
            {
                "sub": "user-cookieless",
                "aud": "academy-sso",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
                "email": "cookieless@test.com",
                "email_verified": True,
            },
            "s" * 32,
            algorithm="HS256",
        )
        stale_org_id = org.id + 4242

        # A SECOND organization, because one row cannot tell "oldest" from
        # "newest": with a single org in the database, reversing the ordering
        # inside the resolver changes nothing and the mutation survives for a
        # reason that has nothing to do with the code. Neither slug is
        # "default", so the ordering branch is the one under test.
        from src.db.organizations import Organization as _Organization

        db.add(
            _Organization(
                id=org.id + 1,
                name="Later Org",
                slug="later-org",
                email="later@org.com",
                org_uuid="org_later",
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()

        single = Mock()
        single.hosting_config.tenancy = "single"
        with patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=single
        ), patch(
            "src.services.auth.kuploy.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.kuploy.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=3, email="cookieless@test.com"),
        ), patch(
            "src.services.auth.kuploy.join_open_org", new_callable=AsyncMock
        ):
            await signWithKuploy(
                mock_request,
                id_token,
                None,
                AnonymousUser(),
                db,
                requested_org_id=stale_org_id,
            )

        org_cap.assert_called_once_with(org.id)

    @pytest.mark.asyncio
    async def test_the_join_resolves_the_org_the_same_way_the_cap_does(
        self, mock_request, db, org, monkeypatch
    ):
        """FORK (kuploy-cloud#1476): the other half of the shared resolver.

        A second surviving mutant: making `join_open_org` use the raw
        `requested_org_id` left everything green, so only the cap's side of
        `resolve_signup_org_id` was measured. The extraction's whole claim is
        that the two agree, and a claim with one half unpinned is a claim that
        can quietly stop being true.

        This is behaviour that predates #1476 -- it was inline in
        `join_open_org` before the lift -- so this test does not change it, it
        only holds it still.
        """
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_ID", "academy-sso")
        monkeypatch.setenv("LEARNHOUSE_KUPLOY_CLIENT_SECRET", "s" * 32)
        single = Mock()
        single.hosting_config.tenancy = "single"

        from src.db.organization_config import OrganizationConfig
        from src.services.auth.kuploy import join_open_org, resolve_signup_org_id

        # The `org` fixture creates no config row, and `join_open_org` returns
        # early without one -- which is how the first version of this test
        # passed its own resolution check while never reaching the join at all.
        # An empty config is open by default, which is the case being pinned.
        db.add(OrganizationConfig(org_id=org.id, config={}))
        await db.commit()

        with patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=single
        ):
            resolved = await resolve_signup_org_id(org.id + 4242, db)
            with patch(
                "src.services.auth.kuploy.check_limits_with_usage",
                new_callable=AsyncMock,
            ), patch(
                "src.services.auth.kuploy.increase_feature_usage",
                new_callable=AsyncMock,
            ):
                await join_open_org(99321, org.id + 4242, db)

        # The cap charges `resolved`; the join must land in the same place, not
        # in the organization the browser named.
        assert resolved == org.id
        landed = (
            await db.exec(
                select(UserOrganization).where(UserOrganization.user_id == 99321)
            )
        ).first()
        assert landed is not None, "the join did not happen at all"
        assert landed.org_id == resolved

    @pytest.mark.asyncio
    async def test_a_default_slug_wins_over_the_oldest_org(
        self, mock_request, db, org, monkeypatch
    ):
        """FORK (kuploy-cloud#1476): the helper's docstring, measured.

        `resolve_signup_org_id` says it picks the org with slug "default" and
        falls back to the oldest. A third surviving mutant showed the first
        half was never exercised: no fixture org carries that slug, so breaking
        the lookup changed nothing. The cap is charged against whatever this
        returns, so an unpinned branch here is an unpinned answer to "which
        organization is this sign-up counted against".

        The "default" org is deliberately the NEWER row, so the preference has
        to beat the fallback rather than agree with it by accident.
        """
        from src.db.organizations import Organization as _Organization
        from src.services.auth.kuploy import resolve_signup_org_id

        db.add(
            _Organization(
                id=org.id + 7,
                name="Default Org",
                slug="default",
                email="default@org.com",
                org_uuid="org_default",
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()

        single = Mock()
        single.hosting_config.tenancy = "single"
        with patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=single
        ):
            resolved = await resolve_signup_org_id(None, db)

        assert resolved == org.id + 7, "the 'default' slug must win"
        assert resolved != org.id, "the oldest org is the fallback, not the choice"


class TestGoogleSignupCap:
    """FORK (kuploy-cloud#1508): the Google way in is bounded too.

    #1476 capped the password route and the Kuploy instance sign-in and left
    Google alone, so an Academy that offers a Google button still had one
    intake a stranger could mint accounts through. Every test here drives
    `signWithGoogle`, because what is under test is whether the call is on
    THIS path: a cap that is absent cannot be mutated, only walked into.
    """

    @staticmethod
    def _google(email):
        """What Google's userinfo returns for a fresh, verified account."""
        return {
            "email": email,
            "email_verified": True,
            "given_name": "Awa",
            "family_name": "Diop",
            "picture": "",
        }

    @pytest.mark.asyncio
    async def test_an_uninvited_google_signup_is_capped_before_the_account_exists(
        self, mock_request, db, org
    ):
        """FORK (kuploy-cloud#1508): the charge, and WHEN it is charged.

        The order is asserted and not only the call. `create_user_without_org`
        sends the welcome email, so a cap charged after it has already let the
        thing it bounds happen -- which is the pain in #1476 and the reason
        this sits before line 193 rather than inside `create_user`.

        Single tenancy, so an org resolves and the per-org cap is the one that
        takes it. A second organization exists so that "oldest" is observable:
        with one row, reversing the resolver's ordering changes nothing.
        """
        db.add(
            Organization(
                id=org.id + 1,
                name="Later Org",
                slug="later-org",
                email="later@org.com",
                org_uuid="org_later_google",
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()

        single = Mock()
        single.hosting_config.tenancy = "single"
        order = Mock()
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("stranger@gmail.com"),
        ), patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=single
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=11, email="stranger@gmail.com"),
        ) as created:
            order.attach_mock(org_cap, "cap")
            order.attach_mock(created, "created")
            await signWithGoogle(
                mock_request, "tok", "stranger@gmail.com", None, AnonymousUser(), db
            )

        org_cap.assert_called_once_with(org.id)
        total.assert_not_called()
        assert [name for name, _, _ in order.mock_calls] == ["cap", "created"]

    @pytest.mark.asyncio
    async def test_an_uninvited_google_signup_with_no_org_takes_the_instance_total(
        self, mock_request, db
    ):
        """FORK (kuploy-cloud#1508): a bound, not a hole.

        Where no organization resolves there is no tenant to protect, only the
        mail, so the instance total stands in. That is the arrival with no org
        at all: no invite, and no organization asked for.
        """
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("noorg@gmail.com"),
        ), patch(
            "src.services.auth.utils.resolve_signup_org_id",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=12, email="noorg@gmail.com"),
        ):
            await signWithGoogle(
                mock_request, "tok", "noorg@gmail.com", None, AnonymousUser(), db
            )

        org_cap.assert_not_called()
        total.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_a_multi_tenant_google_stranger_is_charged_to_the_org_asked_for(
        self, mock_request, db, org
    ):
        """FORK (kuploy-cloud#1508): review of PR 80, finding 1.

        The first version passed a literal `None` to the resolver, and on
        multi tenancy the resolver hands back what it was given -- so no org
        resolved, the per-org cap was never called, and every Google stranger
        on every Academy spent the ONE instance total the whole machine shares.
        That is the cross-tenant allowance-spending the per-org cap exists to
        stop, and the docs row promised a per-organization ceiling an operator
        could not in fact raise or lower for Google.

        `org_id` cannot carry it: the invite gate clears it for exactly the
        arrivals this arm serves (`routers/auth.py:574`). `requested_org_id` is
        what the browser asked for, kept at `routers/auth.py:495` for this, and
        validated to be a real organization at `:502-511` before it is kept.

        A mutation could not have found this. Swapping the literal `None` for
        `org_id` is the same program in this arm, which is why 8 of 8 mutants
        died over a missing argument.
        """
        multi = Mock()
        multi.hosting_config.tenancy = "multi"
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("multi@gmail.com"),
        ), patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=multi
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=14, email="multi@gmail.com"),
        ):
            await signWithGoogle(
                mock_request,
                "tok",
                "multi@gmail.com",
                None,
                AnonymousUser(),
                db,
                requested_org_id=org.id,
            )

        org_cap.assert_called_once_with(org.id)
        total.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_single_tenant_google_stranger_ignores_the_org_asked_for(
        self, mock_request, db, org
    ):
        """FORK (kuploy-cloud#1508): the resolver decides, not the browser.

        On single tenancy the id riding on the cookie is not the answer: the
        instance has one intake and `join_open_org` takes the default org
        whatever arrived. So forwarding `requested_org_id` unresolved would
        charge an organization that is not the one the account lands in -- the
        drift the resolver was lifted out of `join_open_org` to prevent.

        The requested id here is deliberately an organization that does not
        exist, so passing it through cannot accidentally agree.
        """
        single = Mock()
        single.hosting_config.tenancy = "single"
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("cookie@gmail.com"),
        ), patch(
            "src.services.auth.kuploy.get_learnhouse_config", return_value=single
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=15, email="cookie@gmail.com"),
        ):
            await signWithGoogle(
                mock_request,
                "tok",
                "cookie@gmail.com",
                None,
                AnonymousUser(),
                db,
                requested_org_id=org.id + 4242,
            )

        org_cap.assert_called_once_with(org.id)

    @pytest.mark.asyncio
    async def test_an_invited_google_learner_is_counted_by_neither_cap(
        self, mock_request, db, org
    ):
        """FORK (kuploy-cloud#1508): the invited learner stays exempt.

        `org_id` arrives non-None only when the router found a pending invite
        for this address (`routers/auth.py:565-574`), so that arm is a school's
        own cohort and goes to `create_user(..., is_oauth=True)`, where the
        exemption lives. A cap added to the wrong arm would refuse an invited
        cohort at learner 31 in an hour -- the lockout #1476's exemption exists
        to avoid. This fails if the new block is ever lifted out of the `else`.
        """
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("invited@gmail.com"),
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.utils.create_user",
            new_callable=AsyncMock,
            return_value=SimpleNamespace(id=13, email="invited@gmail.com"),
        ) as created, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
        ) as created_without_org:
            await signWithGoogle(
                mock_request, "tok", "invited@gmail.com", org.id, AnonymousUser(), db
            )

        assert created.await_args.kwargs["is_oauth"] is True
        created_without_org.assert_not_called()
        org_cap.assert_not_called()
        total.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_returning_google_account_is_charged_nothing(
        self, mock_request, db, admin_user
    ):
        """FORK (kuploy-cloud#1508): review of PR 80, the core reviewer's MUT-B.

        This pins WHOM the cap must spare. Every other test here asks whether
        it fires, and that one-sidedness let a mutation live: the same four
        lines added above `# For existing users` charged the cap on the
        returning-user path, and 3533 tests stayed green.

        What that mutant does in production is worse than an uncapped intake.
        `enforce_signup_org_rate_limit` raises a 429, so on a single-tenancy
        Academy the 31st SIGN-IN of the hour is refused and everyone who
        already has an account is shut out until the window rolls. A sign-up
        cap would have become a sign-in cap.

        `admin_user` already holds a row for this address, so
        `signWithGoogle`'s `if not user:` is False and no account is created.
        """
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("admin@test.com"),
        ), patch(
            "src.services.auth.utils.enforce_signup_org_rate_limit"
        ) as org_cap, patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit"
        ) as total, patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
        ) as created, patch(
            "src.services.auth.utils.create_user", new_callable=AsyncMock
        ) as created_with_org:
            returning = await signWithGoogle(
                mock_request, "tok", "admin@test.com", None, AnonymousUser(), db
            )

        assert returning.id == admin_user.id, "the existing row, not a new one"
        created.assert_not_called()
        created_with_org.assert_not_called()
        org_cap.assert_not_called()
        total.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_redis_outage_fails_this_cap_the_way_it_fails_the_others(
        self, mock_request, db
    ):
        """FORK (kuploy-cloud#1509 asked of #1508): ONE shape, not two.

        #1509 is now fixed, and it was fixed in the one place: `check_rate_limit`
        catches `RedisError` and raises a 503 with `Retry-After`, so every call
        site inherits it. This row is why that was possible — the Google cap
        lets the error through untouched and creates no account, so there was a
        single shape to correct. Swallow or translate it here and #1509 would
        have had to be fixed twice, once for everyone else and once for this
        route, with this one the easy one to forget.

        The error raised below is a plain `ConnectionError` on a stub of the
        cap itself, not a Redis failure reaching the real limiter, so this row
        keeps pinning the pass-through and says nothing about the 503. That is
        pinned where it is produced, in
        `test_rate_limiting_service.py::TestALimiterOutageRefusesInAShapeTheCallerCanRead`.
        """
        with patch(
            "src.services.auth.utils.get_google_user_info",
            new_callable=AsyncMock,
            return_value=self._google("outage@gmail.com"),
        ), patch(
            "src.services.auth.utils.resolve_signup_org_id",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "src.services.auth.utils.enforce_signup_total_rate_limit",
            side_effect=ConnectionError("Error 61 connecting to redis:6379"),
        ), patch(
            "src.services.auth.utils.create_user_without_org",
            new_callable=AsyncMock,
        ) as created, pytest.raises(ConnectionError):
            await signWithGoogle(
                mock_request, "tok", "outage@gmail.com", None, AnonymousUser(), db
            )

        created.assert_not_called()
