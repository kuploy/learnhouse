"""un-complete trail steps for assignments the learner failed

Until this revision, submitting an assignment marked its activity complete and
the grade was never consulted again. So a learner who failed every graded
assignment in a course still counted as having finished all of it, and the
certificate check -- which only counts completed activities -- issued them a
certificate.

The code is fixed from this revision on: a pass completes the activity, a fail
un-completes it. That alone does nothing for rows already in the database, and
every learner who ever submitted and failed has one. This migration is the
correction:

1. Any ``trailstep`` that says complete, whose activity is a graded assignment
   whose submission for that learner is GRADED and below the pass mark, is set
   back to incomplete.
2. Any certificate those rows had earned is removed, but only where the course
   is genuinely no longer fully complete after step 1.

Assignments with nothing to grade -- no tasks, or every task worth no points --
are left alone. For those, submitting IS finishing, both before and after the
code change, because a zero denominator makes every grade a 0% fail.

The pass mark is written out here as a literal rather than imported from
``src.services.courses.activities.assignments``. A migration has to keep
behaving the way it did the day it ran, and importing live application code
would let a later change to the threshold silently rewrite history.

THIS REVISION CANNOT BE UNDONE. That is a decision, not an omission
(learnhouse#105). It overwrites ``trailstep.complete`` and deletes
``certificateuser`` rows in place, and records nowhere which rows it touched or
what they held before -- so no downgrade could put them back, and none is
written. ``alembic downgrade`` past this revision therefore succeeds, moves the
version marker, and restores nothing: the data stays corrected. An operator who
needs the old rows back needs a database backup taken before the upgrade ran.
There is nothing to undo on purpose either way -- the rows it changed said a
learner had finished a course they had failed.

Revision ID: p5q6r7s8t9u0
Revises: b2c3d4e5f8a9
Create Date: 2026-12-03

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'p5q6r7s8t9u0'
down_revision: Union[str, None] = 'b2c3d4e5f8a9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Snapshot of compute_assignment_grade's thresholds at this revision.
_DEFAULT_PASSING_THRESHOLD_PERCENTAGE = 50.0
_LETTER_PASSING_THRESHOLD_PERCENTAGE = 60.0
_LETTER_GRADING_TYPES = ("ALPHABET", "GPA_SCALE")


def _percentage(raw_grade, max_grade: int) -> float:
    """compute_assignment_grade's arithmetic, including its clamp and rounding.

    The clamp cannot change the answer here and is kept anyway, so that this
    stays a copy of the live function rather than a paraphrase of it. The only
    caller asks ``< threshold``, and both thresholds sit inside 0..100: a grade
    above the maximum reads as more than 100% either way and passes, a negative
    grade reads as less than 0% either way and fails. Checked over every
    (grade, maximum) pair from -500..1000 and 1..400 at both thresholds --
    519800 pairs where the percentage differs, none where the pass/fail
    decision does. Do not read its presence as a case the verifier covers.
    """
    clamped_max = max(int(max_grade or 0), 0)
    clamped_grade = max(min(int(raw_grade or 0), clamped_max), 0)
    if clamped_max <= 0:
        return 0.0
    return round((clamped_grade / clamped_max) * 100.0, 2)


def upgrade() -> None:
    bind = op.get_bind()

    # The denominator per assignment: every task's max_grade_value added up.
    max_grades = {
        row[0]: int(row[1] or 0)
        for row in bind.execute(
            sa.text(
                "SELECT assignment_id, SUM(COALESCE(max_grade_value, 0)) "
                "FROM assignmenttask GROUP BY assignment_id"
            )
        )
    }

    # Every completed trail step that belongs to a graded assignment submission.
    candidates = bind.execute(
        sa.text(
            "SELECT ts.id, ts.user_id, ts.course_id, a.id, a.grading_type, s.grade "
            "FROM trailstep ts "
            "JOIN assignment a ON a.activity_id = ts.activity_id "
            "JOIN assignmentusersubmission s "
            "  ON s.assignment_id = a.id AND s.user_id = ts.user_id "
            "WHERE ts.complete = :yes AND s.submission_status = 'GRADED'"
        ),
        {"yes": True},
    ).fetchall()

    failed_step_ids = []
    touched_user_courses = set()
    for step_id, user_id, course_id, assignment_id, grading_type, grade in candidates:
        max_grade = max_grades.get(assignment_id, 0)
        if max_grade <= 0:
            # Nothing to grade: completion came from the submission, correctly.
            continue
        grading_type_value = getattr(grading_type, "value", grading_type)
        threshold = (
            _LETTER_PASSING_THRESHOLD_PERCENTAGE
            if grading_type_value in _LETTER_GRADING_TYPES
            else _DEFAULT_PASSING_THRESHOLD_PERCENTAGE
        )
        if _percentage(grade, max_grade) < threshold:
            failed_step_ids.append(step_id)
            touched_user_courses.add((user_id, course_id))

    if not failed_step_ids:
        return

    # Flip them in bounded batches so one statement never carries an unbounded
    # id list.
    for start in range(0, len(failed_step_ids), 500):
        batch = failed_step_ids[start:start + 500]
        bind.execute(
            sa.text(
                "UPDATE trailstep SET complete = :no WHERE id IN :ids"
            ).bindparams(sa.bindparam("ids", expanding=True)),
            {"no": False, "ids": batch},
        )

    # A certificate cannot outlive the pass that earned it. Only drop one where
    # the course really is short of complete now -- a learner may hold a
    # certificate from a course whose other activities are all still done, and
    # one failed assignment among several passed attempts is exactly the case
    # the re-count has to settle rather than assume.
    for user_id, course_id in sorted(touched_user_courses):
        total_activities = bind.execute(
            sa.text(
                "SELECT COUNT(id) FROM chapteractivity WHERE course_id = :course_id"
            ),
            {"course_id": course_id},
        ).scalar() or 0
        completed = bind.execute(
            sa.text(
                "SELECT COUNT(DISTINCT ts.activity_id) FROM trailstep ts "
                "JOIN chapteractivity ca "
                "  ON ca.activity_id = ts.activity_id AND ca.course_id = ts.course_id "
                "WHERE ts.user_id = :user_id AND ts.course_id = :course_id "
                "  AND ts.complete = :yes"
            ),
            {"user_id": user_id, "course_id": course_id, "yes": True},
        ).scalar() or 0
        # ``total_activities and`` only decides a course with nothing in its
        # activity list, and it is what makes that course lose the certificate.
        # With the term, ``0 and ...`` is falsy, the ``continue`` is skipped and
        # the DELETE below runs. Drop the term and ``0 >= 0`` is true, the
        # ``continue`` runs, and the certificate stays.
        #
        # Losing it is right: a course with no listed activities is never owed a
        # certificate in the first place. ``is_course_fully_completed`` returns
        # False there (``src/services/courses/certifications.py:426``) and so
        # does ``check_course_completion_and_create_certificate`` (``:471``).
        #
        # The verifier's ``empty_course:*`` rows hold this: as written the
        # certificate count is 0, and without the term it is 1.
        if total_activities and completed >= total_activities:
            continue
        bind.execute(
            sa.text(
                "DELETE FROM certificateuser WHERE user_id = :user_id "
                "AND certification_id IN ("
                "  SELECT id FROM certifications WHERE course_id = :course_id"
                ")"
            ),
            {"user_id": user_id, "course_id": course_id},
        )


def downgrade() -> None:
    # Empty on purpose, and it is a one-way door rather than merely awkward to
    # reverse (learnhouse#105). The upgrade rewrote `trailstep.complete` and
    # deleted `certificateuser` rows in place without recording which ones or
    # their prior values, so there is no faithful restore to write -- not a
    # hard one, none at all. Running `alembic downgrade` past this revision
    # succeeds and moves the version marker while leaving the corrected data
    # exactly as it is; only a backup predating the upgrade brings the old rows
    # back. See the module docstring for why nobody should want them.
    pass
