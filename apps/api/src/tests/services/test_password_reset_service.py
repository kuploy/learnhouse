"""Tests for src/services/users/password_reset.py."""

import json
import string
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi import HTTPException
from sqlmodel import select

from src.db.users import AnonymousUser, User
from src.security.security import security_hash_password, security_verify_password
from src.services.users.password_reset import (
    SIGN_IN_RESET_ANSWER,
    _get_redis_connection,
    change_password_with_reset_code,
    change_password_with_reset_code_platform,
    generate_secure_reset_code,
    send_reset_password_code,
    send_reset_password_code_platform,
)


async def _make_user(db, **overrides):
    user = User(
        id=overrides.pop("id", None),
        username=overrides.pop("username", "user"),
        first_name=overrides.pop("first_name", "User"),
        last_name=overrides.pop("last_name", "Test"),
        email=overrides.pop("email", "user@test.com"),
        password=overrides.pop("password", security_hash_password("OldPass123!")),
        user_uuid=overrides.pop("user_uuid", "user_test"),
        email_verified=overrides.pop("email_verified", True),
        signup_method=overrides.pop("signup_method", "email"),
        creation_date=overrides.pop("creation_date", str(datetime.now())),
        update_date=overrides.pop("update_date", str(datetime.now())),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


class TestPasswordResetService:
    def test_generate_secure_reset_code(self):
        alphabet = string.ascii_letters + string.digits
        with patch(
            "src.services.users.password_reset.secrets.choice",
            side_effect=list("AbC123xy"),
        ) as mock_choice:
            code = generate_secure_reset_code()

        assert code == "AbC123xy"
        assert mock_choice.call_count == 8
        assert all(char in alphabet for char in code)

    def test_get_redis_connection_errors(self):
        with patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(redis_connection_string="")
            ),
        ):
            with pytest.raises(HTTPException) as exc_info:
                _get_redis_connection()
        assert exc_info.value.status_code == 500

        fake_redis = MagicMock()
        fake_redis.__bool__.return_value = False
        with patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as exc_info:
                _get_redis_connection()
        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    async def test_send_reset_password_code_org_and_platform_paths(
        self, mock_request, db, org, regular_user
    ):
        user = (await db.execute(
            select(User).where(User.email == regular_user.email)
        )).scalars().first()
        assert user is not None
        fake_redis = Mock()
        fake_redis.set = Mock()

        with patch(
            "src.services.users.password_reset.generate_secure_reset_code",
            return_value="RESET123",
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ), patch(
            "src.services.users.password_reset.get_base_url_from_request",
            return_value="https://learnhouse.test",
        ), patch(
            "src.services.users.password_reset.send_password_reset_email",
            return_value=True,
        ) as mock_send:
            result = await send_reset_password_code(
                mock_request,
                db,
                AnonymousUser(),
                org.id,
                user.email,
            )

        assert result.startswith("If an account")
        fake_redis.set.assert_called_once()
        key = fake_redis.set.call_args.args[0]
        assert key == f"pwd_reset:user:{user.user_uuid}:org:{org.org_uuid}:code:RESET123"
        payload = json.loads(fake_redis.set.call_args.args[1])
        assert payload["reset_code"] == "RESET123"
        assert payload["created_by"] == user.user_uuid
        assert payload["org_uuid"] == org.org_uuid
        assert payload["reset_code_type"] == "password_reset"
        assert mock_send.call_count == 1

        missing_platform = await send_reset_password_code_platform(
            mock_request,
            db,
            AnonymousUser(),
            "missing@test.com",
        )
        assert missing_platform.startswith("If an account")

        with patch(
            "src.services.users.password_reset.generate_secure_reset_code",
            return_value="RESET456",
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis,
        ), patch(
            "src.services.users.password_reset.get_base_url_from_request",
            return_value="https://learnhouse.test",
        ), patch(
            "src.services.users.password_reset.send_password_reset_email_platform",
            return_value=True,
        ) as mock_platform_send:
            platform_result = await send_reset_password_code_platform(
                mock_request,
                db,
                AnonymousUser(),
                user.email,
            )

        assert platform_result.startswith("If an account")
        mock_platform_send.assert_called_once()
        platform_key = fake_redis.set.call_args_list[-1].args[0]
        assert platform_key == f"pwd_reset:user:{user.user_uuid}:platform:code:RESET456"

    @pytest.mark.asyncio
    async def test_send_reset_password_code_error_paths(self, mock_request, db, org):
        user = await _make_user(
            db,
            id=30,
            username="resetuser",
            email="resetuser@test.com",
            user_uuid="user_reset",
        )

        fake_redis_ok = MagicMock()
        fake_redis_ok.incr.return_value = 1
        with patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis_ok,
        ):
            with pytest.raises(HTTPException) as missing_org_exc:
                await send_reset_password_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    org.id + 999,
                    user.email,
                )
        assert missing_org_exc.value.status_code == 400

        with patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis_ok,
        ):
            missing = await send_reset_password_code(
                mock_request,
                db,
                AnonymousUser(),
                org.id,
                "missing@test.com",
            )
        assert missing.startswith("If an account")

        with patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(redis_connection_string="")
            ),
        ):
            with pytest.raises(HTTPException) as redis_missing_exc:
                await send_reset_password_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    org.id,
                    user.email,
                )
        assert redis_missing_exc.value.status_code == 500

        fake_redis = MagicMock()
        fake_redis.__bool__.return_value = False
        with patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as conn_exc:
                await send_reset_password_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    org.id,
                    user.email,
                )
        assert conn_exc.value.status_code == 500

        with patch(
            "src.services.users.password_reset.generate_secure_reset_code",
            return_value="RESET999",
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=Mock(set=Mock()),
        ), patch(
            "src.services.users.password_reset.get_base_url_from_request",
            return_value="https://learnhouse.test",
        ), patch(
            "src.services.users.password_reset.send_password_reset_email",
            return_value=False,
        ):
            with pytest.raises(HTTPException) as send_exc:
                await send_reset_password_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    org.id,
                    user.email,
                )
        assert send_exc.value.status_code == 500

    @pytest.mark.asyncio
    async def test_change_password_with_reset_code_org_paths(
        self, mock_request, db, org, regular_user
    ):
        user = (await db.execute(
            select(User).where(User.email == regular_user.email)
        )).scalars().first()
        assert user is not None
        old_password = user.password
        reset_code = "RESET123"
        redis_key = f"pwd_reset:user:{user.user_uuid}:org:{org.org_uuid}:code:{reset_code}"
        fake_redis = Mock()
        fake_redis.get.return_value = json.dumps(
            {
                "reset_code": reset_code,
                "reset_code_expires": int(datetime.now().timestamp()) + 3600,
                "reset_code_type": "password_reset",
                "created_at": datetime.now().isoformat(),
                "created_by": user.user_uuid,
                "org_uuid": org.org_uuid,
            }
        )

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            result = await change_password_with_reset_code(
                mock_request,
                db,
                AnonymousUser(),
                "NewPassword123!",
                org.id,
                user.email,
                reset_code,
            )

        assert result == "Password changed"
        refreshed = (await db.execute(select(User).where(User.email == user.email))).scalars().first()
        assert refreshed is not None
        assert refreshed.password != old_password
        assert security_verify_password("NewPassword123!", refreshed.password)
        fake_redis.delete.assert_called_once_with(redis_key)

    @pytest.mark.asyncio
    async def test_change_password_with_reset_code_error_paths(
        self, mock_request, db, org, regular_user
    ):
        user = (await db.execute(
            select(User).where(User.email == regular_user.email)
        )).scalars().first()
        assert user is not None

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(
                is_valid=False,
                errors=["too short"],
                requirements={"min_length": False},
            ),
        ):
            with pytest.raises(HTTPException) as weak_exc:
                await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "short",
                    org.id,
                    user.email,
                    "RESET123",
                )
        assert weak_exc.value.status_code == 400

        with pytest.raises(HTTPException) as missing_org_exc:
            await change_password_with_reset_code(
                mock_request,
                db,
                AnonymousUser(),
                "NewPassword123!",
                org.id + 999,
                user.email,
                "RESET123",
            )
        assert missing_org_exc.value.status_code == 400

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=Mock(get=Mock(return_value=None)),
        ):
            with pytest.raises(HTTPException) as invalid_format_exc:
                await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    org.id,
                    user.email,
                    "RESET-123",
                )
        assert invalid_format_exc.value.status_code == 400

        with pytest.raises(HTTPException) as invalid_code_exc:
            await change_password_with_reset_code(
                mock_request,
                db,
                AnonymousUser(),
                "NewPassword123!",
                org.id,
                "missing@test.com",
                "RESET123",
            )
        assert invalid_code_exc.value.status_code == 400

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=Mock(get=Mock(return_value=None)),
        ):
            with pytest.raises(HTTPException) as no_match_exc:
                await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    org.id,
                    user.email,
                    "RESET123",
                )
        assert no_match_exc.value.status_code == 400

        fake_redis = Mock()
        fake_redis.get.return_value = None
        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as missing_value_exc:
                await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    org.id,
                    user.email,
                    "RESET123",
                )
        assert missing_value_exc.value.status_code == 400

        fake_redis = Mock()
        fake_redis.scan_iter.return_value = [b"reset-key"]
        fake_redis.get.return_value = json.dumps(
            {
                "reset_code_expires": 0,
                "created_by": user.user_uuid,
                "org_uuid": org.org_uuid,
            }
        )
        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset.get_learnhouse_config",
            return_value=SimpleNamespace(
                redis_config=SimpleNamespace(
                    redis_connection_string="redis://test"
                )
            ),
        ), patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as expired_exc:
                await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    org.id,
                    user.email,
                    "RESET123",
                )
        assert expired_exc.value.status_code == 400
        fake_redis.delete.assert_called_once()

    @pytest.mark.asyncio
    async def test_platform_reset_code_paths(self, mock_request, db, regular_user):
        user = (await db.execute(
            select(User).where(User.email == regular_user.email)
        )).scalars().first()
        assert user is not None
        fake_redis = Mock()
        fake_redis.set = Mock()

        with patch(
            "src.services.users.password_reset.generate_secure_reset_code",
            return_value="PLAT1234",
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis,
        ), patch(
            "src.services.users.password_reset.get_base_url_from_request",
            return_value="https://learnhouse.test",
        ), patch(
            "src.services.users.password_reset.send_password_reset_email_platform",
            return_value=True,
        ):
            result = await send_reset_password_code_platform(
                mock_request,
                db,
                AnonymousUser(),
                user.email,
            )
        assert result.startswith("If an account")
        fake_redis.set.assert_called_once()

        missing_platform = await send_reset_password_code_platform(
            mock_request,
            db,
            AnonymousUser(),
            "missing@test.com",
        )
        assert missing_platform.startswith("If an account")

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=Mock(get=Mock(return_value=None)),
        ):
            with pytest.raises(HTTPException) as invalid_format_exc:
                await change_password_with_reset_code_platform(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    user.email,
                    "PLAT-1234",
                )
        assert invalid_format_exc.value.status_code == 400

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=False, errors=["weak"], requirements={}),
        ):
            with pytest.raises(HTTPException) as weak_exc:
                await change_password_with_reset_code_platform(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "short",
                    user.email,
                    "PLAT1234",
                )
        assert weak_exc.value.status_code == 400

        with pytest.raises(HTTPException) as missing_email_exc:
            await change_password_with_reset_code_platform(
                mock_request,
                db,
                AnonymousUser(),
                "NewPassword123!",
                "missing@test.com",
                "PLAT1234",
            )
        assert missing_email_exc.value.status_code == 400

        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=Mock(get=Mock(return_value=None)),
        ):
            with pytest.raises(HTTPException) as no_match_exc:
                await change_password_with_reset_code_platform(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    user.email,
                    "PLAT1234",
                )
        assert no_match_exc.value.status_code == 400

        fake_redis = Mock()
        fake_redis.scan_iter.return_value = [b"reset-key"]
        fake_redis.get.return_value = None
        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as missing_value_exc:
                await change_password_with_reset_code_platform(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    user.email,
                    "PLAT1234",
                )
        assert missing_value_exc.value.status_code == 400

        fake_redis = Mock()
        fake_redis.scan_iter.return_value = [b"reset-key"]
        fake_redis.get.return_value = json.dumps(
            {
                "reset_code_expires": 0,
                "created_by": user.user_uuid,
            }
        )
        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis,
        ):
            with pytest.raises(HTTPException) as expired_exc:
                await change_password_with_reset_code_platform(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPassword123!",
                    user.email,
                    "PLAT1234",
                )
        assert expired_exc.value.status_code == 400

        fake_redis = Mock()
        fake_redis.scan_iter.return_value = [b"reset-key"]
        fake_redis.get.return_value = json.dumps(
            {
                "reset_code_expires": int(datetime.now().timestamp()) + 3600,
                "created_by": user.user_uuid,
            }
        )
        with patch(
            "src.services.users.password_reset.validate_password_complexity",
            return_value=SimpleNamespace(is_valid=True, errors=[], requirements={}),
        ), patch(
            "src.services.users.password_reset._get_redis_connection",
            return_value=fake_redis,
        ):
            result = await change_password_with_reset_code_platform(
                mock_request,
                db,
                AnonymousUser(),
                "NewPassword123!",
                user.email,
                "PLAT1234",
            )
        assert result == "Password changed"
        refreshed = (await db.execute(select(User).where(User.email == user.email))).scalars().first()
        assert refreshed is not None
        assert security_verify_password("NewPassword123!", refreshed.password)

    @pytest.mark.asyncio
    async def test_missing_coverage_lines(self, mock_request, db, org, regular_user):
        # Line 88: IP rate limit exceeded
        fast_redis = Mock()
        fast_redis.incr.return_value = 11
        with patch("src.services.users.password_reset._get_redis_connection", return_value=fast_redis):
            with pytest.raises(HTTPException) as exc429:
                await send_reset_password_code(mock_request, db, AnonymousUser(), org.id, regular_user.email)
        assert exc429.value.status_code == 429

        # Lines 120: send_reset_password_code - no redis_conn_string after rate-limit passes
        ok_rate_redis = Mock()
        ok_rate_redis.incr.return_value = 1
        with patch("src.services.users.password_reset._get_redis_connection", return_value=ok_rate_redis), \
             patch("src.services.users.password_reset.get_learnhouse_config",
                   return_value=SimpleNamespace(redis_config=SimpleNamespace(redis_connection_string=""))):
            with pytest.raises(HTTPException) as exc120:
                await send_reset_password_code(mock_request, db, AnonymousUser(), org.id, regular_user.email)
        assert exc120.value.status_code == 500

        # Line 129: send_reset_password_code - falsy Redis connection
        falsy = Mock()
        falsy.__bool__ = Mock(return_value=False)
        with patch("src.services.users.password_reset._get_redis_connection", return_value=ok_rate_redis), \
             patch("src.services.users.password_reset.get_learnhouse_config",
                   return_value=SimpleNamespace(redis_config=SimpleNamespace(redis_connection_string="redis://test"))), \
             patch("src.services.users.password_reset.redis.Redis.from_url", return_value=falsy):
            with pytest.raises(HTTPException) as exc129:
                await send_reset_password_code(mock_request, db, AnonymousUser(), org.id, regular_user.email)
        assert exc129.value.status_code == 500

        # Line 237: change_password_with_reset_code - no redis_conn_string
        with patch("src.services.users.password_reset.validate_password_complexity",
                   return_value=SimpleNamespace(is_valid=True, errors=[], requirements={})), \
             patch("src.services.users.password_reset.get_learnhouse_config",
                   return_value=SimpleNamespace(redis_config=SimpleNamespace(redis_connection_string=""))):
            with pytest.raises(HTTPException) as exc237:
                await change_password_with_reset_code(mock_request, db, AnonymousUser(), "NewPass123!", org.id, regular_user.email, "RESET123")
        assert exc237.value.status_code == 500

        # Line 246: change_password_with_reset_code - falsy Redis connection
        with patch("src.services.users.password_reset.validate_password_complexity",
                   return_value=SimpleNamespace(is_valid=True, errors=[], requirements={})), \
             patch("src.services.users.password_reset.get_learnhouse_config",
                   return_value=SimpleNamespace(redis_config=SimpleNamespace(redis_connection_string="redis://test"))), \
             patch("src.services.users.password_reset.redis.Redis.from_url", return_value=falsy):
            with pytest.raises(HTTPException) as exc246:
                await change_password_with_reset_code(mock_request, db, AnonymousUser(), "NewPass123!", org.id, regular_user.email, "RESET123")
        assert exc246.value.status_code == 500

        # Lines 351-352: send_reset_password_code_platform - email send fails
        set_redis = Mock()
        set_redis.set = Mock()
        with patch("src.services.users.password_reset.generate_secure_reset_code", return_value="FAIL1234"), \
             patch("src.services.users.password_reset._get_redis_connection", return_value=set_redis), \
             patch("src.services.users.password_reset.get_base_url_from_request", return_value="https://test"), \
             patch("src.services.users.password_reset.send_password_reset_email_platform", return_value=False):
            with pytest.raises(HTTPException) as exc351:
                await send_reset_password_code_platform(mock_request, db, AnonymousUser(), regular_user.email)
        assert exc351.value.status_code == 500


class TestResetWhenInstanceIsTheSignIn:
    """FORK (kuploy-learnhouse#58)."""

    @pytest.fixture(autouse=True)
    def instance_sign_in(self):
        # BOTH names, and they are not the same call. This module still asks
        # directly for the answer's wording; the rule itself now lives in
        # `services/auth/kuploy.py` and asks from there (#58). Patching only
        # the local one leaves the rule reading the real environment, where
        # the instance is not the sign-in and nothing is refused.
        with patch(
            "src.services.users.password_reset.instance_is_the_sign_in",
            return_value=True,
        ), patch(
            "src.services.auth.kuploy.instance_is_the_sign_in",
            return_value=True,
        ):
            yield

    async def _send(self, kind, mock_request, db, org, email):
        if kind == "org":
            return await send_reset_password_code(
                mock_request, db, AnonymousUser(), org.id, email
            )
        return await send_reset_password_code_platform(
            mock_request, db, AnonymousUser(), email
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["org", "platform"])
    @pytest.mark.parametrize(
        "email", ["trainee@test.com", "other@test.com", "nobody@test.com"]
    )
    async def test_no_code_and_no_email(self, mock_request, db, org, kind, email):
        # As the instance sign-in creates it: no password.
        await _make_user(
            db,
            id=701,
            username="Trainee123456",
            email="trainee@test.com",
            user_uuid="user_trainee",
            password="",
        )
        # A superadmin who is not `admin` is refused too.
        other = await _make_user(
            db,
            id=702,
            username="Other123456",
            email="other@test.com",
            user_uuid="user_other",
        )
        other.is_superadmin = True
        db.add(other)
        await db.commit()

        redis_client = MagicMock()
        with patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=redis_client,
        ), patch(
            "src.services.users.password_reset.send_password_reset_email"
        ) as send, patch(
            "src.services.users.password_reset.send_password_reset_email_platform"
        ) as send_platform:
            answer = await self._send(kind, mock_request, db, org, email)

        assert answer == SIGN_IN_RESET_ANSWER
        redis_client.set.assert_not_called()
        send.assert_not_called()
        send_platform.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["org", "platform"])
    async def test_admin_still_gets_a_code(self, mock_request, db, org, kind):
        admin = await _make_user(
            db,
            id=703,
            username="admin",
            email="owner@test.com",
            user_uuid="user_owner",
        )
        admin.is_superadmin = True
        db.add(admin)
        await db.commit()

        redis_client = MagicMock()
        with patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=redis_client,
        ), patch(
            "src.services.users.password_reset.send_password_reset_email",
            return_value=True,
        ) as send, patch(
            "src.services.users.password_reset.send_password_reset_email_platform",
            return_value=True,
        ) as send_platform, patch(
            "src.services.users.password_reset.get_email_brand",
            return_value=None,
        ):
            answer = await self._send(kind, mock_request, db, org, "owner@test.com")

        # The same words as everybody else.
        assert answer == SIGN_IN_RESET_ANSWER
        redis_client.set.assert_called_once()
        assert send.call_count + send_platform.call_count == 1

    async def _change(self, kind, mock_request, db, org, email):
        # A code that is already in Redis, as one issued before this rule is.
        redis_client = MagicMock()
        redis_client.get.return_value = json.dumps(
            {"reset_code_expires": int(datetime.now().timestamp()) + 600}
        )
        with patch(
            "src.services.users.password_reset.redis.Redis.from_url",
            return_value=redis_client,
        ):
            if kind == "org":
                return await change_password_with_reset_code(
                    mock_request,
                    db,
                    AnonymousUser(),
                    "NewPass123!",
                    org.id,
                    email,
                    "abc12345",
                )
            return await change_password_with_reset_code_platform(
                mock_request, db, AnonymousUser(), "NewPass123!", email, "abc12345"
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["org", "platform"])
    @pytest.mark.parametrize("email", ["trainee@test.com", "nobody@test.com"])
    async def test_earlier_code_sets_no_password(
        self, mock_request, db, org, kind, email
    ):
        trainee = await _make_user(
            db,
            id=704,
            username="Trainee123456",
            email="trainee@test.com",
            user_uuid="user_trainee",
            password="",
        )

        with pytest.raises(HTTPException) as exc_info:
            await self._change(kind, mock_request, db, org, email)

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Invalid or expired reset code"
        await db.refresh(trainee)
        assert trainee.password == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["org", "platform"])
    async def test_admin_code_still_changes_the_password(
        self, mock_request, db, org, kind
    ):
        admin = await _make_user(
            db,
            id=705,
            username="admin",
            email="owner@test.com",
            user_uuid="user_owner",
        )
        admin.is_superadmin = True
        db.add(admin)
        await db.commit()

        await self._change(kind, mock_request, db, org, "owner@test.com")

        await db.refresh(admin)
        assert security_verify_password("NewPass123!", admin.password)
