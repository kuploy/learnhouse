"""
Sign in with the Kuploy instance that runs this Academy (kuploy-cloud#1443).

A trainee signs in once on the operator's own domain — gokagny.com — and
arrives here already authenticated. This module accepts that sign-in.

## This is a fork change, and it is shaped to survive an upstream merge

Everything that can live in a new file lives here, because upstream never
touches a file it does not have. `utils.py`'s `signWithGoogle` is NOT
refactored to share code with this, even though the two overlap: a shared
helper carved out of it would conflict on every upstream edit to Google
sign-in, which is the file's busiest function. Three small touch points
remain in upstream files, each one a few lines in an obvious place:

  * `ThirdPartyLogin` gains "kuploy" in its provider Literal and an optional
    `id_token`;
  * `/oauth` gains an `elif body.provider == "kuploy"` branch;
  * the org-invite gate gains the matching branch, so the invite is checked
    against the email the TOKEN carries rather than the one the body claims.

## What is verified, and the one claim better-auth does not send

The instance hands the Academy an OIDC id_token. better-auth signs it with
HS256 over the client secret the two sides share — not RS256 and no JWKS — so
verification needs no network call, only `LEARNHOUSE_KUPLOY_CLIENT_SECRET`.

`aud` must equal our client id. That is the confused-deputy check: without it
an id_token minted for a different client of the same instance could be
replayed here.

There is NO `iss` claim. better-auth's oidc-provider omits it unless the JWT
plugin is enabled, and the instance does not enable it, so `verify_iss` is
off. Requiring `iss` would refuse every real token. If a future better-auth
starts emitting one, turning the check on is a one-line change and the
constant below is where the expected value would go.

`email_verified` must be true. The instance only issues it for an address it
verified itself, and accepting an unverified one would let somebody who
signed up on the instance with a victim's address take over that victim's
Academy account. The string "true" is accepted as well as the boolean,
because that is the trap `signWithGoogle` documents having been caught by.
"""

import logging
import os
import random
from datetime import datetime, timezone
from typing import Optional

import jwt
from fastapi import HTTPException, Request
from jwt.exceptions import PyJWTError
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from config.config import get_learnhouse_config
from src.db.organization_config import OrganizationConfig
from src.db.organizations import Organization
from src.db.user_organizations import UserOrganization
from src.db.users import User, UserCreate, UserRead
from src.security.features_utils.usage import (
    check_limits_with_usage,
    increase_feature_usage,
)
from src.services.security.account_lockout import update_login_info
from src.services.security.rate_limiting import (
    enforce_signup_org_rate_limit,
    enforce_signup_total_rate_limit,
    get_client_ip,
)
from src.services.users.users import create_user, create_user_without_org

logger = logging.getLogger(__name__)

CLIENT_ID_ENV = "LEARNHOUSE_KUPLOY_CLIENT_ID"
CLIENT_SECRET_ENV = "LEARNHOUSE_KUPLOY_CLIENT_SECRET"
#: The instance's own origin, e.g. "https://gokagny.com". Used to build the
#: authorize and token URLs, and it is what an `iss` check would compare
#: against if better-auth ever starts sending one.
ISSUER_ENV = "LEARNHOUSE_KUPLOY_ISSUER"

#: What `signup_method` records for an account that first arrived this way.
SIGNUP_PROVIDER = "kuploy"

_ALGORITHM = "HS256"


def kuploy_sso_configured() -> bool:
    """True when this Academy has an instance to sign people in from."""
    return bool(os.environ.get(CLIENT_ID_ENV) and os.environ.get(CLIENT_SECRET_ENV))


def instance_is_the_sign_in() -> bool:
    """FORK (kuploy-learnhouse#29): the instance is wired up as the sign-in."""
    return bool(kuploy_sso_configured() and os.environ.get(ISSUER_ENV))


#: FORK (kuploy-learnhouse#58): which door a session came through, stamped into
#: the access and refresh tokens as `amr`. It exists because `/auth/refresh`
#: has to re-ask the Academy-password rule — otherwise an operator turns
#: passwords off, the login form goes away, and every tab already open keeps
#: renewing itself for up to the refresh token's 30 days (reviews 6142673946
#: and 6142680253, both measured it). Before this, `/login` and `/oauth` minted
#: the identical `{"sub": email}` payload, so the refresh route could not tell
#: a password session from an instance-SSO one.
AMR_PASSWORD = "password"
AMR_SSO = "sso"
AMR_MAGIC_LINK = "magic_link"

#: The doors the Academy-password switch must never close. Turning passwords off
#: is meant to push everyone through instance SSO, so refusing to renew an SSO
#: session would log out exactly the people the switch is for. A magic link is
#: issued by an operator deliberately, one account at a time, and is not a
#: password either.
AMR_NOT_A_PASSWORD = frozenset({AMR_SSO, AMR_MAGIC_LINK})

#: FORK (kuploy-learnhouse#58): the key under an org config's `members`
#: section. The section itself is named per config version, as `join_open_org`
#: reads `signup_mode`.
ALLOW_PASSWORDS_KEY = "allow_academy_passwords"


def is_install_admin(user) -> bool:
    """
    FORK (kuploy-learnhouse#58): the one account that keeps its password.

    It is the way back into the Academy if the instance sign-in breaks, which
    is the whole reason the exemption exists. Shared by password sign-in and
    password reset, so the two cannot drift apart on who is exempt.
    """
    return bool(user and user.username == "admin" and getattr(user, "is_superadmin", False))


async def org_allows_academy_passwords(org_id: int | None, db_session: AsyncSession) -> bool:
    """
    FORK (kuploy-learnhouse#58): whether this org still accepts a password.

    True on an Academy with no instance sign-in wired up, where a password is
    all there is. Otherwise the org's own switch decides, and it is off by
    default -- so an org with no config row at all refuses, which is the same
    answer a row carrying the default gives.
    """
    if not instance_is_the_sign_in():
        return True
    if org_id is None:
        return False
    org_config = (
        await db_session.execute(
            select(OrganizationConfig).where(OrganizationConfig.org_id == org_id)
        )
    ).scalars().first()
    if org_config is None:
        return False
    config = org_config.config or {}
    # Read as `join_open_org` reads `signup_mode`: the section is named for the
    # config version, and a v1 row that was migrated carries the key across.
    section = (
        "admin_toggles"
        if config.get("config_version", "1.0").startswith("2")
        else "features"
    )
    return bool(config.get(section, {}).get("members", {}).get(ALLOW_PASSWORDS_KEY, False))


async def may_use_academy_password(user, db_session: AsyncSession) -> bool:
    """
    FORK (kuploy-learnhouse#58): whether this account may use its password, to
    sign in or to reset. ONE rule for both, so neither door outlives the other.

    EVERY ORGANIZATION THE ACCOUNT BELONGS TO HAS TO ALLOW IT. The switch says
    the instance is the only door into that org's courses, and neither a
    password session nor a reset code is scoped to one org -- so one org
    saying no is enough. An account in no organization at all is refused for
    the same reason a missing config row is: off is the default.

    It asks the account's memberships rather than taking an org id because
    `/login` and the platform-level reset are handed no org at all. The org
    the reset endpoints do carry picks the email's branding, not this answer:
    refusing there as well is what stops a code being sent for a password that
    sign-in would not accept anyway.

    An unknown email is refused, and the caller answers it the same way it
    answers a refusal, so neither says whether the address exists.
    """
    if not instance_is_the_sign_in():
        return True
    if is_install_admin(user):
        return True
    if user is None:
        return False
    org_ids = list(
        (
            await db_session.execute(
                select(UserOrganization.org_id).where(UserOrganization.user_id == user.id)
            )
        ).scalars().all()
    )
    if not org_ids:
        return False
    for org_id in org_ids:
        if not await org_allows_academy_passwords(org_id, db_session):
            return False
    return True


def decode_kuploy_id_token(id_token: str) -> dict:
    """
    Verify the instance's id_token and return its claims.

    Raises 401 on anything that is not a token this Academy can trust: a bad
    signature, an expired token, a different audience, or an address the
    instance did not verify.
    """
    client_id = os.environ.get(CLIENT_ID_ENV)
    client_secret = os.environ.get(CLIENT_SECRET_ENV)
    if not client_id or not client_secret:
        # A misconfigured Academy refuses rather than letting a token through
        # unverified. Configuration is the operator's, so it is a 503.
        logger.error(
            "Kuploy SSO was attempted but %s / %s are not set", CLIENT_ID_ENV, CLIENT_SECRET_ENV
        )
        raise HTTPException(
            status_code=503,
            detail="Sign-in with this site's account is not configured",
        )

    try:
        claims = jwt.decode(
            id_token,
            client_secret,
            algorithms=[_ALGORITHM],
            audience=client_id,
            # No `iss` to check — see the module docstring.
            options={"verify_iss": False, "require": ["aud", "exp", "sub"]},
        )
    except PyJWTError as error:
        # Do not echo the token or the decoder's message: it distinguishes a
        # wrong signature from a wrong audience, which is a probing oracle.
        logger.warning("Kuploy id_token rejected: %s", type(error).__name__)
        raise HTTPException(status_code=401, detail="Sign-in could not be verified")

    email = claims.get("email")
    verified = claims.get("email_verified")
    if isinstance(verified, str):
        email_is_verified = verified.strip().lower() == "true"
    else:
        email_is_verified = verified is True

    if not email or not email_is_verified:
        raise HTTPException(
            status_code=401,
            detail="This site did not return a verified email for the account",
        )

    return claims


def kuploy_verified_email(id_token: str) -> str:
    """
    The one address this sign-in is allowed to own, lower-cased.

    The org-invite gate in `/oauth` calls this so that the invite is checked
    against the email the token carries. Checking `body.email` there would let
    somebody present their own token while naming a victim's invited address,
    and get their own account into an org nobody invited them to.
    """
    return str(decode_kuploy_id_token(id_token)["email"]).strip().lower()


async def signWithKuploy(
    request: Request,
    id_token: str,
    org_id: Optional[int] = None,
    current_user=None,
    db_session: AsyncSession = None,  # type: ignore[assignment]
    requested_org_id: int | None = None,
):
    """
    Sign in, or sign up, the person this id_token belongs to.

    Mirrors `signWithGoogle` deliberately, including matching an existing
    account case-insensitively: local sign-ups store the address exactly as
    typed, so an exact compare against a lower-cased one would create a
    silent duplicate account.
    """
    claims = decode_kuploy_id_token(id_token)
    user_email = str(claims["email"]).strip().lower()

    user = (
        await db_session.execute(select(User).where(func.lower(User.email) == user_email))
    ).scalars().first()

    if not user:
        given_name = claims.get("given_name") or ""
        family_name = claims.get("family_name") or ""
        picture = claims.get("picture") or ""

        # better-auth stores one `name`, so split it only when the instance
        # did not send the parts.
        if not given_name and not family_name and claims.get("name"):
            parts = str(claims["name"]).split(None, 1)
            given_name = parts[0]
            family_name = parts[1] if len(parts) > 1 else ""

        username_parts = [part for part in (given_name, family_name) if part]
        if not username_parts and "@" in user_email:
            prefix = user_email.split("@")[0]
            if prefix:
                username_parts.append(prefix)
        if not username_parts:
            username_parts.append("user")

        # A wide random suffix, for the reason signWithGoogle records: a
        # narrow one collides on common names, and the collision surfaces as
        # "already in use" on the generated username, locking out an account
        # that is otherwise new.
        username = "".join(username_parts) + str(random.randint(100000, 999999))

        user_object = UserCreate(
            email=user_email,
            username=username,
            password="",
            first_name=given_name,
            last_name=family_name,
            avatar_image=picture,
        )

        if org_id is not None:
            return await create_user(
                request,
                db_session,
                current_user,
                user_object,
                org_id,
                is_oauth=True,
                signup_provider=SIGNUP_PROVIDER,
            )
        # FORK (kuploy-cloud#1476): the UNINVITED sign-up is capped here.
        #
        # This is the one open intake on an Academy wired to a Kuploy instance
        # as its sign-in: `_refuse_password_signup()` 403s the password route
        # (`routers/users.py:181`), and an address with no pending invite
        # arrives with `org_id = None` (`routers/auth.py:574`), so it misses
        # every cap inside `create_user`. `join_open_org` below then makes the
        # account a member and `users/users.py:398` sends the welcome email —
        # "many Academy accounts, each sending an email from our domain",
        # which is the issue verbatim.
        #
        # BEFORE the account exists, not after, because the email goes out
        # inside `create_user_without_org` and a cap that fires afterwards has
        # already let the thing it bounds happen.
        #
        # ON THE ORG THE JOIN WILL RESOLVE TO, by the same helper the join
        # uses, so the account is counted against the organization it is about
        # to land in rather than the id the browser happened to send. Where no
        # org resolves there is nothing to count against, so the instance
        # total stands in: a bound rather than a hole.
        #
        # IT FAILS CLOSED, AND THAT IS A CHOICE (review of PR 79 at
        # `89281a538`, finding 1). An outage still refuses the sign-up rather
        # than letting it through: a flood that arrives while Redis is down is
        # the thing #1476 exists to stop, and on these Academies SSO is the
        # only way in. Two steps earlier the same request fails the other way
        # on the invite gate, catching the same error and degrading to "no
        # invite found" (the `except Exception` around the invite lookup in
        # `third_party_login`, `routers/auth.py`), and that difference is
        # deliberate — a gate that cannot be read may be skipped, a cap that
        # cannot be counted may not.
        #
        # The SHAPE of the refusal was wrong and is now fixed for every caller
        # at once: `check_rate_limit` catches `RedisError` and raises a 503
        # with `Retry-After` instead of letting a connection error out as a
        # blank 500 (kuploy-cloud#1509).
        signup_org_id = await resolve_signup_org_id(requested_org_id, db_session)
        if signup_org_id is not None:
            enforce_signup_org_rate_limit(signup_org_id)
        else:
            enforce_signup_total_rate_limit()

        created = await create_user_without_org(
            request,
            db_session,
            current_user,
            user_object,
            is_oauth=True,
            signup_provider=SIGNUP_PROVIDER,
        )
        # New accounts only: someone an admin removed must not be put back by
        # signing in again.
        await join_open_org(created.id, requested_org_id, db_session)
        return created

    needs_update = False
    if not user.email_verified:
        # The instance verified it, which is the whole premise of this flow.
        user.email_verified = True
        user.email_verified_at = datetime.now(timezone.utc).isoformat()
        needs_update = True
    if not user.signup_method:
        user.signup_method = SIGNUP_PROVIDER
        needs_update = True
    if needs_update:
        db_session.add(user)
        await db_session.commit()
        await db_session.refresh(user)

    # An existing account accepting an org invite must still join the org.
    # The router validated `org_id` against a pending invite for the address
    # the token carries before we got here.
    if org_id is not None and user.id is not None:
        from src.db.user_organizations import UserOrganization
        from src.security.features_utils.usage import (
            check_limits_with_usage,
            increase_feature_usage,
        )

        existing_membership = (
            await db_session.execute(
                select(UserOrganization).where(
                    (UserOrganization.user_id == user.id)
                    & (UserOrganization.org_id == org_id)
                )
            )
        ).scalars().first()

        if not existing_membership:
            await check_limits_with_usage("members", org_id, db_session)
            user_organization = UserOrganization(
                user_id=user.id,
                org_id=org_id,
                role_id=4,
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
            db_session.add(user_organization)
            await db_session.commit()
            await db_session.refresh(user_organization)
            await increase_feature_usage("members", org_id, db_session)

    client_ip = get_client_ip(request)
    await update_login_info(user, client_ip, db_session)

    return UserRead.model_validate(user)


async def resolve_signup_org_id(
    requested_org_id: Optional[int], db_session: AsyncSession
) -> Optional[int]:
    """
    Which organization a fresh third-party account belongs to.

    Shared by both sign-in providers (kuploy-cloud#1508). It lost its leading
    underscore when `signWithGoogle` began calling it: a name private to this
    module would have been a lie, and the question it answers — which tenant
    does a fresh account land in — is not Kuploy's alone.

    ON GOOGLE THERE IS NO JOIN AT ALL. `signWithGoogle` never calls
    `join_open_org`, so a Google account with no org stays a guest. What this
    function answers there is only "whose intake is this", which is what the
    cap needs and all the cap needs.

    Pulled out of `join_open_org` (kuploy-cloud#1476) so the sign-up cap and
    the join agree on WHICH ORG ID, and on nothing more than that. The cap has
    to be charged before the account exists and the join happens after it, so
    the two cannot share one lookup — they share this function instead, and a
    change to the rule moves both.

    It does NOT say a join will happen (review of PR 79 at `9d62733b1`).
    `join_open_org` returns after this call when the org has no config row and
    when its `signup_mode` is not "open", and it also swallows the 403
    `check_limits_with_usage` raises when a free-plan tenant is already at its
    member limit. So a stranger reaching an invite-only or a full tenant is
    counted against that tenant's hour and then joins nothing. The bucket it
    fills gates only arrivals that were never going to join, which is why this
    is written down rather than fixed here: refusing them earlier needs the
    join's own gates read before the account exists, and that is a wider
    change than #1476.

    A single-tenancy instance has one org and picks it the way /instance/info
    does, because the id the browser sends rides on a cookie that can fail to
    arrive.
    """
    org_id = requested_org_id
    if get_learnhouse_config().hosting_config.tenancy == "single":
        # Same choice as /instance/info: slug "default", else the oldest.
        default_org = (
            await db_session.execute(
                select(Organization).where(Organization.slug == "default")
            )
        ).scalars().first() or (
            await db_session.execute(
                select(Organization).order_by(Organization.id).limit(1)
            )
        ).scalars().first()
        org_id = default_org.id if default_org else None
    return org_id


async def join_open_org(
    user_id: int, requested_org_id: int | None, db_session: AsyncSession
) -> None:
    """
    Make a newly created account a member, if the org is open to anyone.

    Without this they land as a guest and are asked to join a second time.
    A single-tenancy instance has one org, so it is chosen here: the org id
    the browser sends depends on a cookie that can fail to arrive. Invite-only
    orgs are left alone. This never raises, because the account already
    exists and a failed join only leaves the "join" button in place.
    """
    try:
        org_id = await resolve_signup_org_id(requested_org_id, db_session)
        if org_id is None:
            return

        org_config = (
            await db_session.execute(
                select(OrganizationConfig).where(OrganizationConfig.org_id == org_id)
            )
        ).scalars().first()
        if org_config is None:
            return
        # Read as get_org_join_mechanism does; that one needs an RBAC context.
        config = org_config.config or {}
        section = (
            "admin_toggles"
            if config.get("config_version", "1.0").startswith("2")
            else "features"
        )
        if config.get(section, {}).get("members", {}).get("signup_mode", "open") != "open":
            return

        await check_limits_with_usage("members", org_id, db_session)
        db_session.add(
            UserOrganization(
                user_id=user_id,
                org_id=org_id,
                role_id=4,
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db_session.commit()
        await increase_feature_usage("members", org_id, db_session)
    except Exception:
        logger.warning("Could not add user %s to the organization", user_id, exc_info=True)
        await db_session.rollback()


async def may_renew_session(
    amr: str | None, user, db_session: AsyncSession
) -> bool:
    """FORK (kuploy-learnhouse#58): may `/auth/refresh` mint a new pair?

    A session that did not come through a password is renewed whatever the
    switch says. A password session is renewed only while the switch still
    allows the account a password, which bounds an operator's "turn passwords
    off" to the access token's 8 hours instead of the refresh token's 30 days.

    AN UNMARKED TOKEN IS TREATED AS A PASSWORD SESSION, so every token minted
    before this shipped stops renewing the first time an org has the switch
    off. That is the deliberate choice: the other way round, the switch does
    nothing at all for a month for anyone already signed in. The cost is that
    an SSO user in such an org signs in once more -- and signing in again is a
    click on the instance button, no password involved.

    "EVERY TOKEN MINTED BEFORE THIS SHIPPED" IS THE WHOLE OF IT, and it only
    stays true while every mint stamps. A refresh token comes from exactly
    five places, and all five now carry an `amr`: `/login`, `/oauth`, this
    route's own rotation, the admin magic-link consume
    (`services/admin/admin.py`), and `/verify-email`'s auto sign-in. Add a
    sixth without a stamp and its sessions silently become password ones.
    Every one of the five is pinned, in three places, not one:
    `TestTheMintsCarryTheMarker` has `/oauth`, `/login` and the magic link;
    `TestVerifyEmailIsAPasswordDoorToo` has `/verify-email`; and
    `TestRefreshStopsRenewingAPasswordSession` has the rotation's carry
    forward. Count only the first class and the roster looks stale (review
    6143010742 caught the sentence pointing at one of the three). The `amr`-less
    access token in `issue_user_token` is not one of them: it mints no refresh
    token, so it never reaches this function (review 6142845795 walked the
    roster, review 6142860910 found `/verify-email`).
    """
    if amr in AMR_NOT_A_PASSWORD:
        return True
    return await may_use_academy_password(user, db_session)

