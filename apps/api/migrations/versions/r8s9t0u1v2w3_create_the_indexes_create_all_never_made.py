"""create the indexes a create_all schema never got

Two of our live databases were built by ``SQLModel.metadata.create_all``
(``src/core/events/database.py``) and alembic has never run on either. That call
creates only what the models declare, and only tables that are missing. So every
index an earlier revision wrote by hand, which no model declares, is simply not
there -- measured on both instances, kuploy-cloud#1548.

This revision creates 32 indexes, drawn from four earlier revisions:

* ``e5f6a7b8c9d0`` (2 on ``activityversion``)
* ``f6a7b8c9d0e1`` (6 on ``podcast`` and ``podcastepisode``)
* ``l3m4n5o6p7q8`` (29 across ``chapter``, ``activity``, ``block``,
  ``certifications``, ``certificateuser``, ``coursechapter``, ``usergroup*``
  and the discussion tables)
* ``n4o5p6q7r8s9`` (2 on ``superadmin_apitoken``)

**Why 32 and not 40.** Those four write 40 ``CREATE INDEX`` statements between
them. One is a repeat: ``ix_activityversion_activity_id`` is written by both
``e5f6a7b8c9d0`` and ``l3m4n5o6p7q8``, identically, which leaves 39 distinct
indexes. Seven of the 39 are left out, because a model also declares them, so
``create_all`` makes them and they are already present -- four by ``index=True``
(``src/db/courses/chapters.py:22,25,31`` and
``src/db/courses/certifications.py:42``) and three by an explicit ``Index()`` in
``__table_args__`` (``src/db/communities/discussions.py:26``,
``src/db/communities/discussion_comments.py:14``,
``src/db/superadmin_api_tokens.py:23``). The remaining 32 are declared by no
model, which is exactly why they are missing.

The seventh is the one to watch: ``l3m4n5o6p7q8:78`` writes it as ``CREATE
UNIQUE INDEX``, not ``CREATE INDEX``, which a reader that matches only the
latter cannot see. That is how this paragraph first said 39 and 38 and six.

Every name and column list below was read out of those four revisions' own
``upgrade()`` bodies, and ``verify_r8s9t0u1v2w3.py`` parses them again and
re-derives the split, so this paragraph is checked rather than asserted.

**Why ``IF NOT EXISTS``.** Our two instances lack all 32, but an installation
that ran the chain from the start already has them, and this revision runs there
too. Without the clause it would fail on the first one on such an installation.
With it, the already-correct case is a no-op and the measured case is repaired,
and running it twice changes nothing the second time.

**Nothing dead is created here.** The same measurement found other missing
objects -- ``paymentsconfig``, ``ssoconnection``, the four ``doc*`` tables,
``auditlog`` and ``paymentsconfig.mode`` -- and those describe models the code no
longer defines, so they stay written off. None of the 32 indexes below sits on
one of those tables, so none had to be skipped: every table named here exists in
both live databases, checked column by column before this was written.

**What ``downgrade()`` undoes.** Only the indexes this revision actually
created. ``upgrade()`` looks each one up before creating it and leaves a comment
on the ones that were missing; ``downgrade()`` drops only those. So on an
installation that ran the chain from the start, where all 32 already existed,
upgrading creates nothing and downgrading removes nothing. Without that, the
``IF NOT EXISTS`` would make the CREATE conditional while the DROP stayed
absolute, and a downgrade there would quietly take away 32 indexes that belong
to the four earlier revisions.

``order`` is a reserved word in PostgreSQL, so every column is quoted.

Revision ID: r8s9t0u1v2w3
Revises: p5q6r7s8t9u0
Create Date: 2026-12-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'r8s9t0u1v2w3'
down_revision: Union[str, None] = 'p5q6r7s8t9u0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (index name, table, columns) -- all non-unique, as in the source revisions.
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


MARKER = 'created by alembic revision r8s9t0u1v2w3'


def upgrade() -> None:
    bind = op.get_bind()
    for name, table, columns in INDEXES:
        cols = ', '.join('"%s"' % c for c in columns)
        existed = bind.execute(
            sa.text(
                "SELECT 1 FROM pg_indexes "
                "WHERE schemaname = current_schema() AND indexname = :n"
            ),
            {"n": name},
        ).scalar()
        op.execute(
            'CREATE INDEX IF NOT EXISTS %s ON "%s" (%s)' % (name, table, cols)
        )
        if not existed:
            # The marker is what makes downgrade() faithful: it records that
            # this revision, and not one of the four earlier ones, is why the
            # index is there. A comment survives restarts and dumps, which a
            # table of our own would too, but this needs no table.
            op.execute("COMMENT ON INDEX %s IS '%s'" % (name, MARKER))


def downgrade() -> None:
    # Drops only the indexes upgrade() actually created, which it knows from
    # the marker it left. On an installation that ran the chain properly these
    # indexes predate this revision, upgrade() created none of them, and so this
    # drops none of them. Without the marker the pair is asymmetric: the CREATE
    # is conditional and the DROP would not be, so a downgrade on such an
    # installation would silently take away 32 indexes it never made.
    bind = op.get_bind()
    for name, _table, _columns in INDEXES:
        ours = bind.execute(
            sa.text(
                "SELECT 1 FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = :n AND n.nspname = current_schema() "
                "  AND obj_description(c.oid, 'pg_class') = :marker"
            ),
            {"n": name, "marker": MARKER},
        ).scalar()
        if ours:
            op.execute('DROP INDEX IF EXISTS %s' % name)
