from unittest.mock import Mock, patch

import pytest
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
