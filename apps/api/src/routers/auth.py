from datetime import timedelta, datetime, timezone
from typing import Literal, Optional
from fastapi import Depends, APIRouter, HTTPException, Response, status, Request, Form
from pydantic import BaseModel, EmailStr, model_validator
from sqlmodel import select
from src.db.users import AnonymousUser, User, UserRead
from sqlmodel.ext.asyncio.session import AsyncSession
from src.core.events.database import get_db_session
from config.config import get_learnhouse_config
from src.core.deployment_mode import get_deployment_mode
from src.security.auth import (
    authenticate_user,
    get_current_user,
    create_access_token,
    create_refresh_token,
    decode_jwt,
    decode_refresh_token,
    extract_jwt_from_request,
    revoke_user_sessions_before,
    _is_token_revoked_for_user,
    _mark_refresh_jti_used,
    JWT_ACCESS_TOKEN_EXPIRES,
    JWT_REFRESH_TOKEN_EXPIRES,
    JWT_REFRESH_COOKIE_NAME,
    JWT_COOKIE_NAME,
)
from src.services.users.users import security_get_user
from src.services.auth.utils import signWithGoogle, get_google_user_info
# FORK (kuploy-cloud#1443): this instance as its own sign-in provider.
from src.services.auth.kuploy import (
    AMR_PASSWORD,
    AMR_SSO,
    kuploy_verified_email,
    may_renew_session,
    may_use_academy_password,
    signWithKuploy,
)
from src.services.dev.dev import isDevModeEnabled
from src.services.security.rate_limiting import (
    check_login_rate_limit,
    check_refresh_rate_limit,
    check_email_verification_rate_limit,
    get_client_ip,
)
from src.services.security.account_lockout import (
    check_account_locked,
    record_failed_login,
    reset_failed_attempts,
    update_login_info,
    format_lockout_message,
)
from src.services.users.email_verification import (
    verify_email_token,
    resend_verification_email,
)


def get_token_expiry_ms() -> Optional[int]:
    """Get the token expiry timestamp in milliseconds for frontend use."""
    if isDevModeEnabled() or JWT_ACCESS_TOKEN_EXPIRES is None:
        return None  # No expiry in dev mode
    expiry_time = datetime.now(timezone.utc) + JWT_ACCESS_TOKEN_EXPIRES
    return int(expiry_time.timestamp() * 1000)


router = APIRouter()


def get_cookie_domain_for_request(request: Request) -> str | None:
    """
    Determine the appropriate cookie domain based on the tenancy mode.

    - tenancy == "single": always returns None. Cookies are host-only on
      whatever Host the request arrived with — same code path serves
      localhost dev and self-hosted VPS deployments on any domain.
    - tenancy == "multi":
        - request from a subdomain of LEARNHOUSE_DOMAIN → configured cookie
          domain (e.g. ".learnhouse.io") so subdomains share the session.
        - request from a custom (per-org) domain or unknown host → None
          (host-only cookie).
    """
    config = get_learnhouse_config()
    tenancy = config.hosting_config.tenancy

    if tenancy == "single":
        return None

    origin = request.headers.get("origin", "")
    referer = request.headers.get("referer", "")
    host = request.headers.get("host", "")

    config_domain = config.hosting_config.domain
    config_cookie_domain = config.hosting_config.cookie_config.domain

    check_value = origin or referer or host
    if not check_value:
        return config_cookie_domain

    # Strip protocol, path, and port for hostname comparison.
    check_value = check_value.replace("https://", "").replace("http://", "")
    check_value = check_value.split("/")[0].split(":")[0]

    # In multi mode, localhost should not appear in practice (would indicate
    # misconfig). Treat it as host-only as a safety net.
    if "localhost" in check_value or "127.0.0.1" in check_value:
        return None

    is_subdomain = (
        check_value.endswith(f".{config_domain}")
        or check_value == config_domain
    )

    if is_subdomain:
        return config_cookie_domain

    # Custom (per-org) domain — host-only cookie.
    # TODO: add custom domain allowlist — query the CustomDomain table for
    # active/verified entries and raise HTTPException(400, "Invalid request
    # origin") when check_value does not match any of them. This requires
    # threading a db_session into this function (or a separate helper).
    return None


def is_request_secure(request: Request | None) -> bool:
    """
    Determine if the request is over HTTPS.
    Only trusts X-Forwarded-Proto when the direct connection is from a local proxy.
    """
    if not request:
        return not isDevModeEnabled()

    # Only trust proxy headers if connection comes from a local reverse proxy
    direct_ip = request.client.host if request.client else None
    trust_proxy = False
    if direct_ip:
        import ipaddress
        try:
            addr = ipaddress.ip_address(direct_ip)
            trust_proxy = addr.is_loopback or addr.is_private
        except ValueError:
            pass

    if trust_proxy:
        forwarded_proto = request.headers.get("x-forwarded-proto", "")
        if forwarded_proto.lower() == "https":
            return True
        if forwarded_proto.lower() == "http":
            return False

    # Check the URL scheme
    if request.url.scheme == "https":
        return True

    # Fall back to dev mode check
    return not isDevModeEnabled()


def set_auth_cookies(response: Response, access_token: str, refresh_token: str, request: Request = None):
    """Helper to set authentication cookies."""
    is_secure = is_request_secure(request)
    cookie_domain = get_cookie_domain_for_request(request) if request else None

    response.set_cookie(
        key=JWT_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        domain=cookie_domain,
        max_age=int(timedelta(hours=8).total_seconds()),
    )
    response.set_cookie(
        key=JWT_REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        domain=cookie_domain,
        max_age=int(timedelta(days=30).total_seconds()),
    )


def unset_auth_cookies(response: Response, request: Request = None):
    """Helper to unset authentication cookies."""
    cookie_domain = get_cookie_domain_for_request(request) if request else None

    response.delete_cookie(key=JWT_COOKIE_NAME, domain=cookie_domain)
    response.delete_cookie(key=JWT_REFRESH_COOKIE_NAME, domain=cookie_domain)


@router.get(
    "/refresh",
    summary="Refresh access token",
    description=(
        "Validate the refresh token (read from the `refresh_token` httpOnly cookie) "
        "and issue a new access token. Subject to IP-based rate limiting."
    ),
    responses={
        200: {"description": "New access token issued and set as cookie; body contains the token and its expiry."},
        401: {"description": "Refresh token is missing or invalid"},
        429: {"description": "Too many refresh attempts from this IP"},
    },
)
async def refresh(
    request: Request,
    response: Response,
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Validates the refresh token and issues a new access token + rotated refresh
    token. The refresh token is read from cookies.

    Applies the same ``password_changed_at`` and logout-revocation checks as
    ``get_current_user`` — a refresh must not outlive either. Rotates the
    refresh cookie on every call; the old token's ``jti`` is marked consumed
    in Redis, and replay is treated as theft (all sessions revoked).

    FORK (kuploy-learnhouse#58): a THIRD thing it must not outlive — the
    org's Academy-password switch. Unlike the other two, that one is a
    deliberate act by an operator, so it is the one whose effect someone
    watches for. A password session stops renewing here; an instance-SSO or
    magic-link session does not, which is why the token carries ``amr``.
    """
    # Rate limit refresh endpoint to prevent brute force attacks
    is_allowed, retry_after = check_refresh_rate_limit(request)
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMITED",
                "message": "Too many refresh attempts. Please try again later.",
                "retry_after": retry_after,
            },
        )

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    refresh_token = request.cookies.get(JWT_REFRESH_COOKIE_NAME)
    if not refresh_token:
        raise credentials_exception

    payload = decode_refresh_token(refresh_token)
    if not payload:
        raise credentials_exception

    email = payload.get("sub")
    if not email:
        raise credentials_exception

    user = await security_get_user(request, db_session, email=email)
    if user is None or user.id is None:
        raise credentials_exception

    # Enforce password-change cutover: tokens minted before the user's last
    # password change are stale.
    iat_raw = payload.get("iat")
    issued_at = None
    if iat_raw:
        try:
            issued_at = datetime.fromtimestamp(iat_raw, tz=timezone.utc)
        except (TypeError, ValueError, OSError):
            issued_at = None

    pca_raw = getattr(user, "password_changed_at", None)
    if isinstance(pca_raw, datetime) and issued_at is not None:
        pca = pca_raw if pca_raw.tzinfo else pca_raw.replace(tzinfo=timezone.utc)
        if issued_at < pca:
            raise credentials_exception

    if _is_token_revoked_for_user(user.id, issued_at):
        raise credentials_exception

    # FORK (kuploy-learnhouse#58): a password session stops renewing once the
    # org turns Academy passwords off. Without this the switch removes the
    # login form and nothing else: an open tab renews itself for up to the
    # refresh token's 30 days, so an operator shuts the door and watches people
    # keep walking through it. Asked BEFORE the jti is consumed, so a refused
    # renewal does not burn the token and get a legitimate user flagged as a
    # replay afterwards.
    if not await may_renew_session(payload.get("amr"), user, db_session):
        raise credentials_exception

    # One-time-use rotation with replay detection. Atomically mark this
    # refresh token's jti as consumed. The FIRST presentation succeeds; any
    # subsequent presentation of the SAME token (a replay) is treated as
    # theft — we revoke every session for the user and reject the request.
    # Without this, a stolen refresh token could be replayed indefinitely
    # for its entire 30-day lifetime with no detection.
    jti = payload.get("jti")
    if jti:
        first_use = _mark_refresh_jti_used(user.id, jti)
        if not first_use:
            # Replay of an already-consumed refresh token: revoke all sessions
            # so neither the legitimate user's nor the attacker's tokens work.
            revoke_user_sessions_before(user.id)
            raise credentials_exception

    # FORK (kuploy-learnhouse#58): carry `amr` forward. Dropping it here would
    # make every rotated token look unmarked, and one refresh later an SSO
    # session would be refused as if it were a password one.
    amr = payload.get("amr")
    new_access_token = create_access_token(
        data={"sub": email, **({"amr": amr} if amr else {})},
        expires_delta=JWT_ACCESS_TOKEN_EXPIRES,
    )
    new_refresh_token = create_refresh_token(
        data={"sub": email, **({"amr": amr} if amr else {})}
    )

    cookie_domain = get_cookie_domain_for_request(request)
    is_secure = is_request_secure(request)
    response.set_cookie(
        key=JWT_COOKIE_NAME,
        value=new_access_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        domain=cookie_domain,
        max_age=int(timedelta(hours=8).total_seconds()),
    )
    response.set_cookie(
        key=JWT_REFRESH_COOKIE_NAME,
        value=new_refresh_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        domain=cookie_domain,
        max_age=int(JWT_REFRESH_TOKEN_EXPIRES.total_seconds()),
    )
    # Return the rotated refresh token in the body so a Next.js route handler
    # acting as a proxy can mirror the rotation onto its own cookies. Without
    # this, browsers behind a proxy keep the OLD refresh token (now consumed
    # in Redis), and the next refresh call triggers replay detection → 401.
    return {
        "access_token": new_access_token,
        "refresh_token": new_refresh_token,
        "expiry": get_token_expiry_ms(),
    }


@router.post(
    "/login",
    summary="Log in with email and password",
    description=(
        "Authenticate a user with username (email) and password. On success, sets "
        "httpOnly access and refresh cookies and returns the user profile and tokens. "
        "Subject to IP-based rate limiting and account lockout after repeated failures. "
        "In SaaS mode, the account's email must be verified."
    ),
    responses={
        200: {"description": "Login successful; cookies set and body contains user + tokens."},
        401: {"description": "Incorrect email or password"},
        403: {"description": "Email not verified (SaaS mode)"},
        423: {"description": "Account is locked due to too many failed attempts"},
        429: {"description": "Too many login attempts from this IP"},
    },
)
async def login(
    request: Request,
    response: Response,
    username: str = Form(...),
    password: str = Form(...),
    db_session: AsyncSession = Depends(get_db_session),
):
    # Step 1: Check rate limit (IP-based)
    is_allowed, retry_after = check_login_rate_limit(request)
    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "RATE_LIMITED",
                "message": f"Too many login attempts. Please try again in {retry_after // 60} minutes.",
                "retry_after": retry_after,
            },
        )

    # Step 2: Authenticate. authenticate_user does its own user lookup and
    # runs a dummy Argon2 verify on the unknown-user path, so the two failure
    # modes take the same wall-clock time. Anything that only runs for known
    # users (lockout bookkeeping, verification gate) must happen AFTER this
    # call returns, otherwise an observable timing asymmetry leaks account
    # existence.
    user = await authenticate_user(
        request, username, password, db_session
    )

    if not user:
        # Unknown user OR wrong password — responses are indistinguishable.
        # The row lookup below runs behind that wall for lockout bookkeeping.
        user_record = (await db_session.execute(
            select(User).where(User.email == username)
        )).scalars().first()
        if user_record:
            await record_failed_login(
                user_record,
                db_session,
                ip_address=get_client_ip(request),
            )

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "INVALID_CREDENTIALS",
                "message": "Incorrect Email or password",
            },
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Password was correct. From here on, disclosing lockout/verification
    # state no longer enables enumeration since the caller has proven they
    # control the account.

    # Step 3: Enforce lockout from prior failed attempts.
    is_pre_locked, pre_lock_remaining = check_account_locked(user)
    if is_pre_locked and pre_lock_remaining:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail={
                "code": "ACCOUNT_LOCKED",
                "message": format_lockout_message(pre_lock_remaining),
                "retry_after": pre_lock_remaining,
            },
        )

    # Step 4: Check email verification (required for SaaS login only)
    if not user.email_verified and get_deployment_mode() == 'saas':
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "EMAIL_NOT_VERIFIED",
                "message": "Please verify your email address before logging in. Check your inbox for the verification email.",
                "email": user.email,
            },
        )

    # Step 4b: FORK (kuploy-learnhouse#58). The org's own switch decides
    # whether an Academy password still opens the door while a Kuploy instance
    # is the sign-in; off, the default, means the instance is the only way in.
    # The password was already proven correct, so a specific answer here
    # reveals nothing a stranger could use -- and a learner sent back to a
    # generic "wrong password" would try the same password again forever.
    if not await may_use_academy_password(user, db_session):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "PASSWORD_SIGN_IN_DISABLED",
                "message": (
                    "Sign in with this site's account. "
                    "Email and password are turned off here."
                ),
            },
        )

    # Step 5: Reset failed attempts and update login info
    await reset_failed_attempts(user, db_session)
    client_ip = get_client_ip(request)
    await update_login_info(user, client_ip, db_session)

    # Step 6: Issue tokens
    # FORK (kuploy-learnhouse#58): `amr` records WHICH DOOR this session came
    # through, because `refresh` has to re-ask the Academy-password rule and
    # cannot otherwise tell a password session from an instance-SSO one — both
    # used to mint the identical `{"sub": email}` payload. See AMR_PASSWORD.
    access_token = create_access_token(
        data={"sub": username, "amr": AMR_PASSWORD},
        expires_delta=JWT_ACCESS_TOKEN_EXPIRES
    )
    refresh_token = create_refresh_token(
        data={"sub": username, "amr": AMR_PASSWORD}
    )

    set_auth_cookies(response, access_token, refresh_token, request)

    user = UserRead.model_validate(user)

    result = {
        "user": user,
        "tokens": {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expiry": get_token_expiry_ms(),
        },
    }
    return result


class ThirdPartyLogin(BaseModel):
    # FORK (kuploy-cloud#1443): optional, because a Kuploy instance's caller
    # has no email to send — the id_token carries the only address this
    # sign-in may own, and the browser cannot verify it. Google's path still
    # requires it; see the validator.
    email: Optional[EmailStr] = None
    # FORK (kuploy-cloud#1443): "kuploy" is the Kuploy instance that runs this
    # Academy acting as its own sign-in. See src/services/auth/kuploy.py.
    provider: Literal["google", "kuploy"]
    # Google sends an access token; a Kuploy instance sends an OIDC id_token.
    # Optional so neither provider has to carry the other's field.
    access_token: Optional[str] = None
    id_token: Optional[str] = None

    @model_validator(mode="after")
    def _require_the_provider_s_credential(self) -> "ThirdPartyLogin":
        # Making these optional must not let a Google request through without
        # them: `get_google_user_info(None)` would call Google with the header
        # "Bearer None", and signWithGoogle takes `email` as an argument.
        # Each provider is held to exactly the fields it used to carry.
        if self.provider == "google":
            if not self.access_token:
                raise ValueError("access_token is required for provider 'google'")
            if not self.email:
                raise ValueError("email is required for provider 'google'")
        if self.provider == "kuploy" and not self.id_token:
            raise ValueError("id_token is required for provider 'kuploy'")
        return self


@router.post(
    "/oauth",
    summary="Log in via third-party provider",
    description=(
        "Sign in or sign up using a third-party OAuth provider: Google, or the "
        "Kuploy instance that runs this Academy. "
        "On success, sets httpOnly access and refresh cookies and returns the user "
        "profile and tokens."
    ),
    responses={
        200: {"description": "OAuth login successful; cookies set and body contains user + tokens."},
        401: {"description": "Third-party authentication failed"},
    },
)
async def third_party_login(
    request: Request,
    response: Response,
    body: ThirdPartyLogin,
    org_id: Optional[int] = None,
    current_user: AnonymousUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
):
    import logging
    import redis as _redis
    _logger = logging.getLogger(__name__)

    # FORK (kuploy-learnhouse#36): kept because the invite gate may clear org_id.
    requested_org_id = org_id

    # Validate org_id before passing it downstream: verify the org exists and
    # that a pending invite exists for this email in that org.  If the org does
    # not exist we reject the request. If the org exists but no invite is found
    # we log a warning and clear org_id so the user is created without an org
    # association (prevents unauthorized org membership via OAuth).
    if org_id is not None:
        from src.db.organizations import Organization
        org_record = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalars().first()

        if not org_record:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid org_id",
            )

        # SECURITY: resolve the identity from the Google-verified email, NOT
        # from the attacker-controlled body.email. signWithGoogle keys the
        # account on the Google-returned email but honors org_id to grant
        # membership. If the invite gate trusted body.email, an attacker could
        # supply a victim's invited address (passing the gate) while
        # authenticating with their own Google token, and get their own account
        # joined to an org they were never invited to. The invite must be
        # checked against the same email that will own the account.
        if body.provider == "google":
            _google_user = await get_google_user_info(body.access_token)
            _verified_email = _google_user.get("email")
            if not _verified_email or not _google_user.get("email_verified"):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Google did not return a verified email for this account",
                )
            _invite_email = _verified_email.strip().lower()
        elif body.provider == "kuploy":
            # FORK (kuploy-cloud#1443): the same rule as Google's above, and
            # for the same reason. The invite must be checked against the
            # address the TOKEN carries, not the one the body claims —
            # otherwise someone presents their own instance token while
            # naming a victim's invited address, and lands in an org nobody
            # invited them to. `kuploy_verified_email` raises 401 on a token
            # this Academy cannot verify.
            _invite_email = kuploy_verified_email(body.id_token or "")
        else:
            _invite_email = body.email

        # Check that a pending email invite exists for this address in the org
        _invite_found = False
        _r = None
        try:
            _lh_config = get_learnhouse_config()
            _redis_url = _lh_config.redis_config.redis_connection_string
            if _redis_url:
                _r = _redis.Redis.from_url(_redis_url)
                _invite_key = f"invited_user:{_invite_email}:org:{org_record.org_uuid}"
                _invite_found = bool(_r.get(_invite_key))
        except Exception as e:
            _logger.error("Redis unavailable for invite validation, org_id will be ignored: %s", e)
        finally:
            # Always release the Redis connection pool created by from_url;
            # otherwise every OAuth login leaks a connection pool/socket and
            # the API eventually exhausts file descriptors / Redis connections.
            if _r is not None:
                try:
                    _r.close()
                except Exception:
                    pass

        if not _invite_found:
            _logger.warning(
                "OAuth org_id=%s supplied for email=%s but no pending invite found; ignoring org_id",
                org_id,
                # FORK (kuploy-cloud#1443): the address actually checked, not
                # the one the body claimed — which a Kuploy request does not
                # send at all.
                _invite_email,
            )
            org_id = None

    user = None

    # Google
    if body.provider == "google":

        user = await signWithGoogle(
            request,
            body.access_token,
            body.email,
            org_id,
            current_user,
            db_session,
            # FORK (kuploy-cloud#1508): the same argument the Kuploy branch
            # below takes, for the same reason -- the sign-up cap needs the org
            # the browser asked for, which `org_id` no longer holds once the
            # invite gate above has cleared it.
            requested_org_id=requested_org_id,
        )
    # FORK (kuploy-cloud#1443): the Kuploy instance that runs this Academy.
    # `body.email` is not passed at all — the id_token's own verified `email`
    # claim owns the account. See src/services/auth/kuploy.py.
    elif body.provider == "kuploy":
        user = await signWithKuploy(
            request,
            body.id_token or "",
            org_id,
            current_user,
            db_session,
            requested_org_id=requested_org_id,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported provider",
        )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect Email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # FORK (kuploy-learnhouse#58): NOT a password session. The Academy-password
    # switch must never reach this door — turning passwords off is meant to
    # push everyone HERE, so refusing to renew these would log out the very
    # people the switch is for.
    access_token = create_access_token(
        data={"sub": user.email, "amr": AMR_SSO},
        expires_delta=JWT_ACCESS_TOKEN_EXPIRES
    )
    refresh_token = create_refresh_token(data={"sub": user.email, "amr": AMR_SSO})

    set_auth_cookies(response, access_token, refresh_token, request)

    user = UserRead.model_validate(user)

    result = {
        "user": user,
        "tokens": {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expiry": get_token_expiry_ms(),
        },
    }
    return result


@router.delete(
    "/logout",
    summary="Log out the current user",
    description=(
        "Log out the current user by clearing the access and refresh cookies. "
        "Because JWTs are stored in httpOnly cookies, the frontend cannot clear "
        "them directly — the backend must respond with cookie-clearing headers."
    ),
    responses={
        200: {"description": "Logout successful; auth cookies cleared."},
        401: {"description": "No authenticated session was found"},
    },
)
async def logout(
    request: Request,
    response: Response,
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Clear the auth cookies and revoke every JWT (access and refresh) that was
    issued for this user up to this moment. The revocation is enforced by
    ``get_current_user`` via a Redis blocklist, so stolen tokens cannot
    outlive logout simply by being replayed outside the browser.
    """
    token = extract_jwt_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Best-effort resolve the user to revoke every session they have across
    # devices (not just the one tied to this cookie).
    payload = decode_jwt(token)
    if payload and payload.get("sub"):
        try:
            user_record = await security_get_user(
                request, db_session, email=payload["sub"]
            )
            if user_record is not None and user_record.id is not None:
                revoke_user_sessions_before(user_record.id)
        except Exception:
            # Never block logout on a revocation-store hiccup; cookies are
            # still cleared below so the browser session ends.
            pass

    unset_auth_cookies(response, request)
    return {"msg": "Successfully logout"}


class VerifyEmailRequest(BaseModel):
    token: str
    user_uuid: str
    org_uuid: str
    email: Optional[EmailStr] = None


@router.post(
    "/verify-email",
    summary="Verify user email",
    description=(
        "Verify a user's email address using the token delivered via verification email. "
        "Rate limited to 5 attempts per 5 minutes per user_uuid."
    ),
    responses={
        200: {"description": "Email verified successfully."},
        429: {"description": "Too many verification attempts for this user"},
    },
)
async def api_verify_email(
    request: Request,
    response: Response,
    body: VerifyEmailRequest,
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Verify user email with token.

    On success the user is usually also signed in automatically: access/refresh
    cookies are set (same as ``/login``) and the tokens are returned in the body
    so a same-origin proxy can mirror them. This spares newly-verified users
    from re-entering their password right after confirming their email.

    FORK (kuploy-learnhouse#58): that auto sign-in is a PASSWORD DOOR, so it
    asks the Academy-password rule exactly as ``/login`` does. Without that,
    someone who registers with an email and a password and clicks the link in
    their own inbox read the courses for the access token's eight hours on an
    org whose switch is off, never touching the instance button -- and on an
    org with open sign-up that is anybody (review 6142845795 measured it).
    Email verification itself still happens; only the session is withheld, so
    the body comes back with ``tokens: None`` and no cookies are set.
    """
    # Rate limit: 5 attempts per 5 minutes. Key strictly on the stable
    # user_uuid (+ org_uuid) identity, NOT on the attacker-controllable
    # ``email`` field. ``email`` is not used by verify_email_token at all, so
    # keying on it let a caller bypass the limit entirely by rotating the
    # email value while brute-forcing tokens for a fixed user_uuid.
    is_allowed, retry_after = check_email_verification_rate_limit(
        f"{body.user_uuid}:{body.org_uuid}"
    )
    if not is_allowed:
        raise HTTPException(
            status_code=429,
            detail=f"Too many verification attempts. Please try again in {retry_after // 60} minutes.",
        )

    # On invalid/expired/mismatched tokens this raises (4xx) and no session is
    # issued — only a fresh, valid verification reaches the token-minting below.
    user, message = await verify_email_token(
        request=request,
        db_session=db_session,
        token=body.token,
        user_uuid=body.user_uuid,
        org_uuid=body.org_uuid,
    )

    # FORK (kuploy-learnhouse#58): the auto sign-in is the fourth password
    # door. Verification has already been recorded above -- the account is
    # verified either way -- and what the switch withholds is the free
    # session, so the caller is sent to the instance button like any other
    # password sign-in.
    #
    # THE BROWSER GETS NO COOKIE, BUT NOT BECAUSE `tokens` IS NULL. The web
    # proxy does `responseData.tokens || responseData`
    # (`apps/web/app/api/auth/[...path]/route.ts:210`), so a null `tokens`
    # falls through to the WHOLE BODY rather than short-circuiting. What stops
    # the cookie is that the body has no top-level `access_token`. Add one --
    # anything flat and token-shaped in this return -- and the proxy sets the
    # cookie from it and this gate leaks in silence. Corrected by review
    # 6143055118, which read the proxy instead of taking my word for it.
    if not await may_use_academy_password(user, db_session):
        return {
            "message": message,
            "user": UserRead.model_validate(user),
            "tokens": None,
        }

    # Auto sign-in: issue a session exactly like /login -- same `sub`, and the
    # same `amr` stamp, because this IS a password session and `refresh` has to
    # be able to tell (see AMR_PASSWORD in services/auth/kuploy.py).
    access_token = create_access_token(
        data={"sub": user.email, "amr": AMR_PASSWORD},
        expires_delta=JWT_ACCESS_TOKEN_EXPIRES,
    )
    refresh_token = create_refresh_token(
        data={"sub": user.email, "amr": AMR_PASSWORD}
    )
    set_auth_cookies(response, access_token, refresh_token, request)

    return {
        "message": message,
        "user": UserRead.model_validate(user),
        "tokens": {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expiry": get_token_expiry_ms(),
        },
    }


class ResendVerificationRequest(BaseModel):
    email: EmailStr
    org_id: Optional[int] = None


@router.post(
    "/resend-verification",
    summary="Resend verification email",
    description=(
        "Resend the email-verification email for a user. The underlying service "
        "enforces its own rate limiting and will return a generic response whether "
        "or not an account exists."
    ),
    responses={
        200: {"description": "Verification email dispatch requested."},
        429: {"description": "Too many verification email requests — rate limited"},
    },
)
async def api_resend_verification_email(
    request: Request,
    body: ResendVerificationRequest,
    db_session: AsyncSession = Depends(get_db_session),
):
    """
    Resend verification email (rate limited).
    """
    result = await resend_verification_email(
        request=request,
        db_session=db_session,
        email=body.email,
        org_id=body.org_id,
    )
    return {"message": result}
