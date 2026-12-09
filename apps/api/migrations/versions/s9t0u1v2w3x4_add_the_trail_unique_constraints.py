"""add the two trail unique constraints the models have always declared

``TrailStep.uq_trailstep_run_activity_user`` and
``TrailRun.uq_trailrun_trail_course_user`` are in their models'
``__table_args__`` with a comment saying a migration is needed, and no migration
ever created them. So a fresh install built by ``SQLModel.metadata.create_all``
has both and every migrated database has neither. The services they protect do
a check-then-insert, which races: two concurrent enrolments make two runs for
one (trail, course, user), and two concurrent completions make two steps for one
(run, activity, user). Duplicate steps inflate completion counts, which is how a
learner gets a second certificate and a second COURSE_COMPLETED webhook.

**A unique constraint cannot be added over rows that already violate it.** The
ALTER fails and the whole upgrade stops, so this revision has to establish its
own premise first (learnhouse#104). It does, in three steps, and every one of
them deletes rows.

1. Duplicate ``trailrun`` rows: keep the one whose ``status`` says the most --
   STATUS_COMPLETED, then IN_PROGRESS, then PAUSED, then CANCELLED, then the
   lowest id. Not the lowest id outright: ``admin.py:2421`` counts
   STATUS_COMPLETED runs for the operator's completed-enrolment figure, so
   keeping an in-progress row over a finished one drops that number and this
   revision cannot be undone. The others' steps are moved onto the kept run
   BEFORE the delete, because ``trailstep.trailrun_id`` is ``ON DELETE
   CASCADE`` -- deleting the duplicate run first would take the learner's
   progress with it.
2. Duplicate ``trailstep`` rows, which step 1 can also create by moving two
   runs' steps onto one run: keep one per (trailrun_id, activity_id, user_id),
   and keep the one that says the most. ``complete`` first, then
   ``teacher_verified``, then the latest ``update_date``, then the lowest id,
   every DESC term ``NULLS LAST``: Postgres sorts DESC as NULLS FIRST, and on a
   migrated schema nothing here can prove those columns are NOT NULL, so a NULL
   would otherwise outrank ``true``.
   Keeping an incomplete row over a complete one would un-complete an activity
   the learner has finished, which is the certificate-revoking direction.
3. Then the two constraints, each behind an ``IF NOT EXISTS`` check on
   ``pg_constraint`` so a create_all install that already has them is a no-op
   and this revision is safe to run twice.

THE DEDUPLICATION CANNOT BE UNDONE. ``downgrade()`` drops the two constraints,
which is faithful, and says nothing about the rows -- they are gone and this
revision keeps no record of them. Only a backup taken before the upgrade brings
them back. The rows it deletes are rows the models have always said should not
exist.

Postgres only, like the rest of this chain.

Revision ID: s9t0u1v2w3x4
Revises: r8s9t0u1v2w3
Create Date: 2026-12-09

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 's9t0u1v2w3x4'
down_revision: Union[str, None] = 'r8s9t0u1v2w3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


CONSTRAINTS = [
    ('uq_trailrun_trail_course_user', 'trailrun', ['trail_id', 'course_id', 'user_id']),
    (
        'uq_trailstep_run_activity_user',
        'trailstep',
        ['trailrun_id', 'activity_id', 'user_id'],
    ),
]


# Which duplicate `trailrun` survives. Lowest id was wrong: `status` decides
# first, because `admin.py:2421` counts STATUS_COMPLETED runs for the operator's
# completed-enrolment figure, and keeping an in-progress row over a completed
# one drops that number with nothing to say why. Same direction as step 2 below
# -- never un-finish something the learner finished. Cast to text so this reads
# the same whether the column is an enum type or free text, and `::text` keeps
# the CASE independent of any enum's declared order.
_RUN_KEEP = """
                SELECT id,
                       FIRST_VALUE(id) OVER (
                           PARTITION BY trail_id, course_id, user_id
                           ORDER BY CASE status::text
                                        WHEN 'STATUS_COMPLETED' THEN 0
                                        WHEN 'STATUS_IN_PROGRESS' THEN 1
                                        WHEN 'STATUS_PAUSED' THEN 2
                                        WHEN 'STATUS_CANCELLED' THEN 3
                                        ELSE 4
                                    END,
                                    id ASC
                       ) AS keep_id
                  FROM trailrun
"""


def upgrade() -> None:
    # 1a. Move the duplicate runs' steps onto the run that is being kept.
    #     Before the delete below, not after: the FK cascades.
    op.execute(
        """
        UPDATE trailstep s
           SET trailrun_id = k.keep_id
          FROM (%s) k
         WHERE s.trailrun_id = k.id
           AND k.id <> k.keep_id
        """
        % _RUN_KEEP
    )

    # 1b. And drop the duplicate runs.
    op.execute(
        """
        DELETE FROM trailrun r
         USING (%s) k
         WHERE r.id = k.id
           AND k.id <> k.keep_id
        """
        % _RUN_KEEP
    )

    # 2. One step per (run, activity, user), keeping the row that says the most.
    #    update_date is a text column holding 'YYYY-MM-DD HH:MM:SS.ffffff', which
    #    sorts the same way as the timestamp it spells.
    op.execute(
        """
        DELETE FROM trailstep
         WHERE id IN (
                SELECT id
                  FROM (
                        SELECT id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY trailrun_id, activity_id, user_id
                                   ORDER BY complete DESC NULLS LAST,
                                            teacher_verified DESC NULLS LAST,
                                            update_date DESC NULLS LAST,
                                            id ASC
                               ) AS rn
                          FROM trailstep
                       ) ranked
                 WHERE rn > 1
               )
        """
    )

    # 3. The constraints. The guard is for the create_all installs that already
    #    have them, and makes a second run of this revision a no-op.
    for name, table, cols in CONSTRAINTS:
        op.execute(
            """
            DO $$ BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conname = '%(name)s'
                ) THEN
                    ALTER TABLE %(table)s
                        ADD CONSTRAINT %(name)s UNIQUE (%(cols)s);
                END IF;
            END $$
            """
            % {'name': name, 'table': table, 'cols': ', '.join(cols)}
        )


def downgrade() -> None:
    # Drops the constraints, which is faithful. Does NOT put the duplicate rows
    # back: the upgrade deleted them in place and recorded nothing about them,
    # so there is no restore to write. See the module docstring.
    for name, table, _cols in CONSTRAINTS:
        op.execute('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %s' % (table, name))
