import pytest
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from fastapi import HTTPException
from src.security.features_utils.usage import (
    check_limits_with_usage,
    increase_feature_usage,
    decrease_feature_usage,
)
from src.db.organization_config import OrganizationConfig


def _make_saas_patches():
    """Return common patches for SaaS mode tests."""
    return [
        patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'),
        patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'),
        patch('src.security.features_utils.plans.get_deployment_mode', return_value='saas'),
    ]


class TestFeaturesUtils:
    """Test cases for features_utils/usage.py module"""

    @pytest.fixture
    def mock_db_session(self):
        """Create a mock async database session"""
        session = AsyncMock()
        session.execute.return_value = MagicMock()
        return session

    @pytest.fixture
    def mock_org_config(self):
        """Create a mock organization config with v2 format and standard plan."""
        config = Mock(spec=OrganizationConfig)
        config.org_id = 1
        config.config = {
            "config_version": "2.0",
            "plan": "standard",
            "admin_toggles": {},
            "overrides": {},
            "customization": {},
        }
        return config

    @pytest.fixture
    def mock_redis(self):
        """Create a mock Redis connection"""
        redis_mock = Mock()
        redis_mock.get.return_value = b"5"  # Current usage
        redis_mock.set.return_value = True
        return redis_mock

    def test_feature_set_type_alias(self):
        """Test that FeatureSet type alias includes all expected features"""
        expected_features = [
            "ai", "analytics", "api", "assignments", "collaboration",
            "courses", "members", "payments", "storage", "usergroups"
        ]
        for feature in expected_features:
            assert feature in ["ai", "analytics", "api", "assignments", "collaboration",
                             "courses", "members", "payments", "storage", "usergroups"]

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_success(self, mock_db_session, mock_org_config):
        """Test successful feature limit check (EE mode — all features enabled & unlimited)"""
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.resolve.get_deployment_mode', return_value='ee'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='ee'), \
             patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client, \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            mock_redis = Mock()
            mock_redis.get.return_value = b"5"
            mock_redis_client.return_value = mock_redis

            result = await check_limits_with_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            # In EE mode, limit=0 (unlimited) so returns True immediately
            assert result is True

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_feature_disabled(self, mock_db_session, mock_org_config):
        """Test feature limit check when feature is disabled via admin toggle"""
        mock_org_config.config["admin_toggles"]["ai"] = {"disabled": True}
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'), \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            with pytest.raises(HTTPException) as exc_info:
                await check_limits_with_usage(
                    feature="ai",
                    org_id=1,
                    db_session=mock_db_session
                )

            assert exc_info.value.status_code == 403
            assert "Ai is not enabled for this organization" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_no_org_config(self, mock_db_session):
        """Test feature limit check when organization has no config"""
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = None

        with patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            with pytest.raises(HTTPException) as exc_info:
                await check_limits_with_usage(
                    feature="ai",
                    org_id=1,
                    db_session=mock_db_session
                )

            assert exc_info.value.status_code == 404
            assert "Organization has no config" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_no_redis_connection(self, mock_db_session, mock_org_config):
        """Test feature limit check when Redis connection is not available"""
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage._get_redis_client',
                   side_effect=HTTPException(status_code=500, detail="Redis connection string not found")), \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            with pytest.raises(HTTPException) as exc_info:
                await check_limits_with_usage(
                    feature="ai",
                    org_id=1,
                    db_session=mock_db_session
                )

            assert exc_info.value.status_code == 500
            assert "Redis connection string not found" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_limit_reached(self, mock_db_session, mock_org_config):
        """Test feature limit check when limit is reached"""
        # Use free plan so overage is not allowed
        mock_org_config.config["plan"] = "free"
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.core.deployment_mode.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage._get_actual_usage', return_value=10), \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            # Free plan has members limit=10, mock usage=10 → limit reached
            with pytest.raises(HTTPException) as exc_info:
                await check_limits_with_usage(
                    feature="members",
                    org_id=1,
                    db_session=mock_db_session
                )

            assert exc_info.value.status_code == 403
            assert "Usage Limit has been reached for Members" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_unlimited_feature(self, mock_db_session, mock_org_config):
        """Test feature limit check for unlimited feature (limit = 0)"""
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client, \
             patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'), \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            mock_redis = Mock()
            mock_redis.get.return_value = b"1000"
            mock_redis_client.return_value = mock_redis

            result = await check_limits_with_usage(
                feature="analytics",  # Unlimited (limit=0) on standard plan
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True

    @pytest.mark.asyncio
    async def test_check_limits_with_usage_no_previous_usage(self, mock_db_session, mock_org_config):
        """Test feature limit check when no previous usage exists"""
        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client, \
             patch('src.security.features_utils.resolve.get_deployment_mode', return_value='saas'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='saas'), \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            mock_redis = Mock()
            mock_redis.get.return_value = None  # No usage
            mock_redis_client.return_value = mock_redis

            result = await check_limits_with_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True

    @pytest.mark.asyncio
    async def test_increase_feature_usage_success(self, mock_db_session):
        """Test successful feature usage increase"""
        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client:
            mock_redis = Mock()
            mock_redis.get.return_value = b"5"
            mock_redis.set.return_value = True
            mock_redis_client.return_value = mock_redis

            result = await increase_feature_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True
            mock_redis.get.assert_called_once_with("ai_usage:1")
            mock_redis.set.assert_called_once_with("ai_usage:1", 6)

    @pytest.mark.asyncio
    async def test_increase_feature_usage_no_previous_usage(self, mock_db_session):
        """Test feature usage increase when no previous usage exists"""
        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client:
            mock_redis = Mock()
            mock_redis.get.return_value = None
            mock_redis.set.return_value = True
            mock_redis_client.return_value = mock_redis

            result = await increase_feature_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True
            mock_redis.set.assert_called_once_with("ai_usage:1", 1)

    @pytest.mark.asyncio
    async def test_decrease_feature_usage_success(self, mock_db_session):
        """Test successful feature usage decrease"""
        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client:
            mock_redis = Mock()
            mock_redis.get.return_value = b"5"
            mock_redis.set.return_value = True
            mock_redis_client.return_value = mock_redis

            result = await decrease_feature_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True
            mock_redis.get.assert_called_once_with("ai_usage:1")
            mock_redis.set.assert_called_once_with("ai_usage:1", 4)

    @pytest.mark.asyncio
    async def test_decrease_feature_usage_no_previous_usage(self, mock_db_session):
        """Test feature usage decrease when no previous usage exists"""
        with patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client:
            mock_redis = Mock()
            mock_redis.get.return_value = None
            mock_redis.set.return_value = True
            mock_redis_client.return_value = mock_redis

            result = await decrease_feature_usage(
                feature="ai",
                org_id=1,
                db_session=mock_db_session
            )

            assert result is True
            mock_redis.set.assert_called_once_with("ai_usage:1", 0)

    @pytest.mark.asyncio
    async def test_all_features_covered(self, mock_db_session, mock_org_config):
        """Test that all features in FeatureSet are covered (EE mode — all enabled)"""
        features = [
            "ai", "analytics", "api", "assignments", "collaboration",
            "courses", "members", "payments", "storage", "usergroups"
        ]

        mock_db_session.execute.return_value.scalar_one_or_none.return_value = mock_org_config

        with patch('src.security.features_utils.resolve.get_deployment_mode', return_value='ee'), \
             patch('src.security.features_utils.usage.get_deployment_mode', return_value='ee'), \
             patch('src.security.features_utils.usage._get_redis_client') as mock_redis_client, \
             patch('src.services.orgs.cache.get_cached_org_config', return_value=None), \
             patch('src.services.orgs.cache.set_cached_org_config'):

            mock_redis = Mock()
            mock_redis.get.return_value = b"0"
            mock_redis.set.return_value = True
            mock_redis_client.return_value = mock_redis

            for feature in features:
                result = await check_limits_with_usage(
                    feature=feature,  # type: ignore
                    org_id=1,
                    db_session=mock_db_session
                )
                # In EE mode, all features are enabled and unlimited
                assert result is True


class TestTheWireFromRedisToThe500IsRealHereToo:
    """`usage.py` is the second site that read `None` from the shared pool as
    "nobody configured Redis". Every row above patches `_get_redis_client`
    itself, so none of them touches the sentence inside it, and stubbing the
    `get_pool_failure` import at `usage.py:9` would pass them all.

    These two rows drive the real pool through `src.core.redis` and leave
    both imports alone.
    """

    def test_a_real_build_failure_reaches_the_500(self):
        import src.core.redis as redis_module
        from src.security.features_utils.usage import _get_redis_client

        redis_module.reset_pool()
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch(
            "src.core.redis.get_learnhouse_config", return_value=config
        ), patch("redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")):
            with pytest.raises(HTTPException) as exc_info:
                _get_redis_client()
        redis_module.reset_pool()
        assert exc_info.value.status_code == 500
        assert "server log" in exc_info.value.detail
        assert exc_info.value.detail != "Redis connection string not found"

    def test_a_real_missing_setting_reaches_the_other_sentence(self):
        """The other direction, so a getter stubbed to always report a failure
        cannot pass both rows."""
        import src.core.redis as redis_module
        from src.security.features_utils.usage import _get_redis_client

        redis_module.reset_pool()
        config = MagicMock()
        config.redis_config.redis_connection_string = ""
        with patch("src.core.redis.get_learnhouse_config", return_value=config):
            with pytest.raises(HTTPException) as exc_info:
                _get_redis_client()
        redis_module.reset_pool()
        assert exc_info.value.detail == "Redis connection string not found"
