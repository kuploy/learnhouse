"""
A failed assignment must not finish its activity, and so must not earn a
certificate.

Before this suite's fix, ``create_assignment_submission`` marked the activity
complete the moment a learner pressed submit, and nothing ever looked at the
grade again. ``check_course_completion_and_create_certificate`` counts
completed activities, so a learner who failed every graded assignment in a
course was handed the course certificate.

The runs here are built on the Academy's own shape -- a course of eight
activities, each one a graded assignment standing in for a lab -- and are
driven through the real submission and grading functions, not by writing
TrailStep rows by hand. Marking the eight steps complete directly would yield
a certificate and prove nothing.

Covered:
- a learner who fails every lab holds no certificate;
- the same learner, passing afterwards, holds one;
- a learner who passes every lab but never marks a reading activity done
  still holds none (true before the fix, and it has to stay true);
- the step itself: submitting leaves a graded activity incomplete, a pass
  completes it, a later fail un-completes it;
- an assignment with nothing to grade still completes on submission, because
  no grade could ever complete it;
- a failing re-grade pulls a certificate an earlier pass had earned.
"""

from datetime import datetime
from unittest.mock import AsyncMock, patch

from sqlmodel import select

from src.db.courses.activities import (
    Activity,
    ActivitySubTypeEnum,
    ActivityTypeEnum,
)
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.assignments import (
    Assignment,
    AssignmentTask,
    AssignmentTaskSubmission,
    AssignmentTaskTypeEnum,
    AssignmentUserSubmission,
    AssignmentUserSubmissionStatus,
    GradingTypeEnum,
)
from src.db.courses.certifications import CertificateUser, Certifications
from src.db.trail_steps import TrailStep
from src.db.trail_runs import TrailRun
from src.db.trails import Trail
from src.db.user_organizations import UserOrganization
from src.db.users import APITokenUser, PublicUser, User
from src.services.courses.activities.assignments import (
    _apply_grade_and_finalize,
    create_assignment_submission,
)

_PATCH_TRAIL_PRESENCE = "src.services.courses.activities.assignments.check_trail_presence"
_PATCH_TRACK = "src.services.courses.activities.assignments.track"
_PATCH_DISPATCH = "src.services.courses.activities.assignments.dispatch_webhooks"

LAB_COUNT = 8


def _token(org_id):
    """An API token with create rights, so the learner's submission needs no session."""
    return APITokenUser(
        id=1,
        user_uuid="apitoken_completion_test",
        username="api_token",
        org_id=org_id,
        rights={
            "assignments": {
                "action_create": True,
                "action_read": True,
                "action_update": True,
                "action_delete": True,
            }
        },
        token_name="Completion Test Token",
        created_by_user_id=1,
    )


async def _add_activity(db, org, course, chapter, *, index, name):
    activity = Activity(
        name=name,
        activity_type=ActivityTypeEnum.TYPE_DYNAMIC,
        activity_sub_type=ActivitySubTypeEnum.SUBTYPE_DYNAMIC_PAGE,
        content={"type": "doc", "content": []},
        published=True,
        org_id=org.id,
        course_id=course.id,
        activity_uuid=f"activity_completion_{index}",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(activity)
    await db.commit()
    await db.refresh(activity)
    db.add(
        ChapterActivity(
            order=index,
            chapter_id=chapter.id,
            activity_id=activity.id,
            course_id=course.id,
            org_id=org.id,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
    )
    await db.commit()
    return activity


async def _add_lab(db, org, course, chapter, *, index, max_grade_value=100):
    """One lab: an activity, an assignment on it, and a single task worth points."""
    activity = await _add_activity(db, org, course, chapter, index=index, name=f"Lab {index}")
    assignment = Assignment(
        title=f"Lab {index}",
        description="x",
        due_date="2030-01-01",
        published=True,
        grading_type=GradingTypeEnum.NUMERIC,
        auto_grading=False,
        org_id=org.id,
        course_id=course.id,
        chapter_id=chapter.id,
        activity_id=activity.id,
        assignment_uuid=f"assignment_completion_{index}",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(assignment)
    await db.commit()
    await db.refresh(assignment)

    task = AssignmentTask(
        title="Checker",
        description="x",
        hint="",
        reference_file=None,
        assignment_type=AssignmentTaskTypeEnum.CUSTOM,
        contents={"kuploy_lab": f"lab_{index}"},
        max_grade_value=max_grade_value,
        assignment_id=assignment.id,
        org_id=org.id,
        course_id=course.id,
        chapter_id=chapter.id,
        activity_id=activity.id,
        assignment_task_uuid=f"assignmenttask_completion_{index}",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return assignment, task, activity


async def _certification(db, course):
    certification = Certifications(
        course_id=course.id,
        config={},
        certification_uuid="certification_completion_test",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(certification)
    await db.commit()
    await db.refresh(certification)
    return certification


async def _classmate(db, org, user_role):
    """
    A second learner in the same org and course.

    Every rule this change adds is scoped to one learner, and a fixture with a
    single learner cannot tell a correct scope from a missing one.
    """
    user = User(
        username="classmate",
        first_name="Class",
        last_name="Mate",
        email="classmate@test.com",
        password="hashed_password",
        user_uuid="user_classmate",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    db.add(
        UserOrganization(
            user_id=user.id,
            org_id=org.id,
            role_id=user_role.id,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
    )
    await db.commit()
    return PublicUser(
        id=user.id,
        username=user.username,
        first_name=user.first_name,
        last_name=user.last_name,
        email=user.email,
        user_uuid=user.user_uuid,
    )


async def _trail(db, org, user):
    trail = Trail(
        org_id=org.id,
        user_id=user.id,
        trail_uuid="trail_completion_test",
        creation_date=str(datetime.now()),
        update_date=str(datetime.now()),
    )
    db.add(trail)
    await db.commit()
    await db.refresh(trail)
    return trail


async def _submit(db, mock_request, org, trail, assignment, learner):
    """The learner submits, through the real endpoint function."""
    with patch(_PATCH_TRAIL_PRESENCE, new_callable=AsyncMock, return_value=trail), \
         patch(_PATCH_TRACK, new_callable=AsyncMock), \
         patch(_PATCH_DISPATCH, new_callable=AsyncMock):
        return await create_assignment_submission(
            mock_request,
            assignment.assignment_uuid,
            _token(org.id),
            db,
            on_behalf_of_user_id=learner.id,
        )


async def _grade(db, mock_request, course, assignment, task, learner, *, awarded):
    """A teacher grades the learner's one task at ``awarded`` points."""
    submission = (
        await db.execute(
            select(AssignmentUserSubmission).where(
                AssignmentUserSubmission.assignment_id == assignment.id,
                AssignmentUserSubmission.user_id == learner.id,
            )
        )
    ).scalars().first()

    task_submission = (
        await db.execute(
            select(AssignmentTaskSubmission).where(
                AssignmentTaskSubmission.assignment_task_id == task.id,
                AssignmentTaskSubmission.user_id == learner.id,
            )
        )
    ).scalars().first()
    if task_submission is None:
        task_submission = AssignmentTaskSubmission(
            assignment_task_submission_uuid=f"ats_completion_{task.id}",
            task_submission={"result": "recorded"},
            grade=awarded,
            manually_graded=True,
            task_submission_grade_feedback="",
            assignment_type=AssignmentTaskTypeEnum.CUSTOM,
            user_id=learner.id,
            activity_id=task.activity_id,
            course_id=task.course_id,
            chapter_id=task.chapter_id,
            assignment_task_id=task.id,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
    else:
        task_submission.grade = awarded
        task_submission.manually_graded = True
    db.add(task_submission)
    await db.commit()

    with patch(_PATCH_DISPATCH, new_callable=AsyncMock):
        return await _apply_grade_and_finalize(
            request=mock_request,
            assignment=assignment,
            course=course,
            user_id=learner.id,
            assignment_user_submission=submission,
            db_session=db,
        )


async def _step(db, activity, learner):
    return (
        await db.execute(
            select(TrailStep).where(
                TrailStep.activity_id == activity.id,
                TrailStep.user_id == learner.id,
            )
        )
    ).scalars().first()


async def _steps(db, activity, learner):
    return (
        await db.execute(
            select(TrailStep).where(
                TrailStep.activity_id == activity.id,
                TrailStep.user_id == learner.id,
            )
        )
    ).scalars().all()


async def _certificates(db, learner):
    return (
        await db.execute(
            select(CertificateUser).where(CertificateUser.user_id == learner.id)
        )
    ).scalars().all()


class TestTheAcademysEightLabCourse:
    async def test_failing_every_lab_earns_no_certificate(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        await _certification(db, course)
        trail = await _trail(db, org, regular_user)
        labs = [
            await _add_lab(db, org, course, chapter, index=i)
            for i in range(1, LAB_COUNT + 1)
        ]

        for assignment, task, _ in labs:
            await _submit(db, mock_request, org, trail, assignment, regular_user)
            await _grade(
                db, mock_request, course, assignment, task, regular_user, awarded=10
            )

        # Eight labs submitted and graded, every one of them failed.
        for _, _, activity in labs:
            step = await _step(db, activity, regular_user)
            assert step is not None
            assert step.complete is False

        assert await _certificates(db, regular_user) == []

    async def test_passing_afterwards_earns_the_certificate(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        await _certification(db, course)
        trail = await _trail(db, org, regular_user)
        labs = [
            await _add_lab(db, org, course, chapter, index=i)
            for i in range(1, LAB_COUNT + 1)
        ]

        for assignment, task, _ in labs:
            await _submit(db, mock_request, org, trail, assignment, regular_user)
            await _grade(
                db, mock_request, course, assignment, task, regular_user, awarded=10
            )
        assert await _certificates(db, regular_user) == []

        # The same learner is re-graded a pass on every lab.
        for assignment, task, _ in labs:
            await _grade(
                db, mock_request, course, assignment, task, regular_user, awarded=90
            )

        for _, _, activity in labs:
            assert (await _step(db, activity, regular_user)).complete is True
        assert len(await _certificates(db, regular_user)) == 1

    async def test_an_unread_reading_activity_still_withholds_it(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        """
        Seven labs passed and one reading activity never marked done. The
        course is not finished, so there is no certificate -- which was already
        true before completion started reading the grade, and has to stay true.
        """
        await _certification(db, course)
        trail = await _trail(db, org, regular_user)
        labs = [
            await _add_lab(db, org, course, chapter, index=i)
            for i in range(1, LAB_COUNT)
        ]
        await _add_activity(
            db, org, course, chapter, index=LAB_COUNT, name="Read this first"
        )

        for assignment, task, _ in labs:
            await _submit(db, mock_request, org, trail, assignment, regular_user)
            await _grade(
                db, mock_request, course, assignment, task, regular_user, awarded=90
            )

        for _, _, activity in labs:
            assert (await _step(db, activity, regular_user)).complete is True
        assert await _certificates(db, regular_user) == []


class TestTheStepFollowsTheGrade:
    async def test_submitting_a_graded_assignment_does_not_complete_it(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        trail = await _trail(db, org, regular_user)
        assignment, _, activity = await _add_lab(db, org, course, chapter, index=1)

        await _submit(db, mock_request, org, trail, assignment, regular_user)

        step = await _step(db, activity, regular_user)
        assert step is not None
        assert step.complete is False

    async def test_a_pass_completes_it_and_a_later_fail_takes_it_back(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        trail = await _trail(db, org, regular_user)
        assignment, task, activity = await _add_lab(db, org, course, chapter, index=1)

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=90
        )
        assert (await _step(db, activity, regular_user)).complete is True

        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=10
        )
        assert (await _step(db, activity, regular_user)).complete is False

    async def test_a_step_on_a_second_trail_flips_too(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        """
        One learner can hold several steps for one activity. Trail carries only
        an index on (user, org), no unique constraint, so a second trail for
        the same learner is permitted -- and the trail service's racy
        check-then-insert produces one. Each trail brings its own run, and each
        run its own step for the same activity.

        A fail has to clear every one of them, because the certificate check
        counts DISTINCT activity ids with no run filter -- so a single leftover
        saying complete keeps this activity counted as finished and hands the
        certificate straight back.

        In production the reach is wider still. TrailRun and TrailStep both
        declare unique constraints, and the model comments on both say a
        migration is still needed to apply them; no migration ever did, so
        duplicates within one trail are reachable there too. This test cannot
        show that part: the suite builds its schema from the models, so it does
        have both constraints.
        """
        trail = await _trail(db, org, regular_user)
        assignment, task, activity = await _add_lab(db, org, course, chapter, index=1)

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=90
        )
        first = await _step(db, activity, regular_user)
        assert first.complete is True

        second_trail = await _trail(db, org, regular_user)
        assert second_trail.id != first.trail_id

        second_run = TrailRun(
            trail_id=second_trail.id,
            course_id=course.id,
            org_id=org.id,
            user_id=regular_user.id,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(second_run)
        await db.commit()
        await db.refresh(second_run)
        assert second_run.id != first.trailrun_id

        duplicate = TrailStep(
            complete=True,
            teacher_verified=False,
            grade="",
            trailrun_id=second_run.id,
            trail_id=first.trail_id,
            activity_id=activity.id,
            course_id=course.id,
            org_id=org.id,
            user_id=regular_user.id,
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(duplicate)
        await db.commit()
        assert len(await _steps(db, activity, regular_user)) == 2

        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=10
        )

        steps = await _steps(db, activity, regular_user)
        assert len(steps) == 2
        assert [step.complete for step in steps] == [False, False]
        assert await _certificates(db, regular_user) == []

    async def test_resubmitting_after_a_pass_un_completes_it_again(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        """
        A learner whose submission is back in a reusable state and who submits
        again has work nobody has graded yet, so the activity is not finished
        -- even though the previous attempt passed.
        """
        trail = await _trail(db, org, regular_user)
        assignment, task, activity = await _add_lab(db, org, course, chapter, index=1)

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=90
        )
        assert (await _step(db, activity, regular_user)).complete is True

        submission = (
            await db.execute(
                select(AssignmentUserSubmission).where(
                    AssignmentUserSubmission.assignment_id == assignment.id,
                    AssignmentUserSubmission.user_id == regular_user.id,
                )
            )
        ).scalars().first()
        submission.submission_status = AssignmentUserSubmissionStatus.PENDING
        db.add(submission)
        await db.commit()

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        assert (await _step(db, activity, regular_user)).complete is False

    async def test_nothing_to_grade_still_completes_on_submission(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        """
        An assignment whose tasks carry no points can never be passed: a zero
        denominator is 0%, which is a fail for everyone. Completion has to come
        from the submission, or such an activity would never finish at all.
        """
        trail = await _trail(db, org, regular_user)
        assignment, task, activity = await _add_lab(
            db, org, course, chapter, index=1, max_grade_value=0
        )

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        assert (await _step(db, activity, regular_user)).complete is True

        # And grading it leaves that alone, rather than reading its 0% as a fail.
        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=0
        )
        assert (await _step(db, activity, regular_user)).complete is True


class TestTheAutoGradedPath:
    """
    An auto-graded assignment grades itself inside
    ``create_assignment_submission``. That used to force the step complete
    straight after grading it, which would hand back exactly the completion
    the grade had just refused.
    """

    async def _auto_lab(self, db, org, course, chapter, learner, *, answer):
        activity = await _add_activity(
            db, org, course, chapter, index=1, name="Auto lab"
        )
        assignment = Assignment(
            title="Auto lab",
            description="x",
            due_date="2030-01-01",
            published=True,
            grading_type=GradingTypeEnum.NUMERIC,
            auto_grading=True,
            org_id=org.id,
            course_id=course.id,
            chapter_id=chapter.id,
            activity_id=activity.id,
            assignment_uuid="assignment_completion_auto",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(assignment)
        await db.commit()
        await db.refresh(assignment)

        task = AssignmentTask(
            title="Q1",
            description="What is 2+2?",
            hint="",
            reference_file=None,
            assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
            contents={"correct_answers": ["4"], "match_mode": "exact"},
            max_grade_value=100,
            assignment_id=assignment.id,
            org_id=org.id,
            course_id=course.id,
            chapter_id=chapter.id,
            activity_id=activity.id,
            assignment_task_uuid="assignmenttask_completion_auto",
            creation_date=str(datetime.now()),
            update_date=str(datetime.now()),
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)

        # The learner's answer is already stored: the tasks are persisted as
        # they work through them, before they press submit.
        db.add(
            AssignmentTaskSubmission(
                assignment_task_submission_uuid="ats_completion_auto",
                task_submission={"answer": answer},
                grade=0,
                manually_graded=False,
                task_submission_grade_feedback="",
                assignment_type=AssignmentTaskTypeEnum.SHORT_ANSWER,
                user_id=learner.id,
                activity_id=activity.id,
                course_id=course.id,
                chapter_id=chapter.id,
                assignment_task_id=task.id,
                creation_date=str(datetime.now()),
                update_date=str(datetime.now()),
            )
        )
        await db.commit()
        return assignment, activity

    async def test_a_wrong_answer_leaves_the_activity_incomplete(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        trail = await _trail(db, org, regular_user)
        assignment, activity = await self._auto_lab(
            db, org, course, chapter, regular_user, answer="5"
        )

        await _submit(db, mock_request, org, trail, assignment, regular_user)

        assert (await _step(db, activity, regular_user)).complete is False

    async def test_a_right_answer_completes_it(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        trail = await _trail(db, org, regular_user)
        assignment, activity = await self._auto_lab(
            db, org, course, chapter, regular_user, answer="4"
        )

        await _submit(db, mock_request, org, trail, assignment, regular_user)

        assert (await _step(db, activity, regular_user)).complete is True


class TestAFailingRegradePullsTheCertificate:
    async def test_certificate_is_revoked_when_the_only_lab_is_failed_on_regrade(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        await _certification(db, course)
        trail = await _trail(db, org, regular_user)
        assignment, task, activity = await _add_lab(db, org, course, chapter, index=1)

        await _submit(db, mock_request, org, trail, assignment, regular_user)
        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=90
        )
        assert len(await _certificates(db, regular_user)) == 1

        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=10
        )
        assert (await _step(db, activity, regular_user)).complete is False
        assert await _certificates(db, regular_user) == []

    async def test_only_the_failing_learner_loses_anything(
        self, db, org, course, chapter, regular_user, user_role, mock_request
    ):
        """
        Two learners pass the same lab, then one is re-graded down.

        The one who failed loses the step and the certificate. The one who did
        not keeps both. Every rule this change adds is scoped to one learner,
        and with a single learner in the fixture a missing scope reads exactly
        like a correct one.
        """
        classmate = await _classmate(db, org, user_role)
        await _certification(db, course)
        assignment, task, activity = await _add_lab(db, org, course, chapter, index=1)

        for learner in (regular_user, classmate):
            trail = await _trail(db, org, learner)
            await _submit(db, mock_request, org, trail, assignment, learner)
            await _grade(
                db, mock_request, course, assignment, task, learner, awarded=90
            )
            assert (await _step(db, activity, learner)).complete is True
            assert len(await _certificates(db, learner)) == 1

        await _grade(
            db, mock_request, course, assignment, task, regular_user, awarded=10
        )

        assert (await _step(db, activity, regular_user)).complete is False
        assert await _certificates(db, regular_user) == []
        assert (await _step(db, activity, classmate)).complete is True
        assert len(await _certificates(db, classmate)) == 1

    async def test_a_fail_cannot_reach_a_classmates_certificate(
        self, db, org, course, chapter, regular_user, user_role, mock_request
    ):
        """
        The learner being re-graded holds no certificate at all, and a
        classmate who finished the course holds the only one there is.

        Nothing may be deleted. This is the case that settles the learner
        scope on its own: with one certificate in the course and it belonging
        to someone else, a revocation that forgets whose certificate it is
        deletes that one, whatever order the rows happen to sit in.
        """
        classmate = await _classmate(db, org, user_role)
        await _certification(db, course)
        first, first_task, first_activity = await _add_lab(
            db, org, course, chapter, index=1
        )
        second, second_task, _ = await _add_lab(db, org, course, chapter, index=2)

        # The classmate finishes both labs, so the course is complete for them.
        classmate_trail = await _trail(db, org, classmate)
        for assignment, task in ((first, first_task), (second, second_task)):
            await _submit(db, mock_request, org, classmate_trail, assignment, classmate)
            await _grade(
                db, mock_request, course, assignment, task, classmate, awarded=90
            )
        assert len(await _certificates(db, classmate)) == 1

        # The learner passes only the first lab, so no certificate is owed.
        trail = await _trail(db, org, regular_user)
        await _submit(db, mock_request, org, trail, first, regular_user)
        await _grade(
            db, mock_request, course, first, first_task, regular_user, awarded=90
        )
        assert await _certificates(db, regular_user) == []

        await _grade(
            db, mock_request, course, first, first_task, regular_user, awarded=10
        )

        assert (await _step(db, first_activity, regular_user)).complete is False
        assert await _certificates(db, regular_user) == []
        assert len(await _certificates(db, classmate)) == 1

    async def test_a_fail_leaves_the_learners_other_activities_alone(
        self, db, org, course, chapter, regular_user, mock_request
    ):
        """
        Failing one lab un-completes that lab, and nothing else the learner
        has finished.
        """
        await _certification(db, course)
        trail = await _trail(db, org, regular_user)
        first, first_task, first_activity = await _add_lab(
            db, org, course, chapter, index=1
        )
        second, second_task, second_activity = await _add_lab(
            db, org, course, chapter, index=2
        )

        for assignment, task in ((first, first_task), (second, second_task)):
            await _submit(db, mock_request, org, trail, assignment, regular_user)
            await _grade(
                db, mock_request, course, assignment, task, regular_user, awarded=90
            )
        assert len(await _certificates(db, regular_user)) == 1

        await _grade(
            db, mock_request, course, first, first_task, regular_user, awarded=10
        )

        assert (await _step(db, first_activity, regular_user)).complete is False
        assert (await _step(db, second_activity, regular_user)).complete is True
        assert await _certificates(db, regular_user) == []
