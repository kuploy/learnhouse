"""Verify the r8s9t0u1v2w3 index revision against a real PostgreSQL.

The revision creates 32 indexes that no model declares, so a passing test suite
says nothing about it: only a database can say whether the index is there. And
the case that matters is the live one -- a schema built by
``SQLModel.metadata.create_all`` and never migrated -- which is what this
rebuilds.

This throws away a database and rebuilds it, so point it at a scratch one and
nothing else. Alembic is stamped at ``p5q6r7s8t9u0``, the revision before the
one under test, so ``upgrade head`` runs exactly one revision.

The second pass is the point of the ``IF NOT EXISTS`` clause. It stamps back
down to ``p5q6r7s8t9u0`` without dropping anything, so the 32 indexes are still
there, and then runs ``upgrade head`` again. Every ``CREATE INDEX`` therefore
meets an index that already exists. A stamp runs no SQL, so this is the only way
to make the revision execute twice against the same schema.

``downgrade()`` is checked too: after it, none of the 32 may remain.

Run a scratch PostgreSQL, then run this::

    docker run -d --name lh-verify-idx -p 55435:5432 \
        -e POSTGRES_USER=probe -e POSTGRES_PASSWORD=probe \
        -e POSTGRES_DB=probe postgres:16-alpine

    cd apps/api && python migrations/verify_r8s9t0u1v2w3.py

It prints one line per phase and exits non-zero if anything is wrong. Override
the database with VERIFY_DB_URL, and the alembic config with VERIFY_ALEMBIC_INI.
"""
import os
import sys

# config.py refuses to load without one; nothing here signs anything.
os.environ.setdefault(
    "LEARNHOUSE_AUTH_JWT_SECRET_KEY", "verify-only-secret-at-least-32-characters"
)
# migrations/env.py and alembic.ini both use paths relative to apps/api.
API = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, API)
os.chdir(API)

import importlib

from sqlalchemy import create_engine, text
from sqlmodel import SQLModel

# Register every model, the way migrations/env.py does.
for root, dirs, files in os.walk("src/db"):
    rel = os.path.relpath(root, "src/db")
    base = "src.db" if rel == "." else "src.db." + rel.replace(os.sep, ".")
    for f in files:
        if f.endswith(".py") and f != "__init__.py":
            importlib.import_module(f"{base}.{f[:-3]}")

# The 32 indexes this revision owes, written out here independently of the
# revision itself. Importing the revision's own list would make every check
# below agree with whatever that list happens to say, so deleting an entry from
# it would pass. These names and columns were read out of the four source
# revisions' ``upgrade()`` bodies: ``e5f6a7b8c9d0``, ``f6a7b8c9d0e1``,
# ``l3m4n5o6p7q8`` and ``n4o5p6q7r8s9``.
INDEXES = [
    ('ix_activity_last_modified_by_id', 'activity', ['last_modified_by_id']),
    ('ix_activityversion_activity_id', 'activityversion', ['activity_id']),
    ('ix_activityversion_org_id', 'activityversion', ['org_id']),
    ('ix_activityversion_version_number', 'activityversion', ['activity_id', 'version_number']),
    ('ix_block_activity_id', 'block', ['activity_id']),
    ('ix_block_chapter_id', 'block', ['chapter_id']),
    ('ix_block_course_id', 'block', ['course_id']),
    ('ix_block_org_id', 'block', ['org_id']),
    ('ix_certificateuser_certification_id', 'certificateuser', ['certification_id']),
    ('ix_certificateuser_user_id', 'certificateuser', ['user_id']),
    ('ix_certifications_course_id', 'certifications', ['course_id']),
    ('ix_coursechapter_org_id', 'coursechapter', ['org_id']),
    ('ix_discussion_author_id', 'discussion', ['author_id']),
    ('ix_discussioncomment_author_id', 'discussioncomment', ['author_id']),
    ('ix_discussioncommentvote_comment_id', 'discussioncommentvote', ['comment_id']),
    ('ix_discussioncommentvote_user_id', 'discussioncommentvote', ['user_id']),
    ('ix_discussionvote_discussion_id', 'discussionvote', ['discussion_id']),
    ('ix_discussionvote_user_id', 'discussionvote', ['user_id']),
    ('ix_podcast_org_id', 'podcast', ['org_id']),
    ('ix_podcast_podcast_uuid', 'podcast', ['podcast_uuid']),
    ('ix_podcastepisode_episode_uuid', 'podcastepisode', ['episode_uuid']),
    ('ix_podcastepisode_order', 'podcastepisode', ['podcast_id', 'order']),
    ('ix_podcastepisode_org_id', 'podcastepisode', ['org_id']),
    ('ix_podcastepisode_podcast_id', 'podcastepisode', ['podcast_id']),
    ('ix_superadmin_apitoken_token_hash', 'superadmin_apitoken', ['token_hash']),
    ('ix_ugr_org_id', 'usergroupresource', ['org_id']),
    ('ix_ugr_resource_uuid', 'usergroupresource', ['resource_uuid']),
    ('ix_ugr_usergroup_id', 'usergroupresource', ['usergroup_id']),
    ('ix_ugu_org_id', 'usergroupuser', ['org_id']),
    ('ix_ugu_user_id', 'usergroupuser', ['user_id']),
    ('ix_ugu_user_org', 'usergroupuser', ['user_id', 'org_id']),
    ('ix_ugu_usergroup_id', 'usergroupuser', ['usergroup_id']),
]

URL = os.environ.get("VERIFY_DB_URL", "postgresql://probe:probe@localhost:55435/probe")
INI = os.environ.get("VERIFY_ALEMBIC_INI", "alembic.ini")
# migrations/env.py prefers this over whatever the ini says, so point both at
# the scratch database rather than letting a developer's own one win.
os.environ["LEARNHOUSE_SQL_CONNECTION_STRING"] = URL
PREV_HEAD = "p5q6r7s8t9u0"

engine = create_engine(URL)
with engine.begin() as c:
    c.execute(text("DROP SCHEMA public CASCADE"))
    c.execute(text("CREATE SCHEMA public"))
# pgvector is not installed in the probe container and course_embedding has
# nothing to do with this revision.
for _t in ("course_embedding",):
    if _t in SQLModel.metadata.tables:
        SQLModel.metadata.remove(SQLModel.metadata.tables[_t])
SQLModel.metadata.create_all(engine)
print("schema created by create_all, the way the live instances were")


def live_indexes():
    with engine.begin() as c:
        return {
            r[0]
            for r in c.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            )
        }


def columns_of(name):
    """The indexed columns, in order, as PostgreSQL reports them."""
    with engine.begin() as c:
        return [
            r[0]
            for r in c.execute(
                text(
                    "SELECT a.attname FROM pg_index i "
                    "JOIN pg_class ic ON ic.oid = i.indexrelid "
                    "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                    "  AND a.attnum = ANY(i.indkey) "
                    "WHERE ic.relname = :n "
                    "ORDER BY array_position(i.indkey, a.attnum)"
                ),
                {"n": name},
            )
        ]


from alembic import command
from alembic.config import Config

cfg = Config(INI)
cfg.set_main_option("sqlalchemy.url", URL)

wanted = [n for n, _t, _c in INDEXES]
failures = []

# The revision's own list has to say the same thing. Deleting an entry from it,
# or pointing one at another column, fails here rather than passing quietly.
sys.path.insert(0, os.path.join(API, "migrations", "versions"))
_rev = importlib.import_module("r8s9t0u1v2w3_create_the_indexes_create_all_never_made")
_theirs = [(n, t_, tuple(c)) for n, t_, c in _rev.INDEXES]
_ours = [(n, t_, tuple(c)) for n, t_, c in INDEXES]
if sorted(_theirs) != sorted(_ours):
    only_rev = sorted(set(_theirs) - set(_ours))
    only_here = sorted(set(_ours) - set(_theirs))
    failures.append(
        f"the revision's list disagrees: only in the revision {only_rev}, "
        f"only expected here {only_here}"
    )
print(f"the revision's own list: {len(_theirs)} entries, agreement checked")

before = live_indexes()
print(f"before the revision: {len(set(wanted) & before)} of {len(wanted)} present")

command.stamp(cfg, PREV_HEAD)
command.upgrade(cfg, "head")
after = live_indexes()
missing = [n for n in wanted if n not in after]
print(f"pass 1: {len(wanted) - len(missing)} of {len(wanted)} present")
if missing:
    failures.append(f"pass 1 did not create: {', '.join(missing)}")

# Each index has to be on the right table, on the right columns, in order.
for name, table, cols in INDEXES:
    got = columns_of(name)
    if got != cols:
        failures.append(f"{name}: columns {got} (want {cols})")
    with engine.begin() as c:
        got_table = c.execute(
            text("SELECT tablename FROM pg_indexes WHERE indexname = :n"), {"n": name}
        ).scalar()
    if got_table != table:
        failures.append(f"{name}: on table {got_table} (want {table})")
print(f"definitions checked: {len(INDEXES)} indexes, table and columns in order")

# Pass 2: the indexes stay, alembic goes back one, and every CREATE runs again.
command.stamp(cfg, PREV_HEAD)
still_there = [n for n in wanted if n in live_indexes()]
if len(still_there) != len(wanted):
    failures.append("the stamp-back lost indexes, so pass 2 proves nothing")
command.upgrade(cfg, "head")
after2 = live_indexes()
missing2 = [n for n in wanted if n not in after2]
print(f"pass 2 (every index already existed): {len(wanted) - len(missing2)} of {len(wanted)} present")
if missing2:
    failures.append(f"pass 2 lost: {', '.join(missing2)}")

# Nothing else moved. Alembic's own version table is stamped into being here,
# so its index is not something the revision created.
added = (after2 - before) - set(wanted) - {"alembic_version_pkc"}
if added:
    failures.append(f"the revision also created: {', '.join(sorted(added))}")
print(f"nothing else created: {len(added)} unexpected objects")

# And downgrade takes exactly these away.
command.downgrade(cfg, "-1")
left = [n for n in wanted if n in live_indexes()]
print(f"after downgrade: {len(left)} of {len(wanted)} remain")
if left:
    failures.append(f"downgrade left: {', '.join(left)}")

print("\nALL CHECKS PASS" if not failures else "\nFAILURES:")
for f in failures:
    print("  " + f)
sys.exit(1 if failures else 0)
