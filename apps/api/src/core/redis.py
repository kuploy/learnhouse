"""
Singleton Redis connection pool factory.

All modules that need Redis should import get_redis_client() from here
instead of creating their own redis.Redis instances. This ensures a single
connection pool is shared across all cache layers, preventing connection
exhaustion under load.
"""

import logging
import re
from typing import Optional

import redis

from config.config import get_learnhouse_config

logger = logging.getLogger(__name__)

_pool: Optional[redis.ConnectionPool] = None

# Why the last build failed, or None if it did not fail. A caller that only
# sees `get_redis_client() is None` cannot tell "nobody configured Redis" from
# "Redis is configured and the connection could not be built" (#88). An
# operator who typos the URL was told the setting was missing, and the real
# cause was logged at debug, which their instance does not run at.
_pool_error: Optional[str] = None

# The connection string the live pool was built from, so a failure later in
# `get_redis_client` can redact the password by position too, not only by URL
# shape. Without it that path leaves a password holding a `/` whole.
_pool_conn_string: Optional[str] = None


def _redact(text: str, conn_string: Optional[str]) -> str:
    """Take any password out of `text` before it reaches a log.

    A connection error may echo the URL it was given, and that URL carries the
    Redis password. Four passes, because each can fire alone:

    1. the userinfo password of the connection string we were handed, replaced
       verbatim between the `:` and `@` that delimit it. Read from everything
       before the query only, because `@` is legal in a query-string password;
       a raw `/` in a password needs no pass of its own -- see below;
    2. the same string's query-parameter password, also verbatim — this one
       exists because a password may hold a space, which the generic pass
       below stops at;
    3. anything shaped like `scheme://user:secret@host` that came from
       somewhere else;
    4. anything shaped like `?password=secret` that came from somewhere else.
    """
    out = text
    if conn_string:
        # Everything before the query, and no further. `@` is legal in a
        # query-string password, so searching the whole string for the last
        # `@` spliced the host and the query into one "password": measured,
        # `redis://h:6399/0?password=p@ss` made the message read
        # `redis://h:***@ss`, which wrecks the text and leaves `ss` behind.
        #
        # The bound is `?` and not the first `/`, which leaves a raw `/` in
        # the password inside the slice. No live string needs that: redis-py
        # 8.0.0 refuses `redis://default:pa/ss@h:6379/0` outright, and its
        # message is only "Port could not be cast to integer value as 'pa'",
        # which does not echo the URL at all -- measured, both of them. So do
        # not add a pass for a raw `/`; this one already covers it, and it is
        # kept only because `text` is whatever a caller hands us. If any
        # message ever does carry the URL whole, the password still goes.
        #
        # One cost of that wider bound, raised in review 6162685342 and
        # cosmetic: an `@` in the PATH is inside the slice too, so it is
        # what gets replaced. `_redact("tried redis://:pw@h:6379/db@1 ...",
        # conn)` reads `tried redis://:***@1 ...`. The password still goes,
        # which is the whole job, and redis-py gives that string `db=None`
        # anyway -- so this is left as it is rather than earning a pass.
        _start = conn_string.find("//")
        _rest = "" if _start == -1 else conn_string[_start + 2 :]
        _bound = re.search(r"[?#]", _rest)
        _authority = _rest if _bound is None else _rest[: _bound.start()]
        at = _authority.rfind("@")
        if at != -1:
            colon = _authority.find(":")
            if colon != -1 and colon < at:
                secret = _authority[colon + 1 : at]
                if secret:
                    # Anchored on the `:` and `@` that delimit it in a URL,
                    # not taken out wherever it appears. A password of `e`
                    # would otherwise turn "Error 61 connecting to redis:6379"
                    # into "Error 61 conn***cting to r***dis:6379", and a
                    # password of `6379` would hide the port. This line is the
                    # only diagnostic the operator gets.
                    out = out.replace(f":{secret}@", ":***@")
        # The query form of the password we hold, taken verbatim out of the
        # string itself. Measured on redis-py 8.0.0: `?password=my pass`
        # parses to `'my pass'`, so a password can hold a space, and the
        # generic pass at the end stops at one — it would leave `*** pass`.
        # Reading the raw value out of the string we were given is bounded, so
        # it cannot eat the rest of the message the way a greedy class would.
        for name, raw in re.findall(r"[?&]((?:password|auth))=([^&]+)", conn_string, flags=re.I):
            if raw:
                # Anchored on `<name>=`, like the positional pass above. A
                # password of `e` replaced bare would turn "Error 61
                # connecting to redis:6379" into
                # "Error 61 conn***cting to r***dis:6379".
                out = out.replace(f"{name}={raw}", f"{name}=***")
    out = re.sub(r"(//[^/\s:@]*:)[^/\s@]+(@)", r"\1***\2", out)
    # A third shape, because redis-py takes the password as a query parameter
    # too: `redis://redis:6379/0?password=s3cr3t` and the unix-socket form
    # both parse, and neither has an `@` for the two passes above to find.
    #
    # `auth=` and the upper-case spellings are in here for safety, not because
    # redis-py reads them. Measured on redis-py 8.0.0: `?auth=s3cr3t` gives
    # `password=None`, and so does `?PASSWORD=s3cr3t`. Redacting them anyway
    # is deliberate — this pass exists so a secret in the operator's setting
    # never reaches their screen, whether or not redis-py would use it. A
    # reviewer asked the CLI's regex and this one to agree; they agree here.
    # Deciding WHICH password to send is the narrow question, and
    # `connStringCredentials` answers that one case-sensitively.
    return re.sub(r"([?&](?:password|auth)=)[^&\s]+", r"\1***", out, flags=re.I)


def _build_pool() -> Optional[redis.ConnectionPool]:
    """Build the shared pool, recording why if it could not be built.

    The reason is assigned ONCE, at the end. Clearing it at the top would let
    a request arriving mid-rebuild read the cleared value and be told nothing
    is configured on an instance that is.
    """
    global _pool_error, _pool_conn_string
    pool: Optional[redis.ConnectionPool] = None
    error: Optional[str] = None
    conn_string: Optional[str] = None
    try:
        config = get_learnhouse_config()
    except Exception as exc:
        # Kept apart from the Redis failure below. A configuration that cannot
        # be loaded reported as "Redis could not connect" is the same mislabel
        # #88 is about, one layer up.
        error = f"configuration could not be loaded — {type(exc).__name__}: {_redact(str(exc), None)}"
        logger.warning(
            "Redis cannot be set up because the configuration could not be "
            "loaded — cache disabled (%s)",
            error,
        )
        logger.debug("Config load failed while building the Redis pool", exc_info=True)
    else:
        conn_string = config.redis_config.redis_connection_string
        if conn_string:
            try:
                pool = redis.ConnectionPool.from_url(
                    conn_string,
                    max_connections=20,
                    socket_connect_timeout=2,
                    socket_timeout=5,
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {_redact(str(exc), conn_string)}"
                # WARNING, not debug: this is the line the operator needs and
                # #88 is about them never seeing it. The redacted reason goes
                # in the message; the traceback stays at debug, since it can
                # quote the URL in full.
                logger.warning(
                    "Redis is configured but its connection pool could not be "
                    "built — cache disabled (%s)",
                    error,
                )
                logger.debug("Redis pool creation failed", exc_info=True)
    _pool_conn_string = conn_string
    _pool_error = error
    return pool


def get_pool_failure() -> Optional[str]:
    """The redacted reason the last build failed, or None.

    None means Redis is simply not configured, or is working. Anything else
    means a connection string IS set and could not be used -- the distinction
    `get_redis_client` returning None cannot carry on its own.
    """
    return _pool_error


def get_redis_client() -> Optional[redis.Redis]:
    """
    Return a Redis client backed by the shared connection pool, or None if
    Redis is not configured or unavailable.

    All cache operations should call this instead of creating their own clients.
    """
    global _pool, _pool_error
    if _pool is None:
        _pool = _build_pool()
    if _pool is None:
        return None
    try:
        return redis.Redis(connection_pool=_pool)
    except Exception as exc:
        _pool_error = f"{type(exc).__name__}: {_redact(str(exc), _pool_conn_string)}"
        logger.warning(
            "Redis is configured but a client could not be taken from the pool "
            "— cache disabled (%s)",
            _pool_error,
        )
        logger.debug("Failed to get Redis client from pool", exc_info=True)
        return None


def reset_pool() -> None:
    """Reset the connection pool and the recorded failure (used in tests)."""
    global _pool, _pool_error, _pool_conn_string
    _pool = None
    _pool_error = None
    _pool_conn_string = None
