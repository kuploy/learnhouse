"""
Unit tests for src/core/redis.py — the singleton Redis pool factory.

All tests manipulate the module-level _pool via reset_pool() so they are
fully independent and leave no global state behind.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

import src.core.redis as redis_module
from src.core.redis import get_pool_failure, get_redis_client, reset_pool


@pytest.fixture(autouse=True)
def _clean_pool():
    """Reset the global pool before and after every test."""
    reset_pool()
    yield
    reset_pool()


class TestBuildPool:
    def test_returns_none_when_conn_string_empty(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = ""
        with patch("src.core.redis.get_learnhouse_config", return_value=config):
            pool = redis_module._build_pool()
        assert pool is None

    def test_returns_none_when_conn_string_is_none(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = None
        with patch("src.core.redis.get_learnhouse_config", return_value=config):
            pool = redis_module._build_pool()
        assert pool is None

    def test_returns_pool_on_success(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        fake_pool = MagicMock()
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", return_value=fake_pool
        ) as mock_from_url:
            pool = redis_module._build_pool()
        assert pool is fake_pool
        mock_from_url.assert_called_once_with(
            "redis://localhost:6379/0",
            max_connections=20,
            socket_connect_timeout=2,
            socket_timeout=5,
        )

    def test_returns_none_on_config_exception(self):
        with patch("src.core.redis.get_learnhouse_config", side_effect=RuntimeError("no config")):
            pool = redis_module._build_pool()
        assert pool is None

    def test_returns_none_on_from_url_exception(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost"
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", side_effect=Exception("connection refused")
        ):
            pool = redis_module._build_pool()
        assert pool is None


class TestGetRedisClient:
    def test_returns_none_when_pool_cannot_be_built(self):
        with patch.object(redis_module, "_build_pool", return_value=None):
            client = get_redis_client()
        assert client is None

    def test_builds_pool_lazily_on_first_call(self):
        fake_pool = MagicMock()
        fake_client = MagicMock()
        with patch.object(redis_module, "_build_pool", return_value=fake_pool) as mock_build, patch(
            "redis.Redis", return_value=fake_client
        ):
            client = get_redis_client()
        mock_build.assert_called_once()
        assert client is fake_client

    def test_reuses_existing_pool_without_rebuilding(self):
        fake_pool = MagicMock()
        redis_module._pool = fake_pool  # pre-seed the pool
        fake_client = MagicMock()
        with patch.object(redis_module, "_build_pool") as mock_build, patch(
            "redis.Redis", return_value=fake_client
        ):
            client = get_redis_client()
        mock_build.assert_not_called()
        assert client is fake_client

    def test_returns_none_when_redis_constructor_raises(self):
        fake_pool = MagicMock()
        redis_module._pool = fake_pool
        with patch("redis.Redis", side_effect=Exception("pool exhausted")):
            client = get_redis_client()
        assert client is None


class TestResetPool:
    def test_clears_existing_pool(self):
        redis_module._pool = MagicMock()
        reset_pool()
        assert redis_module._pool is None

    def test_is_idempotent_when_already_none(self):
        redis_module._pool = None
        reset_pool()
        assert redis_module._pool is None


class TestPoolFailureIsDistinguishable:
    """#88: both Nones used to look the same from outside.

    `_build_pool` returns None when nobody configured Redis AND when a
    connection string is set and cannot be used. An operator with a typo in
    the URL was told the setting was missing. These rows pin the one thing
    that tells the two apart, and they pin it in both directions, because a
    reason that is always set is as useless as one that never is.
    """

    def test_not_configured_records_no_reason(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = ""
        with patch("src.core.redis.get_learnhouse_config", return_value=config):
            assert redis_module._build_pool() is None
        assert get_pool_failure() is None

    def test_build_failure_records_the_exception_class(self):
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")
        ):
            assert redis_module._build_pool() is None
        reason = get_pool_failure()
        assert reason is not None
        assert "ValueError" in reason
        assert "bad db index" in reason

    def test_a_later_success_clears_an_earlier_reason(self):
        """Without the assignment at the end of `_build_pool`, a Redis that
        comes back up keeps answering with the failure that is over, and every
        caller goes on reporting a connection that works as broken."""
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")
        ):
            redis_module._build_pool()
        assert get_pool_failure() is not None
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", return_value=MagicMock()
        ):
            assert redis_module._build_pool() is not None
        assert get_pool_failure() is None

    def test_client_construction_failure_records_a_reason_too(self):
        """The pool built and the client did not. That is still "configured
        and not working", so it has to read as the second None and not the
        first -- otherwise this one path still answers "setting missing"."""
        redis_module._pool = MagicMock()
        with patch("redis.Redis", side_effect=Exception("pool exhausted")):
            assert get_redis_client() is None
        reason = get_pool_failure()
        assert reason is not None
        assert "pool exhausted" in reason

    def test_reset_pool_clears_the_reason(self):
        redis_module._pool_error = "ValueError: stale"
        reset_pool()
        assert get_pool_failure() is None


class TestTheReasonCarriesNoPassword:
    """The connection string carries the Redis password, and a connection
    error routinely quotes the URL it was given. The reason is logged at
    WARNING now, so a password in it would be written to a log the operator
    actually keeps. Two passes, pinned separately, because either fires alone.
    """

    def test_the_password_from_our_own_connection_string_goes(self):
        conn = "redis://default:s3cr3t@redis:6379/0"
        config = MagicMock()
        config.redis_config.redis_connection_string = conn
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url",
            side_effect=Exception(f"Error 61 connecting to {conn}"),
        ):
            redis_module._build_pool()
        reason = get_pool_failure()
        assert "s3cr3t" not in reason
        assert "***" in reason

    def test_a_password_the_url_shape_cannot_match_goes_too(self):
        """The axis here is the password\'s characters, not where the URL came
        from. `pa/ss` holds a slash, so the url-shape regex matches nothing at
        all and the whole password survives it. Only the pass that reads our
        own connection string can take this one out -- with a password of
        ordinary characters, the regex covers for it and the row is vacuous.
        """
        conn = "redis://default:pa/ss@redis:6379/0"
        config = MagicMock()
        config.redis_config.redis_connection_string = conn
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url",
            side_effect=Exception(f"Error 61 connecting to {conn}"),
        ):
            redis_module._build_pool()
        reason = get_pool_failure()
        assert "pa/ss" not in reason
        assert "***" in reason

    def test_a_password_in_a_url_we_never_held_goes_as_well(self):
        """The config raises before the connection string is read, so there
        is no string to take the password out of -- only the shape of the URL
        in the message. Drop the regex and this one leaks."""
        with patch(
            "src.core.redis.get_learnhouse_config",
            side_effect=RuntimeError("cannot parse redis://default:s3cr3t@redis:6379/0"),
        ):
            redis_module._build_pool()
        reason = get_pool_failure()
        assert "s3cr3t" not in reason
        assert "***" in reason


class TestTheReasonReachesADefaultLogLevel:
    def test_a_build_failure_logs_at_warning(self, caplog):
        """#88 is that the cause was logged at debug, which no instance runs
        at. The row reads the level, not just the text, so moving the line
        back to `logger.debug` fails it."""
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with caplog.at_level(logging.WARNING, logger="src.core.redis"):
            with patch(
                "src.core.redis.get_learnhouse_config", return_value=config
            ), patch(
                "redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")
            ):
                redis_module._build_pool()
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "the cause has to reach a level the operator runs at"
        assert any("ValueError" in r.getMessage() for r in warnings)


class TestAConfigFailureIsNotAConnectionFailure:
    """A review of this branch measured the mislabel one layer up: with
    `get_learnhouse_config()` inside the same try, a configuration that would
    not load was reported as "Redis is configured but its connection could not
    be established" -- which is exactly the wrong-cause story #88 is about.
    """

    def test_the_reason_says_it_was_the_configuration(self):
        with patch(
            "src.core.redis.get_learnhouse_config",
            side_effect=RuntimeError("yaml is not valid"),
        ):
            assert redis_module._build_pool() is None
        reason = get_pool_failure()
        assert reason is not None
        assert "configuration" in reason
        assert "yaml is not valid" in reason

    def test_a_connection_failure_does_not_blame_the_configuration(self):
        """The other direction, or the row above passes on a reason that says
        "configuration" whatever went wrong."""
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")
        ):
            redis_module._build_pool()
        reason = get_pool_failure()
        assert "configuration" not in reason


class TestRedactionLeavesTheDiagnosticReadable:
    """The traceback stays at debug on purpose, so the WARNING line is all the
    operator gets. Taking the password out wherever it appeared destroyed it:
    with a password of `e`, "Error 61 connecting to redis:6379" came back as
    "Error 61 conn***cting to r***dis:6379".
    """

    def test_a_one_character_password_does_not_eat_the_message(self):
        conn = "redis://default:e@redis:6379/0"
        config = MagicMock()
        config.redis_config.redis_connection_string = conn
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url",
            side_effect=Exception("Error 61 connecting to redis:6379"),
        ):
            redis_module._build_pool()
        reason = get_pool_failure()
        assert "Error 61 connecting to redis:6379" in reason

    def test_a_password_that_looks_like_the_port_leaves_the_port_alone(self):
        conn = "redis://default:6379@redis:6379/0"
        config = MagicMock()
        config.redis_config.redis_connection_string = conn
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url",
            side_effect=Exception("Error 61 connecting to redis:6379"),
        ):
            redis_module._build_pool()
        assert "redis:6379" in get_pool_failure()


class TestTheClientPathRedactsByPositionToo:
    def test_a_slashed_password_goes_on_the_client_path(self):
        """`get_redis_client` had no connection string to work from, so it
        redacted by URL shape alone -- and a password holding a `/` survives
        that. The string the pool was built from is kept for this."""
        conn = "redis://default:pa/ss@redis:6379/0"
        config = MagicMock()
        config.redis_config.redis_connection_string = conn
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", return_value=MagicMock()
        ):
            redis_module._build_pool()
        redis_module._pool = MagicMock()
        with patch("redis.Redis", side_effect=Exception(f"no connection to {conn}")):
            assert get_redis_client() is None
        reason = get_pool_failure()
        assert "pa/ss" not in reason
        assert "***" in reason


class TestTheReasonIsNeverBlankMidRebuild:
    def test_a_reader_during_a_rebuild_does_not_see_the_reason_cleared(self):
        """`_pool_error = None` at the top of `_build_pool` opened a window: a
        request landing in it read None and was told the connection string was
        missing on an instance that has one. The reason is assigned once, at
        the end, so the old one stands until the new one replaces it."""
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch("src.core.redis.get_learnhouse_config", return_value=config), patch(
            "redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")
        ):
            redis_module._build_pool()
        assert get_pool_failure() is not None

        seen = []

        def read_it_mid_build():
            seen.append(get_pool_failure())
            return config

        with patch(
            "src.core.redis.get_learnhouse_config", side_effect=read_it_mid_build
        ), patch("redis.ConnectionPool.from_url", return_value=MagicMock()):
            redis_module._build_pool()
        assert seen[0] is not None, "the reason was cleared before the rebuild finished"


class TestTheQueryParameterShapeIsRedactedToo:
    """redis-py takes the password as a query parameter as well, and neither
    of the other two passes can see one: there is no `@` to anchor on, and in
    the unix-socket form there is no `//host:` either.

    Dropping the query pass leaves the two URL passes green, so each shape
    needs its own row.
    """

    def test_a_tcp_url_with_the_password_as_a_parameter(self):
        out = redis_module._redact(
            "cannot parse redis://redis:6379/0?password=s3cr3t", None
        )
        assert "s3cr3t" not in out
        assert "password=***" in out

    def test_a_unix_socket_url_with_the_password_as_a_parameter(self):
        out = redis_module._redact(
            "cannot parse unix:///var/run/redis.sock?password=s3cr3t", None
        )
        assert "s3cr3t" not in out
        assert "password=***" in out

    def test_an_upper_case_parameter_is_redacted_too(self):
        """redis-py would not read it, so it is not the live password. It is
        still a secret sitting in the operator's setting, and this pass exists
        so one never reaches their screen."""
        out = redis_module._redact(
            "cannot parse redis://redis:6379/0?PASSWORD=s3cr3t", None
        )
        assert "s3cr3t" not in out

    def test_the_rest_of_the_message_survives(self):
        """The whole point of anchoring: the operator keeps the diagnostic."""
        out = redis_module._redact(
            "Error 61 connecting to redis:6379?auth=s3cr3t", None
        )
        assert out == "Error 61 connecting to redis:6379?auth=***"


class TestAQueryParameterPasswordHoldingASpace:
    """redis-py reads a password with a space in it, and the generic pass stops
    at one. Measured on redis-py 8.0.0: `?password=my pass` parses to
    `'my pass'`, and `?password=a+b c` to `'a b c'`."""

    def test_it_loses_its_tail_too(self):
        conn = "redis://redis:6379/0?password=my pass"
        out = redis_module._redact(f"cannot parse {conn}", conn)
        # The whole string, because the tail is the leak. Without the verbatim
        # pass this reads `password=*** pass`, which satisfies both
        # `"my pass" not in out` and `"password=***" in out`.
        assert out == "cannot parse redis://redis:6379/0?password=***"

    def test_a_plus_is_a_space_and_the_raw_text_is_what_we_redact(self):
        conn = "redis://redis:6379/0?password=a+b c"
        out = redis_module._redact(f"cannot parse {conn}", conn)
        assert out == "cannot parse redis://redis:6379/0?password=***"

    def test_a_one_character_password_leaves_the_diagnostic_alone(self):
        # Anchored on `password=`, not replaced wherever it appears. Unanchored,
        # this would read "Error 61 conn***cting to r***dis:6379".
        out = redis_module._redact(
            "Error 61 connecting to redis:6379", "redis://redis:6379/0?password=e"
        )
        assert out == "Error 61 connecting to redis:6379"


class TestAnAtInAQueryPasswordDoesNotWreckTheMessage:
    """The `@` finding from review 6162067837, measured on the Python side.
    `rfind("@")` over the whole string spliced the host and the query into one
    "password": `redis://h:6399/0?password=p@ss` turned the message into
    `redis://h:***@ss`, which both wrecks the text and leaves `ss` behind."""

    def test_the_message_survives_and_the_password_goes(self):
        conn = "redis://h:6399/0?password=p@ss"
        out = redis_module._redact(f"tried {conn} and failed", conn)
        assert out == "tried redis://h:6399/0?password=*** and failed"

    def test_a_raw_slash_in_the_userinfo_is_still_redacted(self):
        # No live string needs this row: redis-py 8.0.0 refuses this URL
        # outright, and its message is only "Port could not be cast to integer
        # value as 'pa'", which does not echo the URL -- so nothing in the API
        # hands this text to `_redact` today. The row is here because `text` is
        # whatever a caller passes, and because it is what holds the bound at
        # `?` rather than the first `/`. Widen the bound and this goes red.
        conn = "redis://default:pa/ss@redis:6379/0"
        out = redis_module._redact(f"cannot parse {conn}", conn)
        assert "pa/ss" not in out
        assert out == "cannot parse redis://default:***@redis:6379/0"
