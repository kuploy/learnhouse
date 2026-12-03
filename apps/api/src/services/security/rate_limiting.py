"""
Redis-based rate limiting service for authentication endpoints.

Rate limits:
- Login: 30 attempts per 5 minutes per IP
- Signup: 10 attempts per hour per IP
- Verification resend: 5 attempts per 5 minutes per email
"""
import ipaddress
import logging
import os
from typing import NoReturn, Tuple
from fastapi import HTTPException, Request
from redis.exceptions import RedisError
from src.core.redis import get_pool_failure as _get_redis_pool_failure
from src.core.redis import get_redis_client as _get_redis_pool_client

logger = logging.getLogger(__name__)


class RateLimitExceeded(Exception):
    """Exception raised when rate limit is exceeded."""
    def __init__(self, message: str, retry_after: int):
        self.message = message
        self.retry_after = retry_after
        super().__init__(self.message)


def get_redis_connection():
    """Get Redis connection from shared pool.

    Two different things make the pool None, and this used to answer the same
    sentence for both (#88). A missing setting is the operator forgetting to
    configure Redis; a build failure is a setting that IS there and does not
    work. The detail stays short on purpose: the cause itself goes to the log
    at WARNING, because a connection error can quote the URL and that URL
    carries the Redis password, and this detail reaches whoever made the
    request.
    """
    r = _get_redis_pool_client()
    if r is None:
        reason = _get_redis_pool_failure()
        raise HTTPException(
            status_code=500,
            detail=(
                # Not "Redis is configured but its connection could not be
                # established": the reason can also be a configuration that
                # would not load, and claiming Redis was configured would then
                # be false.
                "Redis could not be used — the reason is in the server log"
                if reason
                else "Redis connection string not found"
            ),
        )
    return r


def _is_trusted_proxy(ip: str) -> bool:
    """Check if the direct connection IP is from a trusted local proxy."""
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


def get_client_ip(request: Request) -> str:
    """
    Extract client IP from request, considering proxy headers.

    Only trusts X-Forwarded-For/X-Real-IP when the direct connection
    comes from a private/loopback address (i.e., a local reverse proxy).
    """
    # SECURITY: This trusts X-Forwarded-For only when the direct connection comes
    # from a private IP (assumed to be a trusted reverse proxy).
    # REQUIREMENT: The reverse proxy MUST strip and rewrite X-Forwarded-For headers
    # from untrusted clients. If the proxy passes through client-supplied headers,
    # IP spoofing can bypass rate limits.
    # For self-hosted deployments without a reverse proxy, set
    # LEARNHOUSE_SECURITY__TRUST_PROXY_HEADERS=false in config to disable this.
    direct_ip = request.client.host if request.client else None

    # Only trust proxy headers if request comes from a local reverse proxy
    if direct_ip and _is_trusted_proxy(direct_ip):
        # Check for forwarded headers (reverse proxy)
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            # Take the first IP in the chain (original client)
            client_ip = forwarded.split(",")[0].strip()
            # Validate it's a real IP, not garbage
            try:
                ipaddress.ip_address(client_ip)
                return client_ip
            except ValueError:
                pass

        # Check for real IP header
        real_ip = request.headers.get("X-Real-IP")
        if real_ip:
            real_ip = real_ip.strip()
            try:
                ipaddress.ip_address(real_ip)
                return real_ip
            except ValueError:
                pass

    # Fall back to direct client host
    if direct_ip:
        return direct_ip

    return "unknown"


LIMITER_STORE_DOWN_RETRY_AFTER = 60


def _raise_limiter_store_down(key: str, error: Exception) -> NoReturn:
    """
    FORK (kuploy-cloud#1509): the refusal when the limiter's store is down.

    WHAT IT IS NOT. It is not a decision to let the arrival through. Every
    throttle here still fails CLOSED, because an outage that let everyone in is
    the flood the caps exist to stop, and on an Academy wired to a Kuploy
    instance for sign-in that door is the only way in. What changes is the
    SHAPE of the refusal, which is all #1509 asked for.

    WHAT WAS WRONG. `redis.exceptions.ConnectionError` left `check_rate_limit`
    uncaught, so a learner arriving during an outage got a blank 500 and no
    reason to come back, and the operator reading the log got a stack trace
    rather than a sentence naming the store. A 503 with `Retry-After` is a
    refusal both of them can act on, and it is the shape the 429 path next door
    already gives them.

    WHY `RedisError` AND NOT `ConnectionError`. The issue names the connection
    error because that is the outage everyone pictures, but a timeout is the
    same outage arriving more slowly, and `WRONGTYPE` on a counter key means
    the limiter cannot count either. Every one of them is the store failing to
    answer, and none of them should reach a learner as a stack trace. The log
    line carries the class name, so an operator can still tell a dead Redis
    from a poisoned key — which a narrower catch would have told them by
    crashing.

    WHY 60 SECONDS, flat. The window the caller was enforcing is unknown here
    and would be the wrong answer anyway: it measures when the allowance
    resets, not when the store comes back, and nothing in this process knows
    the latter. A minute is short enough that a learner waiting it out is not
    locked out of a recovered instance, and long enough that a browser retrying
    does not hammer a Redis that is still coming up.
    """
    logger.error(
        "Rate limiter store unavailable, refusing %r: %s: %s",
        key,
        type(error).__name__,
        error,
    )
    raise HTTPException(
        status_code=503,
        detail="Service temporarily unavailable. Please try again in a minute.",
        headers={"Retry-After": str(LIMITER_STORE_DOWN_RETRY_AFTER)},
    )


def check_rate_limit(
    key: str,
    max_attempts: int,
    window_seconds: int,
    r=None
) -> Tuple[bool, int, int]:
    """
    Check if rate limit is exceeded for a given key.

    Args:
        key: Unique identifier for rate limiting (e.g., "login:192.168.1.1")
        max_attempts: Maximum number of attempts allowed
        window_seconds: Time window in seconds
        r: Optional Redis connection (creates new one if not provided)

    Returns:
        Tuple of (is_allowed, current_count, seconds_until_reset)
    """
    if r is None:
        r = get_redis_connection()

    rate_limit_key = f"rate_limit:{key}"

    # FORK (kuploy-cloud#1509): every Redis call this function makes is inside
    # this one `try`, and the refusal is raised here rather than at the call
    # sites, because all of them inherit the same outage. See
    # `_raise_limiter_store_down` for why it refuses rather than allows.
    try:
        # Get current count
        current_count = r.get(rate_limit_key)
        ttl = r.ttl(rate_limit_key)

        if current_count is None:
            # First attempt - set counter with expiry
            r.setex(rate_limit_key, window_seconds, 1)
            return True, 1, window_seconds

        try:
            current_count = int(current_count)
        except (ValueError, TypeError) as parse_error:
            # FORK (kuploy-cloud#1509): the store answered, with something that
            # is not a count. The limiter cannot count either way, so it is the
            # same refusal and not a 500 — `WRONGTYPE` already lands here via
            # `RedisError`, and a key holding `b"not-a-number"` is the other
            # half of the same poisoning. The `try` is TIGHT around the parse
            # on purpose: a `ValueError` from anywhere else on this path is a
            # bug in this process and still propagates, per
            # `test_a_failure_that_is_not_the_store_is_left_alone`.
            #
            # `TypeError` IS DEFENSIVE, and no test reaches it — don't go
            # looking for the input that does. Every byte string `redis-py`
            # can hand back raises `ValueError`, and the one value that
            # raises `TypeError`, `None`, is taken by the `is None` branch
            # above. It is here so a future client type cannot turn this back
            # into a 500. Review 6143647277 measured that dropping it leaves
            # all 75 rows green.
            #
            # Raised by reviewer A on PR 86.
            _raise_limiter_store_down(key, parse_error)

        if current_count >= max_attempts:
            # Rate limit exceeded
            return False, current_count, ttl if ttl > 0 else window_seconds

        # Increment counter atomically. If the key expired between the GET above
        # and this INCR, Redis recreates it WITHOUT a TTL, which would leave a
        # counter that never resets and permanently blocks the key. Re-assert the
        # expiry whenever the key has no TTL so the window always rolls over.
        new_count = r.incr(rate_limit_key)
        if new_count == 1 or ttl is None or ttl < 0:
            r.expire(rate_limit_key, window_seconds)
            ttl = window_seconds
        return True, new_count, ttl if ttl > 0 else window_seconds
    except RedisError as error:
        _raise_limiter_store_down(key, error)


def check_login_rate_limit(request: Request) -> Tuple[bool, int]:
    """
    Check login rate limit: 30 attempts per 5 minutes per IP.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    ip = get_client_ip(request)
    key = f"login:{ip}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=30,
        window_seconds=5 * 60  # 5 minutes
    )

    return is_allowed, retry_after


def check_signup_rate_limit(request: Request) -> Tuple[bool, int]:
    """
    Check signup rate limit: 10 attempts per hour per IP.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    ip = get_client_ip(request)
    key = f"signup:{ip}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=10,
        window_seconds=60 * 60  # 1 hour
    )

    return is_allowed, retry_after


def check_signup_email_rate_limit(email: str) -> tuple[bool, int]:
    """
    FORK (kuploy-learnhouse#45): 10 sign-up attempts per hour per email address.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"signup_email:{email.strip().lower()}"

    is_allowed, _, retry_after = check_rate_limit(
        key=key,
        max_attempts=10,
        window_seconds=60 * 60  # 1 hour
    )

    return is_allowed, retry_after


SIGNUP_ORG_HOURLY_CAP_DEFAULT = 30
SIGNUP_ORG_HOURLY_CAP_ENV = "LEARNHOUSE_SIGNUP_ORG_HOURLY_CAP"


def signup_org_hourly_cap() -> int:
    """
    FORK (kuploy-cloud#1476): uninvited sign-ups allowed per organization per
    hour, 30 unless the operator raises it.

    Read on every call, not at import, so an operator expecting a classroom
    intake can raise it by restarting the pod rather than rebuilding the image.
    A value that is not a positive whole number is ignored rather than crashing
    sign-up: an operator typo must not take the route down, and falling back to
    30 keeps a cap in place instead of removing one.
    """
    raw = os.environ.get(SIGNUP_ORG_HOURLY_CAP_ENV, "").strip()
    if not raw:
        return SIGNUP_ORG_HOURLY_CAP_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        return SIGNUP_ORG_HOURLY_CAP_DEFAULT
    return value if value > 0 else SIGNUP_ORG_HOURLY_CAP_DEFAULT


SIGNUP_THROTTLE_RETRY_AFTER = 15 * 60


def raise_signup_throttled() -> None:
    """
    The ONE refusal every sign-up throttle raises (kuploy-cloud#1476).

    WHY ONE. On the invite-code route a signed-out caller could read the code's
    validity off the refusal itself: a wrong code past the IP throttle said
    "Too many invite-code attempts", while a correct code past a sign-up cap
    said "Too many sign-ups right now". The status matched, the words did not,
    so 429 answered "is this code real?" for free and without limit — the
    throttle was already spent, so each further guess cost nothing.

    WHY IT TAKES NO ARGUMENT, which is the whole of the fix and was wrong in the
    first version of this branch (review of PR 79, finding 1). Making the words
    identical was not enough, because the CLOCK still answered the question. A
    wrong code is refused by the acceptance throttle, 20 attempts over 15
    minutes, so its remaining time can never exceed 900. A correct code passes
    that exemption and can be refused deeper by a cap on a 1-hour window. Same
    route, same body, measured: a wrong code came back `Retry-After: 900` and
    "about 15 minute(s)", a correct one `Retry-After: 2400` and "about 40
    minute(s)". Any figure above 900 could only have come from the deeper cap,
    so the refusal still said "this code is real" -- the same answer, moved into
    another field of the same response.

    So no caller passes a figure and none can. One constant for every sign-up
    refusal, and the response carries nothing that varies with which throttle
    produced it.

    WHY THE SHORTEST WINDOW, not the longest. The figure is now a hint rather
    than a fact, so one of the two is going to be wrong. Reporting an hour makes
    someone refused for 15 minutes wait 45 minutes they did not owe. Reporting
    15 minutes has an hour-capped caller come back early and be refused again,
    which costs them a retry and nothing else. A class waiting out somebody
    else's hour is the worse of the two.
    """
    # NO FIGURE IN THE SENTENCE (review of PR 79 at 69f16183d). Once the
    # number is a constant it cannot be true for both windows: a tenant refused
    # by the hour-long cap at minute 1 would be told 15 minutes and refused
    # again at 15. So the words promise nothing and `Retry-After` carries the
    # shortest window, which is a floor the caller can rely on rather than an
    # estimate that is wrong three times in four.
    raise HTTPException(
        status_code=429,
        detail="Too many sign-up attempts. Please try again later.",
        headers={"Retry-After": str(SIGNUP_THROTTLE_RETRY_AFTER)},
    )


def enforce_signup_total_rate_limit() -> None:
    """
    FORK (kuploy): 100 open sign-ups per hour for the whole instance, because
    every sign-up sends an email and a limit per address does not bound the total.
    Invite sign-ups are counted per code instead.
    """
    _enforce_signup_limit("signup_total", 100)


def enforce_signup_org_rate_limit(org_id: int) -> None:
    """
    FORK (kuploy-cloud#1476): uninvited sign-ups per organization per hour.

    The instance total above bounds the whole machine, which is not the same
    protection: strangers signing up to one organization spend the allowance
    another organization's own learners need. This bounds each one separately,
    and the total still bounds the sum, so neither replaces the other.

    An invited learner never reaches here — see the call site.
    """
    _enforce_signup_limit(f"signup_org:{org_id}", signup_org_hourly_cap())


def enforce_invite_signup_rate_limit(org_id: int, invite_code: str) -> None:
    """
    FORK (kuploy): 100 sign-ups per hour per invite code. A code can be used many
    times, and strangers must not use up an invited learner's allowance.
    """
    _enforce_signup_limit(f"signup_invite:{org_id}:{invite_code}", 100)


def check_invite_lookup_rate_limit(request: Request, org_id: int) -> Tuple[bool, int]:
    """
    FORK (kuploy-cloud#1476): invite-code lookups per IP+org per hour.

    `GET /orgs/{org_id}/invites/code/{code}` answers 200 for a real code and
    404 for a fake one, and it is open to a signed-out caller: `rbac_check`
    returns True for every "read" (services/orgs/orgs.py), so the route's
    documented 403 is unreachable. Without a ceiling an 8-character code is
    enumerable from one address.

    Shares `signup_org_hourly_cap()` deliberately. Learners behind one proxy
    share an address, so a class opening the same invite link spends this
    together — the operator who raises the intake cap raises the lookups it
    takes to use it, in one setting, rather than finding a second one later.
    """
    ip = get_client_ip(request)
    is_allowed, _count, retry_after = check_rate_limit(
        key=f"invite_lookup:{org_id}:{ip}",
        max_attempts=signup_org_hourly_cap(),
        window_seconds=60 * 60,
    )
    return is_allowed, retry_after


def _enforce_signup_limit(key: str, max_attempts: int) -> None:
    is_allowed, _count, _retry_after = check_rate_limit(
        key=key,
        max_attempts=max_attempts,
        window_seconds=60 * 60  # 1 hour
    )
    if not is_allowed:
        # The real remaining time is dropped on purpose rather than plumbed
        # through to the response: see `raise_signup_throttled`.
        raise_signup_throttled()


def check_verification_resend_rate_limit(email: str) -> Tuple[bool, int]:
    """
    Check verification email resend rate limit: 5 attempts per 5 minutes per email.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"verify_resend:{email.lower()}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=5,
        window_seconds=5 * 60  # 5 minutes
    )

    return is_allowed, retry_after


def check_refresh_rate_limit(request: Request) -> Tuple[bool, int]:
    """
    Check token refresh rate limit: 60 attempts per minute per IP.
    This prevents brute-force attacks on the refresh endpoint.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    ip = get_client_ip(request)
    key = f"refresh:{ip}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=60,
        window_seconds=60  # 1 minute
    )

    return is_allowed, retry_after


def check_api_token_rate_limit(request: Request) -> Tuple[bool, int]:
    """
    Check API token creation/regeneration rate limit: 10 per hour per IP.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    ip = get_client_ip(request)
    key = f"api_token:{ip}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=10,
        window_seconds=60 * 60  # 1 hour
    )

    return is_allowed, retry_after


def check_password_reset_rate_limit(email: str) -> Tuple[bool, int]:
    """
    Check password reset verification rate limit: 5 attempts per 5 minutes per email.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"password_reset:{email.lower()}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=5,
        window_seconds=5 * 60  # 5 minutes
    )

    return is_allowed, retry_after


def check_webhook_mutation_rate_limit(
    org_id: int,
    action: str = "create",
) -> Tuple[bool, int]:
    """
    Rate limit webhook endpoint creation/update/test at 20/hour per org.
    Webhook endpoints are a fan-out primitive, so without a ceiling a
    compromised admin can create hundreds and use ``/test`` as an outbound
    bandwidth amplifier.
    """
    key = f"webhook_{action}:{org_id}"
    is_allowed, _count, retry_after = check_rate_limit(
        key=key,
        max_attempts=20,
        window_seconds=60 * 60,  # 1 hour
    )
    return is_allowed, retry_after


def check_invite_acceptance_rate_limit(request: Request, org_id: int) -> Tuple[bool, int]:
    """
    Rate limit invite-code acceptance at 20 attempts / 15 minutes per IP+org.
    Deters brute-force against 8-char alphanumeric invite codes.
    """
    ip = get_client_ip(request)
    key = f"invite_accept:{org_id}:{ip}"
    is_allowed, _count, retry_after = check_rate_limit(
        key=key,
        max_attempts=20,
        window_seconds=15 * 60,
    )
    return is_allowed, retry_after


def check_search_rate_limit(user_id: int) -> Tuple[bool, int]:
    """
    Rate limit search queries at 60/min per authenticated user. Search hits
    full-text indexes and scales poorly under sustained load from one session.
    """
    key = f"search:{user_id}"
    is_allowed, _count, retry_after = check_rate_limit(
        key=key,
        max_attempts=60,
        window_seconds=60,
    )
    return is_allowed, retry_after


def check_admin_user_provision_rate_limit(api_token_id: int) -> Tuple[bool, int]:
    """
    Rate limit admin-API user provisioning at 30/min per API token.

    Provisioning creates DB rows, increments member usage (billing-relevant),
    and fires webhooks/analytics. Without a cap, a leaked or buggy integration
    can fan out resource creation and exhaust limits for the org.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"admin_user_provision:{api_token_id}"
    is_allowed, _count, retry_after = check_rate_limit(
        key=key,
        max_attempts=30,
        window_seconds=60,
    )
    return is_allowed, retry_after


def check_admin_user_lookup_rate_limit(api_token_id: int) -> Tuple[bool, int]:
    """
    Rate limit admin-API user lookups by email at 60/min per API token.

    The endpoint returns 404 for "not in org" and 200 for "in org", which is
    useful to legitimate integrations but also a bulk-enumeration oracle if
    a token leaks. The cap limits blast radius.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"admin_user_lookup:{api_token_id}"
    is_allowed, _count, retry_after = check_rate_limit(
        key=key,
        max_attempts=60,
        window_seconds=60,  # 60/min per token
    )
    return is_allowed, retry_after


def check_email_verification_rate_limit(email: str) -> Tuple[bool, int]:
    """
    Check email verification rate limit: 5 attempts per 5 minutes per email.

    Returns:
        Tuple of (is_allowed, retry_after_seconds)
    """
    key = f"email_verify:{email.lower()}"

    is_allowed, count, retry_after = check_rate_limit(
        key=key,
        max_attempts=5,
        window_seconds=5 * 60  # 5 minutes
    )

    return is_allowed, retry_after


# AI endpoint rate-limit tunables. Exposed as module-level constants so tests
# can monkeypatch them without touching the bucket semantics.
AI_USER_MAX_REQUESTS_PER_MINUTE = 30
AI_ORG_MAX_REQUESTS_PER_MINUTE = 120
AI_RATE_LIMIT_WINDOW_SECONDS = 60


def check_ai_rate_limit(user_id: int, org_id: int) -> Tuple[bool, int]:
    """
    Per-user AND per-org sliding-window rate limit for AI endpoints.

    AI routes consume real model spend and provider capacity. Credits alone
    don't prevent a single authenticated user from saturating workers — they
    throttle spend, not concurrency. This guard enforces both a per-user
    ceiling (to stop a single actor from exhausting capacity) and a per-org
    ceiling (to protect multi-tenant fairness).

    Returns:
        Tuple of (is_allowed, retry_after_seconds). ``retry_after`` reflects
        whichever bucket denied the request, so the client's Retry-After
        header is always honoured.
    """
    user_allowed, _user_count, user_retry = check_rate_limit(
        key=f"ai:user:{user_id}",
        max_attempts=AI_USER_MAX_REQUESTS_PER_MINUTE,
        window_seconds=AI_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not user_allowed:
        return False, user_retry

    org_allowed, _org_count, org_retry = check_rate_limit(
        key=f"ai:org:{org_id}",
        max_attempts=AI_ORG_MAX_REQUESTS_PER_MINUTE,
        window_seconds=AI_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not org_allowed:
        return False, org_retry

    return True, AI_RATE_LIMIT_WINDOW_SECONDS


def enforce_ai_rate_limit(user_id: int, org_id: int) -> None:
    """
    Raise HTTP 429 with a Retry-After header if the per-user OR per-org AI
    rate limit is exceeded. Uses the existing rate-limit error envelope
    ({"code":"RATE_LIMITED","message":...,"retry_after":...}) so the
    frontend can reuse its existing 429 handler without any change.
    """
    is_allowed, retry_after = check_ai_rate_limit(user_id, org_id)
    if not is_allowed:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "RATE_LIMITED",
                "message": "Too many AI requests. Please slow down.",
                "retry_after": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )


def increment_rate_limit(key: str, window_seconds: int) -> None:
    """
    Increment a rate limit counter for tracking purposes.
    Used when we want to count an action without checking.
    """
    r = get_redis_connection()
    rate_limit_key = f"rate_limit:{key}"

    if r.exists(rate_limit_key):
        r.incr(rate_limit_key)
    else:
        r.setex(rate_limit_key, window_seconds, 1)
