import logging
from unittest.mock import Mock, patch

import pytest
import redis.exceptions as redis_exceptions
from fastapi import HTTPException
from starlette.requests import Request

from src.services.security import rate_limiting
from src.services.security.rate_limiting import (
    RateLimitExceeded,
    SIGNUP_THROTTLE_RETRY_AFTER,
    _is_trusted_proxy,
    check_api_token_rate_limit,
    check_email_verification_rate_limit,
    check_login_rate_limit,
    check_password_reset_rate_limit,
    check_rate_limit,
    check_refresh_rate_limit,
    check_signup_email_rate_limit,
    enforce_signup_total_rate_limit,
    enforce_signup_org_rate_limit,
    enforce_invite_signup_rate_limit,
    check_invite_acceptance_rate_limit,
    check_invite_lookup_rate_limit,
    raise_signup_throttled,
    signup_org_hourly_cap,
    SIGNUP_ORG_HOURLY_CAP_DEFAULT,
    SIGNUP_ORG_HOURLY_CAP_ENV,
    check_signup_rate_limit,
    check_verification_resend_rate_limit,
    get_client_ip,
    get_redis_connection,
    increment_rate_limit,
    LIMITER_STORE_DOWN_RETRY_AFTER,
)


def _request(client_host=None, headers=None):
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in (headers or {}).items()
        ],
        "query_string": b"",
    }
    if client_host is not None:
        scope["client"] = (client_host, 12345)
    return Request(scope)


def test_rate_limit_exceeded_keeps_message_and_retry_after():
    exc = RateLimitExceeded("Too many requests", 17)

    assert exc.message == "Too many requests"
    assert exc.retry_after == 17
    assert str(exc) == "Too many requests"


def test_get_redis_connection_success_and_missing_config():
    redis_client = object()

    with patch(
        "src.services.security.rate_limiting._get_redis_pool_client",
        return_value=redis_client,
    ):
        assert get_redis_connection() is redis_client

    with patch(
        "src.services.security.rate_limiting._get_redis_pool_client",
        return_value=None,
    ):
        with pytest.raises(HTTPException) as exc_info:
            get_redis_connection()

    assert exc_info.value.status_code == 500
    assert exc_info.value.detail == "Redis connection string not found"


@pytest.mark.parametrize(
    "client_host,headers,expected",
    [
        (
            "127.0.0.1",
            {"X-Forwarded-For": "203.0.113.9, 10.0.0.2"},
            "203.0.113.9",
        ),
        (
            "127.0.0.1",
            {"X-Forwarded-For": "garbage", "X-Real-IP": "198.51.100.7"},
            "198.51.100.7",
        ),
        (
            "8.8.8.8",
            {"X-Forwarded-For": "203.0.113.8"},
            "8.8.8.8",
        ),
        ("not-an-ip", {"X-Forwarded-For": "203.0.113.8"}, "not-an-ip"),
        (None, {}, "unknown"),
    ],
)
def test_get_client_ip_handles_proxy_and_fallback_paths(
    client_host, headers, expected
):
    assert get_client_ip(_request(client_host=client_host, headers=headers)) == expected


def test_get_client_ip_ignores_invalid_real_ip_and_falls_back_to_direct_ip():
    request = _request(
        client_host="127.0.0.1",
        headers={"X-Real-IP": "not-an-ip"},
    )

    assert get_client_ip(request) == "127.0.0.1"


def test_is_trusted_proxy_checks_loopback_and_private_ranges():
    assert _is_trusted_proxy("127.0.0.1") is True
    assert _is_trusted_proxy("10.1.2.3") is True
    assert _is_trusted_proxy("8.8.8.8") is False
    assert _is_trusted_proxy("not-an-ip") is False


def test_check_rate_limit_first_attempt_uses_default_redis_connection():
    fake_redis = Mock()
    fake_redis.get.return_value = None
    fake_redis.ttl.return_value = -1

    with patch(
        "src.services.security.rate_limiting.get_redis_connection",
        return_value=fake_redis,
    ) as mock_conn:
        allowed, count, retry_after = check_rate_limit(
            key="login:203.0.113.9",
            max_attempts=3,
            window_seconds=60,
        )

    assert allowed is True
    assert count == 1
    assert retry_after == 60
    mock_conn.assert_called_once()
    fake_redis.setex.assert_called_once_with("rate_limit:login:203.0.113.9", 60, 1)


def test_check_rate_limit_blocks_when_limit_is_reached():
    fake_redis = Mock()
    fake_redis.get.return_value = b"3"
    fake_redis.ttl.return_value = -1

    allowed, count, retry_after = check_rate_limit(
        key="login:203.0.113.9",
        max_attempts=3,
        window_seconds=60,
        r=fake_redis,
    )

    assert allowed is False
    assert count == 3
    assert retry_after == 60
    fake_redis.incr.assert_not_called()


def test_check_rate_limit_blocks_uses_ttl_when_positive():
    fake_redis = Mock()
    fake_redis.get.return_value = b"3"
    fake_redis.ttl.return_value = 12

    allowed, count, retry_after = check_rate_limit(
        key="login:203.0.113.9",
        max_attempts=3,
        window_seconds=60,
        r=fake_redis,
    )

    assert allowed is False
    assert count == 3
    assert retry_after == 12


def test_check_rate_limit_increments_uses_default_window_when_ttl_missing():
    fake_redis = Mock()
    fake_redis.get.return_value = b"1"
    fake_redis.ttl.return_value = 0
    fake_redis.incr.return_value = 2

    allowed, count, retry_after = check_rate_limit(
        key="login:203.0.113.9",
        max_attempts=10,
        window_seconds=60,
        r=fake_redis,
    )

    assert allowed is True
    assert count == 2
    assert retry_after == 60
    fake_redis.incr.assert_called_once_with("rate_limit:login:203.0.113.9")


def test_check_rate_limit_increments_existing_counter():
    fake_redis = Mock()
    fake_redis.get.return_value = b"1"
    fake_redis.ttl.return_value = 15
    fake_redis.incr.return_value = 2

    allowed, count, retry_after = check_rate_limit(
        key="signup:203.0.113.9",
        max_attempts=10,
        window_seconds=3600,
        r=fake_redis,
    )

    assert allowed is True
    assert count == 2
    assert retry_after == 15
    fake_redis.incr.assert_called_once_with("rate_limit:signup:203.0.113.9")


def test_check_rate_limit_reasserts_expiry_when_ttl_negative():
    # rate_limiting.py:134-135 - if the key lost its TTL (e.g. it expired between
    # the GET and the INCR, so Redis recreated it without an expiry), the window
    # must be re-asserted via expire() so the counter resets.
    fake_redis = Mock()
    fake_redis.get.return_value = b"4"
    fake_redis.ttl.return_value = -1
    fake_redis.incr.return_value = 5

    allowed, count, retry_after = check_rate_limit(
        key="login:203.0.113.9",
        max_attempts=10,
        window_seconds=90,
        r=fake_redis,
    )

    assert allowed is True
    assert count == 5
    assert retry_after == 90
    fake_redis.expire.assert_called_once_with("rate_limit:login:203.0.113.9", 90)


def test_check_rate_limit_reasserts_expiry_when_incr_recreates_key():
    # rate_limiting.py:134-135 via the `new_count == 1` branch: the key expired
    # right before INCR, so INCR recreated it at 1 with no TTL.
    fake_redis = Mock()
    fake_redis.get.return_value = b"2"
    fake_redis.ttl.return_value = 5
    fake_redis.incr.return_value = 1

    allowed, count, retry_after = check_rate_limit(
        key="signup:203.0.113.9",
        max_attempts=10,
        window_seconds=120,
        r=fake_redis,
    )

    assert allowed is True
    assert count == 1
    assert retry_after == 120
    fake_redis.expire.assert_called_once_with("rate_limit:signup:203.0.113.9", 120)


def test_increment_rate_limit_existing_and_missing_keys():
    fake_redis = Mock()
    fake_redis.exists.side_effect = [True, False]

    with patch(
        "src.services.security.rate_limiting.get_redis_connection",
        return_value=fake_redis,
    ):
        increment_rate_limit("login:203.0.113.9", 60)
        increment_rate_limit("signup:203.0.113.9", 120)

    fake_redis.incr.assert_called_once_with("rate_limit:login:203.0.113.9")
    fake_redis.setex.assert_called_once_with("rate_limit:signup:203.0.113.9", 120, 1)


@pytest.mark.parametrize(
    "func,expected_key,max_attempts,window_seconds",
    [
        (check_login_rate_limit, "login:203.0.113.9", 30, 5 * 60),
        (check_signup_rate_limit, "signup:203.0.113.9", 10, 60 * 60),
        (check_refresh_rate_limit, "refresh:203.0.113.9", 60, 60),
        (check_api_token_rate_limit, "api_token:203.0.113.9", 10, 60 * 60),
    ],
)
def test_ip_based_wrappers_delegate_with_expected_limits(
    func, expected_key, max_attempts, window_seconds
):
    request = _request(client_host="203.0.113.9")

    with patch(
        "src.services.security.rate_limiting.get_client_ip",
        return_value="203.0.113.9",
    ), patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        allowed, retry_after = func(request)

    assert allowed is True
    assert retry_after == 9
    mock_check.assert_called_once_with(
        key=expected_key,
        max_attempts=max_attempts,
        window_seconds=window_seconds,
    )


@pytest.mark.parametrize(
    "func,input_value,expected_key",
    [
        (check_signup_email_rate_limit, " User@Example.com ", "signup_email:user@example.com"),
        (check_verification_resend_rate_limit, "User@Example.com", "verify_resend:user@example.com"),
        (check_password_reset_rate_limit, "User@Example.com", "password_reset:user@example.com"),
        (check_email_verification_rate_limit, "User@Example.com", "email_verify:user@example.com"),
    ],
)
def test_email_based_wrappers_lowercase_inputs(func, input_value, expected_key):
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(False, 1, 33),
    ) as mock_check:
        allowed, retry_after = func(input_value)

    assert allowed is False
    assert retry_after == 33
    mock_check.assert_called_once()
    assert mock_check.call_args.kwargs["key"] == expected_key


def test_signup_total_is_100_an_hour_for_the_instance():
    """FORK (kuploy): pins the number and the window."""
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        enforce_signup_total_rate_limit()

    mock_check.assert_called_once_with(
        key="signup_total",
        max_attempts=100,
        window_seconds=60 * 60,
    )


@pytest.mark.parametrize(
    "call, key, attempts, window",
    [
        (lambda: enforce_invite_signup_rate_limit(3, "CODE1234"), "signup_invite:3:CODE1234", 100, 60 * 60),
        (lambda: check_signup_email_rate_limit(" A@Test.com "), "signup_email:a@test.com", 10, 60 * 60),
        (
            lambda: check_invite_acceptance_rate_limit(
                Mock(client=Mock(host="1.2.3.4"), headers={}), 3
            ),
            "invite_accept:3:1.2.3.4",
            20,
            15 * 60,
        ),
    ],
)
def test_signup_limits_keep_their_count_and_window(call, key, attempts, window):
    """FORK (kuploy): pins the numbers."""
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        call()

    mock_check.assert_called_once_with(
        key=key, max_attempts=attempts, window_seconds=window
    )


def test_signup_total_refuses_when_full():
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(False, 100, 600),
    ), pytest.raises(HTTPException) as exc_info:
        enforce_signup_total_rate_limit()

    assert exc_info.value.status_code == 429
    # FORK (kuploy-cloud#1476): the refusal reports a constant, not the 600 the
    # stub handed back. Echoing the real figure was the oracle -- see
    # `raise_signup_throttled`.
    assert exc_info.value.headers == {
        "Retry-After": str(SIGNUP_THROTTLE_RETRY_AFTER)
    }


# ---------------------------------------------------------------------------
# FORK (kuploy-cloud#1476): the per-organization cap, its override, and the one
# refusal they all raise.
# ---------------------------------------------------------------------------


def test_signup_org_cap_is_30_an_hour_per_organization(monkeypatch):
    """Pins the number, the window AND the key's org dimension.

    The key is the point as much as the count: `signup_org` without the org id
    would be a second instance-wide total wearing a per-org name, and the
    organization whose learners it refuses would be whichever one signed up
    first.
    """
    monkeypatch.delenv(SIGNUP_ORG_HOURLY_CAP_ENV, raising=False)
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        enforce_signup_org_rate_limit(7)

    mock_check.assert_called_once_with(
        key="signup_org:7",
        max_attempts=30,
        window_seconds=60 * 60,
    )


def test_the_org_cap_and_the_instance_total_are_different_keys(monkeypatch):
    """They sit beside each other, so neither may answer for the other.

    If one were renamed onto the other's key, a single counter would serve both
    and whichever fired first would hide the other entirely.
    """
    monkeypatch.delenv(SIGNUP_ORG_HOURLY_CAP_ENV, raising=False)
    keys = []
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        side_effect=lambda **kw: keys.append((kw["key"], kw["max_attempts"])) or (True, 1, 9),
    ):
        enforce_signup_org_rate_limit(7)
        enforce_signup_total_rate_limit()

    assert keys == [("signup_org:7", 30), ("signup_total", 100)]


@pytest.mark.parametrize(
    "value, expected",
    [
        ("75", 75),
        ("  42  ", 42),
        ("1", 1),
        # Anything that is not a positive whole number leaves the cap at 30.
        # An operator typo must not take sign-up down, and must not remove the
        # ceiling either.
        ("abc", SIGNUP_ORG_HOURLY_CAP_DEFAULT),
        ("", SIGNUP_ORG_HOURLY_CAP_DEFAULT),
        ("0", SIGNUP_ORG_HOURLY_CAP_DEFAULT),
        ("-5", SIGNUP_ORG_HOURLY_CAP_DEFAULT),
        ("12.5", SIGNUP_ORG_HOURLY_CAP_DEFAULT),
    ],
)
def test_the_operator_override_is_read_and_validated(monkeypatch, value, expected):
    monkeypatch.setenv(SIGNUP_ORG_HOURLY_CAP_ENV, value)
    assert signup_org_hourly_cap() == expected


def test_the_override_is_unset_by_default(monkeypatch):
    monkeypatch.delenv(SIGNUP_ORG_HOURLY_CAP_ENV, raising=False)
    assert signup_org_hourly_cap() == 30


def test_the_override_is_read_per_call_not_at_import(monkeypatch):
    """An operator restarts the pod; they do not rebuild the image.

    Reading the environment once at import would freeze the cap at whatever the
    module first saw, and a changed setting would be silently ignored.
    """
    monkeypatch.setenv(SIGNUP_ORG_HOURLY_CAP_ENV, "11")
    assert signup_org_hourly_cap() == 11
    monkeypatch.setenv(SIGNUP_ORG_HOURLY_CAP_ENV, "22")
    assert signup_org_hourly_cap() == 22


def test_the_override_moves_the_cap_actually_enforced(monkeypatch):
    """The override is wired to the limit, not merely readable."""
    monkeypatch.setenv(SIGNUP_ORG_HOURLY_CAP_ENV, "90")
    with patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        enforce_signup_org_rate_limit(7)

    assert mock_check.call_args.kwargs["max_attempts"] == 90


def test_invite_lookups_are_capped_per_ip_and_org(monkeypatch):
    monkeypatch.delenv(SIGNUP_ORG_HOURLY_CAP_ENV, raising=False)
    request = _request(client_host="203.0.113.9")

    with patch(
        "src.services.security.rate_limiting.get_client_ip",
        return_value="203.0.113.9",
    ), patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(False, 31, 600),
    ) as mock_check:
        allowed, retry_after = check_invite_lookup_rate_limit(request, 7)

    assert allowed is False
    assert retry_after == 600
    mock_check.assert_called_once_with(
        key="invite_lookup:7:203.0.113.9",
        max_attempts=30,
        window_seconds=60 * 60,
    )


def test_the_lookup_cap_follows_the_operator_override(monkeypatch):
    """One setting raises the intake and the lookups it takes to use it."""
    monkeypatch.setenv(SIGNUP_ORG_HOURLY_CAP_ENV, "90")
    request = _request(client_host="203.0.113.9")

    with patch(
        "src.services.security.rate_limiting.get_client_ip",
        return_value="203.0.113.9",
    ), patch(
        "src.services.security.rate_limiting.check_rate_limit",
        return_value=(True, 1, 9),
    ) as mock_check:
        check_invite_lookup_rate_limit(request, 7)

    assert mock_check.call_args.kwargs["max_attempts"] == 90


def _refusal(call):
    with pytest.raises(HTTPException) as caught:
        call()
    return caught.value


def test_every_signup_throttle_raises_the_same_refusal(monkeypatch):
    """The oracle close, at the service end.

    A signed-out caller on the invite route can be refused by the IP throttle
    with a wrong code, or by a sign-up cap with a correct one. While those two
    said different things, the 429 answered "is this code real?" — and the
    throttle was already spent, so each further guess was free.

    Status, detail and Retry-After must match across all of them. Give any one
    of them a message of its own and this fails.

    EACH ONE IS ASKED UNDER A DIFFERENT REMAINING TIME, which the first version
    of this test did not do: it stubbed one figure for all four, so every
    refusal echoed the same 600 and the set collapsed to one shape for the wrong
    reason. The leak was precisely that the figure varied -- a wrong code could
    never exceed 900, a correct one refused deeper could read 2400 -- so a pin
    that holds the figure still cannot see it (review of PR 79, finding 1).
    """
    monkeypatch.delenv(SIGNUP_ORG_HOURLY_CAP_ENV, raising=False)
    cases = [
        (30, lambda: enforce_signup_org_rate_limit(7)),
        (900, lambda: enforce_signup_total_rate_limit()),
        (2400, lambda: enforce_invite_signup_rate_limit(7, "CODE1234")),
        (3599, lambda: raise_signup_throttled()),
    ]
    refusals = []
    for remaining, call in cases:
        with patch(
            "src.services.security.rate_limiting.check_rate_limit",
            return_value=(False, 999, remaining),
        ):
            refusals.append(_refusal(call))

    shapes = {(r.status_code, r.detail, tuple(sorted((r.headers or {}).items()))) for r in refusals}
    assert len(shapes) == 1, f"refusals differ: {shapes}"
    one = refusals[0]
    assert one.status_code == 429
    assert one.headers["Retry-After"] == str(SIGNUP_THROTTLE_RETRY_AFTER)
    # Says nothing about a code, and nothing about a clock.
    assert "code" not in one.detail.lower()


def test_the_refusal_sentence_carries_no_figure(monkeypatch):
    """The words must not promise a time (review of PR 79 at 69f16183d).

    A constant cannot be true for both windows. A tenant refused by the
    hour-long cap at minute 1 used to be told "about 15 minute(s)" and was
    still refused at 15. So the sentence says nothing about when, and
    `Retry-After` carries the shortest window as a floor.

    Asserted as "no digits at all", and under a moved constant, because the
    failure this guards against is someone reading the number back out of
    `SIGNUP_THROTTLE_RETRY_AFTER` into the sentence -- which is exactly how the
    clock leaked the first time.
    """
    monkeypatch.setattr(rate_limiting, "SIGNUP_THROTTLE_RETRY_AFTER", 2400)
    refusal = _refusal(lambda: raise_signup_throttled())
    assert not any(ch.isdigit() for ch in refusal.detail), refusal.detail
    assert refusal.headers["Retry-After"] == "2400"


def test_the_reported_figure_is_the_shortest_window_in_play():
    """FORK (kuploy-cloud#1476): the constant tracks the acceptance throttle.

    `raise_signup_throttled`'s docstring argues for the SHORTEST of the two
    windows, so that nobody waits out an hour they did not owe. That argument
    is only true while the constant really is the shorter one, and the two live
    in different functions. So the acceptance throttle's window is read from
    the call it makes, not copied here.
    """
    seen = {}

    def record(*, key, max_attempts, window_seconds):
        seen["window"] = window_seconds
        return (True, 0, 0)

    with patch(
        "src.services.security.rate_limiting.check_rate_limit", side_effect=record
    ):
        check_invite_acceptance_rate_limit(_request("203.0.113.9"), 7)

    assert SIGNUP_THROTTLE_RETRY_AFTER == seen["window"] == 15 * 60
    # And it is shorter than the window the sign-up caps run on.
    assert SIGNUP_THROTTLE_RETRY_AFTER < 60 * 60


class TestALimiterOutageRefusesInAShapeTheCallerCanRead:
    """FORK (kuploy-cloud#1509): a Redis outage is a 503, not a blank 500.

    The side does not change: every throttle still refuses. What is pinned here
    is the shape of the refusal, and that it is raised in `check_rate_limit`
    once rather than at each call site -- the test rows reach it through the
    real callers rather than only through the function itself, because "fixed
    in one place" is a claim about the callers, not about the function.
    """

    @staticmethod
    def _dying(verb, error=None):
        """A Redis double that answers every verb but `verb`, which raises."""
        fake = Mock()
        fake.get.return_value = b"2"
        fake.ttl.return_value = 30
        fake.incr.return_value = 3
        getattr(fake, verb).side_effect = (
            error if error is not None else redis_exceptions.ConnectionError(
                "Error 61 connecting to redis:6379. Connection refused."
            )
        )
        return fake

    @pytest.mark.parametrize("verb", ["get", "ttl", "incr", "expire"])
    def test_any_verb_on_the_counter_path_refuses_with_503(self, verb):
        """Every Redis call is inside the `try`, not just the first.

        `get` is the one an outage hits first, so a catch around that call
        alone would look fixed. `expire` is the last and only runs on the
        re-assert branch, which is why the double answers `incr` with 1.
        """
        fake = self._dying(verb)
        fake.incr.return_value = 1  # forces the `expire` re-assert branch

        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit(
                key="login:203.0.113.9",
                max_attempts=30,
                window_seconds=5 * 60,
                r=fake,
            )

        assert exc_info.value.status_code == 503
        assert exc_info.value.headers == {"Retry-After": "60"}

    def test_the_first_arrival_of_the_window_refuses_too(self):
        """`setex` runs only when the key is absent, which is the common case.

        An outage does not wait for a key to exist, so the arm that creates one
        has to refuse as well. It is reached by a `get` that answers None,
        which is why this row cannot ride on the parametrized one above.
        """
        fake = Mock()
        fake.get.return_value = None
        fake.ttl.return_value = -2
        fake.setex.side_effect = redis_exceptions.ConnectionError("down")

        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit(key="signup:203.0.113.9", max_attempts=10,
                             window_seconds=60 * 60, r=fake)

        assert exc_info.value.status_code == 503

    def test_the_refusal_is_not_mistaken_for_a_throttle_or_a_crash(self):
        """503 is the whole point: 429 would blame the learner, 500 tells
        them nothing. The sentence has to be readable by someone who has never
        heard of Redis, and it has to promise a retry, because that is what
        `Retry-After` commits to."""
        fake = self._dying("get")

        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit(key="login:x", max_attempts=1, window_seconds=60, r=fake)

        error = exc_info.value
        assert error.status_code not in (429, 500)
        assert error.status_code == 503
        assert "redis" not in str(error.detail).lower()
        assert str(error.detail).endswith(".")
        assert int((error.headers or {})["Retry-After"]) == LIMITER_STORE_DOWN_RETRY_AFTER

    @pytest.mark.parametrize(
        "error",
        [
            redis_exceptions.ConnectionError("Connection refused"),
            redis_exceptions.TimeoutError("Timeout reading from socket"),
            redis_exceptions.BusyLoadingError("Redis is loading the dataset"),
            redis_exceptions.ResponseError("WRONGTYPE Operation against a key"),
        ],
        ids=["connection", "timeout", "loading", "wrongtype"],
    )
    def test_every_way_the_store_can_fail_to_answer_refuses(self, error):
        """The issue names `ConnectionError`; narrowing the catch to it would
        pass that sentence and still hand a learner a 500 for a timeout or for a
        poisoned counter key. Not for `loading`: `BusyLoadingError` subclasses
        `ConnectionError`, so that row stays green under the narrowing and is
        kept for the behaviour, not as a pin on the catch's width."""
        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit(key="login:x", max_attempts=5, window_seconds=60,
                             r=self._dying("get", error))

        assert exc_info.value.status_code == 503

    @pytest.mark.parametrize("stored", [b"not-a-number", b"", b"1.5", b"nan "])
    def test_a_counter_holding_something_that_is_not_a_count_refuses_too(self, stored):
        """A key the limiter cannot read is the same inability as a key it
        cannot reach. `WRONGTYPE` already refuses, via `RedisError`; a key
        holding `b"not-a-number"` is the other half of the same poisoning, and
        before this it reached the learner as a 500. Raised by reviewer A on
        PR 86."""
        fake = Mock()
        fake.get.return_value = stored
        fake.ttl.return_value = 30

        with pytest.raises(HTTPException) as exc_info:
            check_rate_limit(key="login:x", max_attempts=5, window_seconds=60, r=fake)

        assert exc_info.value.status_code == 503
        assert exc_info.value.headers["Retry-After"] == str(LIMITER_STORE_DOWN_RETRY_AFTER)
        # And it counted nothing: a refusal is not an attempt.
        fake.incr.assert_not_called()
        fake.setex.assert_not_called()

    def test_the_parse_guard_catches_the_parse_and_not_everything_else(self):
        """Pins the WIDTH of the parse's `except`, which nothing else can. Every
        other row drives a `ValueError`, so widening that catch to `Exception`
        leaves them all green while any bug on that line silently becomes "try
        again in a minute". The only way to see the difference is to make the
        parse itself raise something that is not a parse failure."""

        class _CounterThatBlowsUp:
            def __int__(self):
                raise RuntimeError("not a parse failure")

        fake = Mock()
        fake.get.return_value = _CounterThatBlowsUp()
        fake.ttl.return_value = 30

        with pytest.raises(RuntimeError, match="not a parse failure"):
            check_rate_limit(key="login:x", max_attempts=5, window_seconds=60, r=fake)

    def test_an_unreadable_counter_tells_the_operator_what_it_found(self, caplog):
        """The operator needs the class, because a poisoned key is fixed by
        deleting the key and an outage is not."""
        fake = Mock()
        fake.get.return_value = b"not-a-number"
        fake.ttl.return_value = 30

        with caplog.at_level(logging.ERROR):
            with pytest.raises(HTTPException):
                check_rate_limit(key="login:bob", max_attempts=5, window_seconds=60, r=fake)

        assert len(caplog.records) == 1
        message = caplog.records[0].getMessage()
        assert "store unavailable" in message
        assert "login:bob" in message
        assert "ValueError" in message

    def test_a_failure_that_is_not_the_store_is_left_alone(self):
        """The catch must not become a blanket. A bug in this process is not an
        outage, and turning one into "try again in a minute" would hide it from
        the operator and promise the learner a recovery that never comes. The
        parse of the counter is the one exception, and its `try` is tight around
        that one line: a `ValueError` from anywhere else still propagates, which
        is what this row holds."""
        fake = Mock()
        fake.get.side_effect = ValueError("not a redis failure")

        with pytest.raises(ValueError):
            check_rate_limit(key="login:x", max_attempts=5, window_seconds=60, r=fake)

    def test_it_refuses_rather_than_allowing_and_counts_nothing(self):
        """Failing closed, which #1476 cares about: the outage must not return
        an `is_allowed` of any kind, and it must not leave a half-written
        counter behind that would refuse a learner after Redis recovers."""
        fake = self._dying("ttl")

        with pytest.raises(HTTPException):
            check_rate_limit(key="signup_org:7", max_attempts=30,
                             window_seconds=60 * 60, r=fake)

        fake.incr.assert_not_called()
        fake.setex.assert_not_called()
        fake.expire.assert_not_called()

    def test_the_operator_gets_a_line_naming_the_store_and_the_key(self, caplog):
        """The operator's half of the pain. A stack trace does not say which
        subsystem died; this line says the store is unavailable, which key was
        being refused, and the exception class -- so a dead Redis and a
        poisoned key can be told apart without the crash doing it."""
        with caplog.at_level(logging.ERROR, logger=rate_limiting.__name__):
            with pytest.raises(HTTPException):
                check_rate_limit(
                    key="login:203.0.113.9",
                    max_attempts=30,
                    window_seconds=300,
                    r=self._dying(
                        "get",
                        redis_exceptions.TimeoutError("Timeout reading from socket"),
                    ),
                )

        assert len(caplog.records) == 1
        message = caplog.records[0].getMessage()
        assert "store unavailable" in message
        assert "login:203.0.113.9" in message
        assert "TimeoutError" in message
        assert "Timeout reading from socket" in message

    def test_a_healthy_store_logs_nothing_and_still_answers_with_a_tuple(self, caplog):
        """The guard is silent in the normal case. A limiter that logs an error
        on every allowed request trains the operator to ignore the line that
        matters."""
        fake = Mock()
        fake.get.return_value = b"2"
        fake.ttl.return_value = 30
        fake.incr.return_value = 3

        with caplog.at_level(logging.ERROR, logger=rate_limiting.__name__):
            allowed, count, retry_after = check_rate_limit(
                key="login:203.0.113.9", max_attempts=30, window_seconds=300, r=fake
            )

        assert (allowed, count, retry_after) == (True, 3, 30)
        assert caplog.records == []

    def test_a_real_throttle_is_still_a_429_not_a_503(self):
        """The two refusals must stay apart. If the outage shape leaked into
        the throttle path, every rate-limited sign-up would start telling the
        caller to come back in a minute -- and `raise_signup_throttled` exists
        precisely so the sign-up refusal says nothing that varies."""
        fake = Mock()
        fake.get.return_value = b"100"
        fake.ttl.return_value = 1800

        with patch(
            "src.services.security.rate_limiting.get_redis_connection",
            return_value=fake,
        ):
            with pytest.raises(HTTPException) as exc_info:
                enforce_signup_total_rate_limit()

        assert exc_info.value.status_code == 429
        assert exc_info.value.headers == {"Retry-After": str(SIGNUP_THROTTLE_RETRY_AFTER)}

    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(
                lambda: check_login_rate_limit(_request(client_host="203.0.113.9")),
                id="login",
            ),
            pytest.param(
                lambda: check_email_verification_rate_limit("learner@test.com"),
                id="verify-email",
            ),
            pytest.param(
                lambda: check_password_reset_rate_limit("learner@test.com"),
                id="password-reset",
            ),
            pytest.param(lambda: enforce_signup_total_rate_limit(), id="signup-total"),
            pytest.param(lambda: enforce_signup_org_rate_limit(7), id="signup-org"),
            pytest.param(
                lambda: check_invite_lookup_rate_limit(
                    _request(client_host="203.0.113.9"), 7
                ),
                id="invite-lookup",
            ),
        ],
    )
    def test_the_callers_inherit_the_503_without_a_catch_of_their_own(self, call):
        """"Fixed in one place" is a claim about the call sites, so these rows
        go through the real wrappers and the real `check_rate_limit`. The two
        shapes are both here: the `check_*` wrappers that return a tuple for
        their router to act on, and the `enforce_*` ones that raise. Neither
        gets to return an allowance, and neither needs a catch of its own."""
        fake = Mock()
        fake.get.side_effect = redis_exceptions.ConnectionError(
            "Error 61 connecting to redis:6379. Connection refused."
        )

        with patch(
            "src.services.security.rate_limiting.get_redis_connection",
            return_value=fake,
        ):
            with pytest.raises(HTTPException) as exc_info:
                call()

        assert exc_info.value.status_code == 503
        assert exc_info.value.headers == {"Retry-After": "60"}


class TestGetRedisConnectionSaysWhichNoneItGot:
    """#88: the 500 said "Redis connection string not found" whether or not a
    connection string was found. An operator who set a bad one was sent to
    look for a setting that is already there."""

    def test_a_missing_setting_still_says_the_setting_is_missing(self):
        with patch(
            "src.services.security.rate_limiting._get_redis_pool_client",
            return_value=None,
        ), patch(
            "src.services.security.rate_limiting._get_redis_pool_failure",
            return_value=None,
        ):
            with pytest.raises(HTTPException) as exc_info:
                get_redis_connection()
        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Redis connection string not found"

    def test_a_recorded_reason_sends_the_operator_to_the_log(self):
        """It used to read "Redis is configured but its connection could not
        be established". A reason can also be a configuration that would not
        load, and then that sentence claims something false, so it says what
        is true of both: there is a reason, and it is in the log."""
        with patch(
            "src.services.security.rate_limiting._get_redis_pool_client",
            return_value=None,
        ), patch(
            "src.services.security.rate_limiting._get_redis_pool_failure",
            return_value="ValueError: bad db index",
        ):
            with pytest.raises(HTTPException) as exc_info:
                get_redis_connection()
        assert exc_info.value.status_code == 500
        assert exc_info.value.detail != "Redis connection string not found"
        assert "server log" in exc_info.value.detail
        assert "configured" not in exc_info.value.detail

    def test_the_cause_itself_stays_out_of_the_response(self):
        """The detail reaches whoever made the request, and a connection
        error can quote a URL that carries the Redis password. The reason goes
        to the log; put it in the body and this row fails."""
        with patch(
            "src.services.security.rate_limiting._get_redis_pool_client",
            return_value=None,
        ), patch(
            "src.services.security.rate_limiting._get_redis_pool_failure",
            return_value="ConnectionError: Error 61 connecting to redis://default:s3cr3t@redis:6379",
        ):
            with pytest.raises(HTTPException) as exc_info:
                get_redis_connection()
        assert "s3cr3t" not in exc_info.value.detail
        assert "redis://" not in exc_info.value.detail


class TestTheWireFromRedisToThe500IsReal:
    """A review of this branch replaced the `get_pool_failure` import at
    `rate_limiting.py:15` with a stub returning None and the whole suite
    stayed green: every row above patches `_get_redis_pool_failure`, so the
    one wire carrying `_pool_error` to the 500 was never exercised. Cut it and
    the old sentence comes back everywhere.

    These rows leave the getter real and set the state in `src.core.redis`.
    """

    def test_a_real_build_failure_reaches_the_500(self):
        import src.core.redis as redis_module
        from unittest.mock import MagicMock

        redis_module.reset_pool()
        config = MagicMock()
        config.redis_config.redis_connection_string = "redis://localhost:6379/0"
        with patch(
            "src.core.redis.get_learnhouse_config", return_value=config
        ), patch("redis.ConnectionPool.from_url", side_effect=ValueError("bad db index")):
            with pytest.raises(HTTPException) as exc_info:
                get_redis_connection()
        redis_module.reset_pool()
        assert exc_info.value.status_code == 500
        assert "server log" in exc_info.value.detail
        assert exc_info.value.detail != "Redis connection string not found"

    def test_a_real_missing_setting_reaches_the_other_sentence(self):
        """The other direction through the same wire, or a getter stubbed to
        always report a failure would pass the row above."""
        import src.core.redis as redis_module
        from unittest.mock import MagicMock

        redis_module.reset_pool()
        config = MagicMock()
        config.redis_config.redis_connection_string = ""
        with patch("src.core.redis.get_learnhouse_config", return_value=config):
            with pytest.raises(HTTPException) as exc_info:
                get_redis_connection()
        redis_module.reset_pool()
        assert exc_info.value.detail == "Redis connection string not found"
