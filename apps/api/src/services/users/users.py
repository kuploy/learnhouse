import json
import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4
from fastapi import HTTPException, Request, UploadFile, status
import redis
from sqlmodel import select, func
from sqlmodel.ext.asyncio.session import AsyncSession
from config.config import get_learnhouse_config
from src.security.features_utils.usage import (
    check_limits_with_usage,
    increase_feature_usage,
)
from src.core.deployment_mode import get_deployment_mode
from src.services.email.brand import get_email_brand
from src.services.users.usergroups import add_users_to_usergroup
from src.services.users.emails import (
    send_account_creation_email,
)
from src.services.orgs.invites import get_invite_code
from src.services.users.avatars import upload_avatar
from src.db.roles import Role, RoleRead
from src.security.rbac.rbac import (
    authorization_verify_based_on_roles_and_authorship,
    authorization_verify_if_user_is_anon,
)
from src.db.organization_config import OrganizationConfig
from src.db.organizations import Organization, OrganizationRead
from src.services.orgs.orgs import get_org_default_language
from src.db.users import (
    AnonymousUser,
    APITokenUser,
    InternalUser,
    PublicUser,
    SuperadminAPITokenUser,
    User,
    UserCreate,
    UserRead,
    UserReadPublic,
    UserRoleWithOrg,
    UserSession,
    UserUpdate,
    UserUpdatePassword,
)
from src.db.user_organizations import UserOrganization
from src.security.rbac.constants import ADMIN_ROLE_ID
from src.security.security import security_hash_password, security_verify_password
from src.services.security.password_validation import validate_password_complexity
from src.services.security.rate_limiting import (
    enforce_invite_signup_rate_limit,
    enforce_signup_org_rate_limit,
    enforce_signup_total_rate_limit,
)
from src.services.analytics.analytics import track
from src.services.analytics import events as analytics_events
from src.services.webhooks.dispatch import dispatch_webhooks


def _send_welcome_email(user: UserRead, lang: str = "en", brand=None) -> None:
    """The account already exists by now, so a failed send must not fail the sign-up."""
    try:
        send_account_creation_email(user=user, email=user.email, lang=lang, brand=brand)
    except Exception:
        logging.getLogger(__name__).warning(
            "Failed to send welcome email to %s", user.user_uuid, exc_info=True
        )


async def create_user(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_object: UserCreate,
    org_id: int,
    is_oauth: bool = False,
    signup_provider: str = "email",
    invite_code: str | None = None,
):
    # Validate password complexity (skip for OAuth users who have empty passwords)
    if user_object.password and not is_oauth:
        validation_result = validate_password_complexity(user_object.password)
        if not validation_result.is_valid:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "WEAK_PASSWORD",
                    "message": "Password does not meet security requirements",
                    "errors": validation_result.errors,
                    "requirements": validation_result.requirements,
                },
            )

    user = User.model_validate(user_object)

    # RBAC check
    await rbac_check(request, current_user, "create", "user_x", db_session)

    # Complete the user object
    user.user_uuid = f"user_{uuid4()}"
    user.password = security_hash_password(user_object.password) if user_object.password else ""

    # OAuth users and OSS mode get auto-verified email
    if is_oauth or get_deployment_mode() != 'saas':
        user.email_verified = True
        user.email_verified_at = datetime.now(timezone.utc).isoformat()
        user.signup_method = signup_provider if is_oauth else "email"
    else:
        user.email_verified = False
        user.email_verified_at = None
        user.signup_method = "email"

    user.creation_date = str(datetime.now())
    user.update_date = str(datetime.now())

    # Verifications

    # Check if Organization exists
    statement = select(Organization).where(Organization.id == org_id)
    result = (await db_session.execute(statement)).scalars().first()

    if not result:
        raise HTTPException(
            status_code=400,
            detail="Organization does not exist",
        )

    # Usage check
    await check_limits_with_usage("members", org_id, db_session)

    # SECURITY: single generic error for both email and username conflicts so
    # the endpoint cannot be used to probe which addresses or handles are
    # already registered (account enumeration).
    conflict = (await db_session.execute(
        select(User).where(
            (User.username == user.username) | (User.email == user.email)
        )
    )).scalars().first()

    if conflict:
        raise HTTPException(
            status_code=400,
            detail="Email or username is already in use",
        )

    # Exclude unset values; strip protected fields to prevent privilege escalation
    _PROTECTED_FIELDS = {"is_superadmin", "id", "user_uuid"}
    user_data = user.model_dump(exclude_unset=True)
    for key, value in user_data.items():
        if key not in _PROTECTED_FIELDS:
            setattr(user, key, value)

    # FORK (kuploy): counted here, after every refusal, so only a sign-up that is
    # about to create an account and send an email uses up a limit.
    if invite_code:
        enforce_invite_signup_rate_limit(org_id, invite_code)
    elif not is_oauth:
        # FORK (kuploy-cloud#1476): this organization first, then the instance.
        # They bound different things and neither replaces the other — per-org
        # stops strangers in one organization spending another's allowance,
        # per-instance stops many fresh organizations each spending their own
        # and sending the mail anyway. An invited learner takes the per-code
        # limit above and neither of these, because the cap exists to stop
        # strangers minting accounts, not to fail a tenant's own intake at
        # learner 31.
        #
        # WHY `is_oauth` IS EXEMPT HERE, and why round 2 was wrong to count it
        # (review of PR 79 at 69f16183d). An SSO sign-up only reaches THIS
        # function with an org id when the router found a pending invite for
        # that address: `routers/auth.py:574` sets `org_id = None` otherwise,
        # and `services/auth/kuploy.py:217` branches on exactly that. So an
        # `is_oauth` arrival here IS an invited learner, carrying no
        # `invite_code` of its own, and counting it refused a school's cohort
        # at 31 in an hour — the kuploy-learnhouse#45 lockout this exemption
        # exists to avoid.
        #
        # The UNINVITED SSO sign-up, which is the one open intake on such an
        # Academy, never comes here at all: it goes to
        # `create_user_without_org`, and it is capped in `signWithKuploy`
        # before the account exists, because the welcome email at :398 is the
        # pain itself.
        enforce_signup_org_rate_limit(org_id)
        enforce_signup_total_rate_limit()

    # Add user to database
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    # Link user and organization
    user_organization = UserOrganization(
        user_id=user.id if user.id else 0,
        org_id=org_id,
        role_id=4,
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )

    db_session.add(user_organization)
    await db_session.commit()
    await db_session.refresh(user_organization)

    user_read = UserRead.model_validate(user)

    await increase_feature_usage("members", org_id, db_session)

    # Track user signup
    await track(
        event_name=analytics_events.USER_SIGNED_UP,
        org_id=org_id,
        user_id=user.id if user.id else 0,
        properties={"signup_method": signup_provider},
    )
    await dispatch_webhooks(
        event_name=analytics_events.USER_SIGNED_UP,
        org_id=org_id,
        data={
            "user": {
                "user_uuid": user.user_uuid,
                "email": user.email,
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
            },
            "signup_method": signup_provider,
        },
    )

    # FORK (kuploy-learnhouse#45): every sign-up gets an email. SaaS password
    # users get the verification email; everyone else gets the welcome email.
    if not is_oauth and get_deployment_mode() == 'saas':
        # Import here to avoid circular imports
        from src.services.users.email_verification import send_verification_email
        await send_verification_email(request, db_session, user, org_id)
    else:
        org_config_stmt = select(OrganizationConfig).where(OrganizationConfig.org_id == org_id)
        org_config = (await db_session.execute(org_config_stmt)).scalars().first()
        _send_welcome_email(
            user_read,
            lang=get_org_default_language(org_config),
            brand=await get_email_brand(db_session, request, result),
        )

    return user_read


async def create_user_with_invite(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_object: UserCreate,
    org_id: int,
    invite_code: str,
):

    # Check if invite code exists
    inviteCode = await get_invite_code(
        request, org_id, invite_code, current_user, db_session
    )

    if not inviteCode:
        raise HTTPException(
            status_code=400,
            detail="Invite code is incorrect",
        )

    # Usage check
    await check_limits_with_usage("members", org_id, db_session)

    user = await create_user(request, db_session, current_user, user_object, org_id, signup_provider="invite", invite_code=invite_code)

    # Check if invite code contains UserGroup
    if inviteCode.get("usergroup_id"): # type: ignore
        # Add user to UserGroup
        await add_users_to_usergroup(
            request,
            db_session,
            InternalUser(id=0),
            int(inviteCode.get("usergroup_id")), # type: ignore / Convert to int since usergroup_id is expected to be int
            str(user.id),
        )

    # NOTE: members usage is already incremented inside create_user(); do not
    # increment again here or every invited signup double-counts the member quota.

    # Mark the invitation as no longer pending in Redis
    try:
        LH_CONFIG = get_learnhouse_config()
        redis_conn_string = LH_CONFIG.redis_config.redis_connection_string
        if redis_conn_string:
            r = redis.Redis.from_url(redis_conn_string)
            statement = select(Organization).where(Organization.id == org_id)
            org = (await db_session.execute(statement)).scalars().first()
            if org:
                redis_key = f"invited_user:{user_object.email}:org:{org.org_uuid}"
                invited_data = r.get(redis_key)
                if invited_data:
                    invited_record = json.loads(invited_data)
                    invited_record["pending"] = False
                    remaining_ttl = r.ttl(redis_key)
                    r.set(
                        redis_key,
                        json.dumps(invited_record),
                        ex=remaining_ttl if remaining_ttl > 0 else None,
                    )
    except Exception:
        logging.getLogger(__name__).warning(
            "Failed to update invitation pending status for %s",
            user_object.email,
        )

    return user


async def create_user_without_org(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_object: UserCreate,
    is_oauth: bool = False,
    signup_provider: str = "email",
):
    # Validate password complexity (skip for OAuth users who have empty passwords)
    if user_object.password and not is_oauth:
        validation_result = validate_password_complexity(user_object.password)
        if not validation_result.is_valid:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "WEAK_PASSWORD",
                    "message": "Password does not meet security requirements",
                    "errors": validation_result.errors,
                    "requirements": validation_result.requirements,
                },
            )

    user = User.model_validate(user_object)

    # RBAC check
    await rbac_check(request, current_user, "create", "user_x", db_session)

    # Complete the user object
    user.user_uuid = f"user_{uuid4()}"
    user.password = security_hash_password(user_object.password) if user_object.password else ""

    # OAuth users and OSS mode get auto-verified email
    if is_oauth or get_deployment_mode() != 'saas':
        user.email_verified = True
        user.email_verified_at = datetime.now(timezone.utc).isoformat()
        user.signup_method = signup_provider if is_oauth else "email"
    else:
        user.email_verified = False
        user.email_verified_at = None
        user.signup_method = "email"

    user.creation_date = str(datetime.now())
    user.update_date = str(datetime.now())

    # Verifications

    # SECURITY: single generic error for both email and username conflicts to
    # prevent account enumeration via this org-less signup endpoint.
    conflict = (await db_session.execute(
        select(User).where(
            (User.username == user.username) | (User.email == user.email)
        )
    )).scalars().first()

    if conflict:
        raise HTTPException(
            status_code=400,
            detail="Email or username is already in use",
        )

    # Exclude unset values; strip protected fields to prevent privilege escalation
    _PROTECTED_FIELDS = {"is_superadmin", "id", "user_uuid"}
    user_data = user.model_dump(exclude_unset=True)
    for key, value in user_data.items():
        if key not in _PROTECTED_FIELDS:
            setattr(user, key, value)

    # FORK (kuploy): counted here, after every refusal, so only a sign-up that is
    # about to create an account and send an email uses up the total.
    if not is_oauth:
        enforce_signup_total_rate_limit()

    # Add user to database
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    user_read = UserRead.model_validate(user)

    # OAuth users get welcome email (already verified)
    # Non-OAuth SaaS users get verification email (no org needed)
    if is_oauth or get_deployment_mode() != 'saas':
        _send_welcome_email(user_read, brand=await get_email_brand(db_session, request))
    else:
        from src.services.users.email_verification import send_verification_email
        await send_verification_email(request, db_session, user, org_id=None)

    return user_read


async def update_user(
    request: Request,
    db_session: AsyncSession,
    user_id: int,
    current_user: PublicUser | AnonymousUser,
    user_object: UserUpdate,
):
    # Get user
    statement = select(User).where(User.id == user_id)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    # RBAC check
    await rbac_check(request, current_user, "update", user.user_uuid, db_session)

    # Verifications

    # SECURITY: merge email/username conflict errors into one generic message
    # so an authenticated attacker cannot iterate candidate usernames/emails
    # via the update endpoint to enumerate other accounts.
    conflict = (await db_session.execute(
        select(User).where(
            ((User.username == user_object.username) | (User.email == user_object.email))
            & (User.id != user.id)
        )
    )).scalars().first()

    if conflict:
        raise HTTPException(
            status_code=400,
            detail="Email or username is already in use",
        )

    # Update user; strip protected fields to prevent privilege escalation.
    # email_verified is also protected so changing the email cannot leave
    # the account appearing "already verified" on the new address.
    _PROTECTED_FIELDS = {"is_superadmin", "id", "user_uuid", "email_verified", "email_verified_at"}
    user_data = user_object.model_dump(exclude_unset=True)

    # SECURITY: if the email actually changed, force re-verification on the
    # new address. SaaS login requires email_verified=True, so this prevents
    # a compromised session from pivoting to an attacker-controlled address
    # while keeping the trusted-since-signup flag set.
    incoming_email = user_data.get("email")
    if incoming_email is not None and incoming_email != user.email:
        user.email_verified = False
        user.email_verified_at = None

    for key, value in user_data.items():
        if key not in _PROTECTED_FIELDS:
            setattr(user, key, value)

    user.update_date = str(datetime.now())

    # Update user in database
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    user = UserRead.model_validate(user)

    return user


async def update_user_avatar(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    avatar_file: UploadFile | None = None,
):
    # Get user
    statement = select(User).where(User.id == current_user.id)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    # RBAC check
    await rbac_check(request, current_user, "update", user.user_uuid, db_session)

    # Upload avatar with security validation
    if avatar_file and avatar_file.filename:
        try:
            name_in_disk = await upload_avatar(avatar_file, user.user_uuid)
            user.avatar_image = name_in_disk
        except Exception as e:
            raise HTTPException(
                status_code=400,
                detail=f"Avatar upload failed: {str(e)}",
            )

    # Update user in database
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    user = UserRead.model_validate(user)

    return user


async def update_user_password(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_id: int,
    form: UserUpdatePassword,
):
    """
    Update user password.

    SECURITY: Users can only change their own password. This function:
    1. Validates that user_id matches current_user.id (IDOR protection)
    2. Verifies the old password before allowing change
    3. Validates password complexity requirements
    """

    # Users can ONLY change their own password
    if current_user.id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only change your own password",
        )

    # Validate new password complexity
    validation_result = validate_password_complexity(form.new_password)
    if not validation_result.is_valid:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "WEAK_PASSWORD",
                "message": "Password does not meet security requirements",
                "errors": validation_result.errors,
                "requirements": validation_result.requirements,
            },
        )

    # Get user (we already verified it's the current user)
    statement = select(User).where(User.id == user_id)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    # Verify old password before allowing change
    if not security_verify_password(form.old_password, user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong password"
        )

    # Update user
    user.password = security_hash_password(form.new_password)
    user.update_date = str(datetime.now())

    # Update user in database
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)

    user = UserRead.model_validate(user)

    return user


async def read_user_by_id(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_id: int,
):
    """
    Get user by ID.

    SECURITY: Returns 404 with generic message to prevent user enumeration.
    Returns UserReadPublic to exclude sensitive fields (is_superadmin, signup_method).
    """
    # Get user
    statement = select(User).where(User.id == user_id)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="Resource not found",  # Generic message prevents enumeration
        )

    return UserReadPublic.model_validate(user)


def _verify_token_may_read_a_learner(api_token_user: APITokenUser) -> None:
    """Require the ``assignments`` read right before a token resolves a user uuid.

    This lookup exists so a grade can be written back against a learner
    (learnhouse#109), and ``assignments`` is the bucket every other token call in
    that flow is already checked against
    (``services/courses/activities/assignments.py``). Checked here rather than
    through ``authorization_verify_api_token_permissions``, which resolves the
    bucket from the element's own uuid prefix and so would read ``users`` — a
    type no token may touch at all.
    """
    # ``APITokenUser.rights`` is ``Optional[dict]``, so pydantic refuses an
    # object: dicts and None are the only shapes that reach here.
    rights = api_token_user.rights if isinstance(api_token_user.rights, dict) else {}
    bucket = rights.get("assignments")
    allowed = bucket.get("action_read", False) if isinstance(bucket, dict) else False
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API token does not have 'read' permission for assignments",
        )


async def read_user_by_uuid(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser | APITokenUser,
    user_uuid: str,
):
    """
    Get user by UUID.

    SECURITY: Returns 404 with generic message to prevent user enumeration.
    Returns UserReadPublic to exclude sensitive fields (is_superadmin, signup_method).

    SECURITY: an API token is confined to its own organization here, by the
    membership JOIN below. Nothing else does it for this route:
    ``_verify_api_token_org_boundary`` (``security/auth.py``) only compares an
    ``org_id`` it finds in the path or query string, and this route carries
    neither, so without the JOIN a token for one org resolves another org's
    learner. A user outside the token's organization answers with the same
    generic 404 as a uuid that does not exist, so the refusal does not confirm
    that the uuid is real somewhere else.

    SECURITY: a signed-in person is confined to the organizations they belong
    to, by the second JOIN below (learnhouse#111). Before it, any session could
    turn any learner's uuid into their name, username, avatar and bio, whatever
    organization that learner was in — the token gap above in miniature, and the
    older of the two. The caller must already hold the uuid, so this is not
    enumeration; it is cross-organization resolution of a uuid someone handed
    them. A learner the caller shares no organization with answers the same
    generic 404 as a uuid nobody has.

    Both superadmin shapes stay unscoped, and deliberately: a
    ``SuperadminAPITokenUser`` is not an ``APITokenUser`` (``db/users.py``) and
    a ``PublicUser`` carries ``is_superadmin``, so each is matched by type or by
    that flag before the scoping is reached. They read any organization's
    learner, as they did before either boundary existed.

    A signed-in person who is in no organization answers 404 for every uuid,
    their own included, because the JOIN below matches no row for them. That is
    not an edge case: Kuploy SSO signup calls ``create_user_without_org`` and
    then ``join_open_org`` (``services/auth/kuploy.py``), and that join returns
    without joining when the org cannot be resolved, has no config row, or is
    invite-only. Nothing in ``apps/web`` calls this route, and cloud arrives
    with an org token, which takes the first branch -- so no caller is affected
    today. Widen it here if one ever should be.

    An ``AnonymousUser`` takes the scoped branch and so always answers 404: its
    ``id`` is 0 and no row of ``user_organization`` names it. The route cannot
    hand one in — it is mounted behind ``get_authenticated_user``, which 401s an
    anonymous caller (``security/auth.py``) — so this only decides what a direct
    service call does.
    """
    if isinstance(current_user, APITokenUser):
        _verify_token_may_read_a_learner(current_user)
        statement = (
            select(User)
            .join(
                UserOrganization,
                (UserOrganization.user_id == User.id)
                & (UserOrganization.org_id == current_user.org_id),
            )
            .where(User.user_uuid == user_uuid)
        )
    elif isinstance(current_user, SuperadminAPITokenUser) or getattr(
        current_user, "is_superadmin", False
    ):
        statement = select(User).where(User.user_uuid == user_uuid)
    else:
        # The target has to sit in an organization the caller is also in. A
        # person in several organizations reads a learner from any of them, and
        # a learner the two share twice over still resolves once, because the
        # row the lookup wants is the ``user`` row either way.
        callers_orgs = select(UserOrganization.org_id).where(
            UserOrganization.user_id == current_user.id
        )
        statement = (
            select(User)
            .join(UserOrganization, UserOrganization.user_id == User.id)
            .where(
                User.user_uuid == user_uuid,
                UserOrganization.org_id.in_(callers_orgs),  # type: ignore[attr-defined]
            )
        )
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="Resource not found",  # Generic message prevents enumeration
        )

    return UserReadPublic.model_validate(user)


async def read_user_by_username(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    username: str,
):
    """
    Get user by username.

    SECURITY: Returns 404 with generic message to prevent username enumeration.
    Returns UserReadPublic to exclude sensitive fields (is_superadmin, signup_method).
    """
    # Get user
    statement = select(User).where(User.username == username)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=404,
            detail="Resource not found",  # Generic message prevents enumeration
        )

    return UserReadPublic.model_validate(user)


async def get_user_session(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
) -> UserSession:
    # Get user
    statement = select(User).where(User.user_uuid == current_user.user_uuid)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    user = UserRead.model_validate(user)

    # Get roles and orgs in a single JOIN query (avoids N+1); cap at 100 to prevent
    # unbounded result sets for users with many org memberships
    statement = (
        select(Role, Organization)
        .join(UserOrganization, UserOrganization.role_id == Role.id)
        .join(Organization, Organization.id == UserOrganization.org_id)
        .where(UserOrganization.user_id == user.id)
    )
    results = (await db_session.execute(statement.limit(100))).all()
    if len(results) == 100:  # pragma: no cover
        logging.getLogger(__name__).warning(
            "User %s has 100+ org memberships, result truncated", user.id
        )

    roles = []

    for role, org in results:
        roles.append(
            UserRoleWithOrg(
                role=RoleRead.model_validate(role),
                org=OrganizationRead.model_validate(org),
            )
        )

    user_session = UserSession(
        user=user,
        roles=roles,
    )

    return user_session


async def authorize_user_action(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    resource_uuid: str,
    action: Literal["create", "read", "update", "delete"],
):
    # Get user
    statement = select(User).where(User.user_uuid == current_user.user_uuid)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    # RBAC check
    authorized = (
        await authorization_verify_based_on_roles_and_authorship(
            request, current_user.id, action, resource_uuid, db_session
        )
    )

    if authorized:
        return True
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not authorized to perform this action",
        )


async def delete_user_by_id(
    request: Request,
    db_session: AsyncSession,
    current_user: PublicUser | AnonymousUser,
    user_id: int,
):
    # Get user
    statement = select(User).where(User.id == user_id)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        raise HTTPException(
            status_code=400,
            detail="User does not exist",
        )

    # RBAC check
    await rbac_check(request, current_user, "delete", user.user_uuid, db_session)

    from src.routers.users import _invalidate_session_cache
    from src.services.orgs.invites import forget_invitations

    # FORK (kuploy-learnhouse#39): now, while the address can still be read.
    for member_org_id in (await db_session.execute(
        select(UserOrganization.org_id).where(UserOrganization.user_id == user_id)
    )).scalars().all():
        await forget_invitations(member_org_id, [user_id], db_session)

    # Delete organizations the user is the SOLE admin of, so we don't leave
    # behind orphaned, admin-less organizations when an account goes away.
    # An org is deleted only when the user is one of its admins (role_id=1) AND
    # no other admin remains. Orgs that still have another admin are kept; the
    # user is simply removed from them via the membership cleanup below.
    admin_org_ids = (await db_session.execute(
        select(UserOrganization.org_id).where(
            UserOrganization.user_id == user_id,
            UserOrganization.role_id == ADMIN_ROLE_ID,
        )
    )).scalars().all()

    for org_id in admin_org_ids:
        other_admins = (await db_session.execute(
            select(func.count()).select_from(UserOrganization).where(
                UserOrganization.org_id == org_id,
                UserOrganization.role_id == ADMIN_ROLE_ID,
                UserOrganization.user_id != user_id,
            )
        )).scalar_one()

        if other_admins:
            # Another admin remains — keep the org, only drop this membership.
            continue

        org = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalars().first()
        if not org:
            continue

        # Capture every member so we can invalidate their cached sessions; their
        # UserOrganization rows are removed via the CASCADE on the org FK.
        member_ids = (await db_session.execute(
            select(UserOrganization.user_id).where(UserOrganization.org_id == org_id)
        )).scalars().all()

        logging.warning(
            "AUDIT: Organization auto-deleted on user deletion - "
            f"org_id={org_id}, org_uuid={org.org_uuid}, org_name={org.name}, "
            f"triggered_by_user_id={user_id}"
        )

        await db_session.delete(org)
        await db_session.flush()

        for member_id in member_ids:
            _invalidate_session_cache(member_id)

    # Remove any remaining org memberships (no CASCADE on this FK). Memberships
    # of orgs deleted above are already gone via the org-level CASCADE.
    user_orgs = (await db_session.execute(
        select(UserOrganization).where(UserOrganization.user_id == user_id)
    )).scalars().all()
    for uo in user_orgs:
        await db_session.delete(uo)

    await db_session.flush()

    # Delete user (all other FKs have ondelete="CASCADE")
    await db_session.delete(user)
    await db_session.commit()

    return {"detail": "User deleted successfully"}


# Utils & Security functions


async def security_get_user(request: Request, db_session: AsyncSession, email: str) -> User | None:
    """
    Get user by email for security/authentication purposes.

    Returns None if user doesn't exist (rather than throwing an exception)
    to allow the caller to handle the "user not found" case appropriately
    and prevent email enumeration vulnerabilities.
    """
    # Check if user exists
    statement = select(User).where(User.email == email)
    user = (await db_session.execute(statement)).scalars().first()

    if not user:
        return None

    user = User(**user.model_dump())

    return user


## 🔒 RBAC Utils ##


async def rbac_check(
    request: Request,
    current_user: PublicUser | AnonymousUser,
    action: Literal["create", "read", "update", "delete"],
    user_uuid: str,
    db_session: AsyncSession,
):
    if action == "create" or action == "read":
        if current_user.id == 0:  # if user is anonymous
            return True
        else:
            await authorization_verify_based_on_roles_and_authorship(
                request, current_user.id, "create", "user_x", db_session
            )

    else:
        await authorization_verify_if_user_is_anon(current_user.id)

        # if user is the same as the one being read
        if current_user.user_uuid == user_uuid:
            return True

        await authorization_verify_based_on_roles_and_authorship(
            request, current_user.id, action, user_uuid, db_session
        )


## 🔒 RBAC Utils ##
