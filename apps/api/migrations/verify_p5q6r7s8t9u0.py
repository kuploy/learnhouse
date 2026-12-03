"""Verify the p5q6r7s8t9u0 data migration against a real PostgreSQL.

The revision corrects trail steps that say complete for an assignment the
learner failed. Correcting rows is the whole of what it does, so a passing
test suite says nothing about it: it has to be run against a database that
holds the damage.

This throws away a database and rebuilds it, so point it at a scratch one and
nothing else. Schema comes from ``SQLModel.metadata.create_all``, which is how
the app itself builds it (``src/core/events/database.py``). Alembic is then
stamped at the previous head, so ``upgrade head`` runs exactly one revision:
the one under test.

Run a scratch PostgreSQL, then run this::

    docker run -d --name lh-verify -p 55433:5432 \
        -e POSTGRES_USER=probe -e POSTGRES_PASSWORD=probe \
        -e POSTGRES_DB=probe postgres:16-alpine

    cd apps/api && python migrations/verify_p5q6r7s8t9u0.py

It prints one line per case and exits non-zero if any case is wrong. Override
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
import itertools
from datetime import datetime

from sqlalchemy import create_engine, text
from sqlmodel import SQLModel, Session

# Register every model, the way migrations/env.py does.
for root, dirs, files in os.walk("src/db"):
    rel = os.path.relpath(root, "src/db")
    base = "src.db" if rel == "." else "src.db." + rel.replace(os.sep, ".")
    for f in files:
        if f.endswith(".py") and f != "__init__.py":
            importlib.import_module(f"{base}.{f[:-3]}")

from src.db.organizations import Organization
from src.db.users import User
from src.db.courses.courses import Course
from src.db.courses.chapters import Chapter
from src.db.courses.activities import Activity, ActivityTypeEnum, ActivitySubTypeEnum
from src.db.courses.chapter_activities import ChapterActivity
from src.db.courses.assignments import (
    Assignment, AssignmentTask, AssignmentTaskTypeEnum, AssignmentUserSubmission,
    AssignmentUserSubmissionStatus, GradingTypeEnum,
)
from src.db.courses.certifications import Certifications, CertificateUser
from src.db.trails import Trail
from src.db.trail_runs import TrailRun
from src.db.trail_steps import TrailStep, TrailStepTypeEnum

URL = os.environ.get("VERIFY_DB_URL", "postgresql://probe:probe@localhost:55433/probe")
INI = os.environ.get("VERIFY_ALEMBIC_INI", "alembic.ini")
# migrations/env.py prefers this over whatever the ini says, so point both at
# the scratch database rather than letting a developer's own one win.
os.environ["LEARNHOUSE_SQL_CONNECTION_STRING"] = URL
NOW = str(datetime.now())
PREV_HEAD = "b2c3d4e5f8a9"

engine = create_engine(URL)
with engine.begin() as c:
    c.execute(text("DROP SCHEMA public CASCADE"))
    c.execute(text("CREATE SCHEMA public"))
# pgvector is not installed in the probe container and course_embedding has
# nothing to do with this migration.
for _t in ("course_embedding",):
    if _t in SQLModel.metadata.tables:
        SQLModel.metadata.remove(SQLModel.metadata.tables[_t])
SQLModel.metadata.create_all(engine)
print("schema created")

# ---------------------------------------------------------------- the fixture
# Five independent cases, each its own course + learner + certificate.
CASES = [
    # name,            grading_type,  max_grade, grade, status,    expect_complete, expect_cert
    ("fail",           "PERCENTAGE",  100,       20,    "GRADED",  False,           False),
    ("pass",           "PERCENTAGE",  100,       80,    "GRADED",  True,            True),
    ("zero_max",       "PERCENTAGE",  0,         0,     "GRADED",  True,            True),
    ("not_graded_yet", "PERCENTAGE",  100,       0,     "SUBMITTED", True,          True),
    ("letter_55",      "ALPHABET",    100,       55,    "GRADED",  False,           False),
    # Both letter types are judged at 60%, so both need a case: with only one
    # of them measured, dropping the other from _LETTER_GRADING_TYPES passes.
    ("gpa_55",         "GPA_SCALE",   100,       55,    "GRADED",  False,           False),
]

with Session(engine) as s:
    s.add(Organization(id=1, name="Probe", slug="probe", email="probe@example.invalid",
                       org_uuid="org_probe", creation_date=NOW, update_date=NOW))
    s.commit()

    for i, (name, gtype, maxg, grade, status, _, _) in enumerate(CASES, start=1):
        uid, cid, aid = i, i, i
        s.add(User(id=uid, username=f"u{uid}", first_name="P", last_name="Robe",
                   email=f"u{uid}@example.invalid", password="x", user_uuid=f"user_{uid}",
                   creation_date=NOW, update_date=NOW))
        s.add(Course(id=cid, name=name, description="", public=True, published=True,
                     open_to_contributors=False, org_id=1, course_uuid=f"course_{cid}",
                     creation_date=NOW, update_date=NOW))
        s.commit()
        s.add(Chapter(id=cid, name="ch", description="", org_id=1, course_id=cid,
                      chapter_uuid=f"chapter_{cid}", creation_date=NOW, update_date=NOW))
        s.add(Activity(id=aid, name="lab", activity_type=ActivityTypeEnum.TYPE_ASSIGNMENT,
                       activity_sub_type=ActivitySubTypeEnum.SUBTYPE_ASSIGNMENT_ANY,
                       content={}, published=True, org_id=1, course_id=cid,
                       activity_uuid=f"activity_{aid}", creation_date=NOW, update_date=NOW))
        s.commit()
        # The course has exactly this one activity, so a flipped step makes it
        # incomplete and the certificate re-count has to drop the certificate.
        s.add(ChapterActivity(order=1, chapter_id=cid, activity_id=aid, course_id=cid,
                              org_id=1, creation_date=NOW, update_date=NOW))
        s.add(Assignment(id=i, title=name, description="", due_date=NOW, published=True,
                         grading_type=GradingTypeEnum(gtype), org_id=1, course_id=cid,
                         chapter_id=cid, activity_id=aid, assignment_uuid=f"assignment_{i}",
                         creation_date=NOW, update_date=NOW))
        s.commit()
        s.add(AssignmentTask(id=i, title="t", description="", hint="",
                             assignment_type=AssignmentTaskTypeEnum.CUSTOM, contents={},
                             max_grade_value=maxg, assignment_id=i, org_id=1, course_id=cid,
                             chapter_id=cid, activity_id=aid,
                             assignment_task_uuid=f"task_{i}", creation_date=NOW, update_date=NOW))
        s.add(AssignmentUserSubmission(
            id=i, submission_status=AssignmentUserSubmissionStatus(status), grade=grade,
            user_id=uid, assignment_id=i, assignmentusersubmission_uuid=f"sub_{i}",
            creation_date=NOW, update_date=NOW))
        s.add(Trail(id=i, org_id=1, user_id=uid, trail_uuid=f"trail_{i}",
                    creation_date=NOW, update_date=NOW))
        s.commit()
        s.add(TrailRun(id=i, trail_id=i, course_id=cid, org_id=1, user_id=uid,
                       creation_date=NOW, update_date=NOW))
        s.commit()
        # The damage: complete=True whatever the grade says.
        s.add(TrailStep(id=i, complete=True, teacher_verified=False, grade="",
                        trailrun_id=i, trail_id=i, activity_id=aid, course_id=cid,
                        org_id=1, user_id=uid, creation_date=NOW, update_date=NOW))
        s.add(Certifications(id=i, certification_uuid=f"cert_{i}", course_id=cid,
                             config={}, creation_date=NOW, update_date=NOW))
        s.commit()
        s.add(CertificateUser(id=i, user_id=uid, certification_id=i,
                              user_certification_uuid=f"usercert_{i}",
                              created_at=NOW, updated_at=NOW))
        s.commit()
print(f"seeded {len(CASES)} cases")

# ------------------------------------------- cases the uniform five cannot see
# Every course above has exactly one activity and every learner exactly one
# certificate, so three things the migration does were never exercised: the
# re-count that spares a course still complete, the scoping of the DELETE to
# this course's certifications, and a second certificate held elsewhere.
_ids = itertools.count(100)


def mk_course(s, name):
    cid = next(_ids)
    s.add(Course(id=cid, name=name, description="", public=True, published=True,
                 open_to_contributors=False, org_id=1, course_uuid=f"course_{cid}",
                 creation_date=NOW, update_date=NOW))
    s.commit()
    s.add(Chapter(id=cid, name="ch", description="", org_id=1, course_id=cid,
                  chapter_uuid=f"chapter_{cid}", creation_date=NOW, update_date=NOW))
    s.commit()
    return cid


def mk_user(s):
    uid = next(_ids)
    s.add(User(id=uid, username=f"u{uid}", first_name="P", last_name="Robe",
               email=f"u{uid}@example.invalid", password="x", user_uuid=f"user_{uid}",
               creation_date=NOW, update_date=NOW))
    s.commit()
    return uid


def mk_activity(s, cid, listed_in_course=True):
    """listed_in_course=False leaves the activity out of chapteractivity, so the
    course's own activity list does not count it -- an activity dropped from a
    chapter while the learner's trail step survives (trailstep has no foreign
    key to chapteractivity)."""
    aid = next(_ids)
    s.add(Activity(id=aid, name="act", activity_type=ActivityTypeEnum.TYPE_ASSIGNMENT,
                   activity_sub_type=ActivitySubTypeEnum.SUBTYPE_ASSIGNMENT_ANY,
                   content={}, published=True, org_id=1, course_id=cid,
                   activity_uuid=f"activity_{aid}", creation_date=NOW, update_date=NOW))
    s.commit()
    if listed_in_course:
        s.add(ChapterActivity(order=1, chapter_id=cid, activity_id=aid, course_id=cid,
                              org_id=1, creation_date=NOW, update_date=NOW))
        s.commit()
    return aid


def mk_lab(s, cid, aid, uid, grade, max_grade=100, grading_type="PERCENTAGE",
           status="GRADED"):
    i = next(_ids)
    s.add(Assignment(id=i, title="lab", description="", due_date=NOW, published=True,
                     grading_type=GradingTypeEnum(grading_type), org_id=1, course_id=cid,
                     chapter_id=cid, activity_id=aid, assignment_uuid=f"assignment_{i}",
                     creation_date=NOW, update_date=NOW))
    s.commit()
    s.add(AssignmentTask(id=i, title="t", description="", hint="",
                         assignment_type=AssignmentTaskTypeEnum.CUSTOM, contents={},
                         max_grade_value=max_grade, assignment_id=i, org_id=1,
                         course_id=cid, chapter_id=cid, activity_id=aid,
                         assignment_task_uuid=f"task_{i}", creation_date=NOW,
                         update_date=NOW))
    s.add(AssignmentUserSubmission(
        id=i, submission_status=AssignmentUserSubmissionStatus(status), grade=grade,
        user_id=uid, assignment_id=i, assignmentusersubmission_uuid=f"sub_{i}",
        creation_date=NOW, update_date=NOW))
    s.commit()
    return i


def mk_submission(s, assignment_id, uid, grade, status="GRADED"):
    i = next(_ids)
    s.add(AssignmentUserSubmission(
        id=i, submission_status=AssignmentUserSubmissionStatus(status), grade=grade,
        user_id=uid, assignment_id=assignment_id,
        assignmentusersubmission_uuid=f"sub_{i}", creation_date=NOW, update_date=NOW))
    s.commit()
    return i


_runs = {}


def mk_step(s, uid, cid, aid, complete=True):
    if (uid, cid) not in _runs:
        tid = next(_ids)
        s.add(Trail(id=tid, org_id=1, user_id=uid, trail_uuid=f"trail_{tid}",
                    creation_date=NOW, update_date=NOW))
        s.commit()
        rid = next(_ids)
        s.add(TrailRun(id=rid, trail_id=tid, course_id=cid, org_id=1, user_id=uid,
                       creation_date=NOW, update_date=NOW))
        s.commit()
        _runs[(uid, cid)] = (tid, rid)
    tid, rid = _runs[(uid, cid)]
    sid = next(_ids)
    s.add(TrailStep(id=sid, complete=complete, teacher_verified=False, grade="",
                    trailrun_id=rid, trail_id=tid, activity_id=aid, course_id=cid,
                    org_id=1, user_id=uid, creation_date=NOW, update_date=NOW))
    s.commit()
    return sid


def mk_cert(s, cid, uid):
    kid = next(_ids)
    s.add(Certifications(id=kid, certification_uuid=f"cert_{kid}", course_id=cid,
                         config={}, creation_date=NOW, update_date=NOW))
    s.commit()
    s.add(CertificateUser(id=kid, user_id=uid, certification_id=kid,
                          user_certification_uuid=f"usercert_{kid}",
                          created_at=NOW, updated_at=NOW))
    s.commit()
    return kid


EXTRA = []  # (label, sql, params, want)

with Session(engine) as s:
    # 6. Two listed activities, one of them the failed lab. After the flip the
    #    course IS short of complete, so the certificate goes. This is the
    #    arithmetic a mixed course actually produces: one of two complete is
    #    not two of two.
    cid = mk_course(s, "two_activities_one_failed")
    uid = mk_user(s)
    a_fail = mk_activity(s, cid)
    a_read = mk_activity(s, cid)
    mk_lab(s, cid, a_fail, uid, grade=20)
    step_fail = mk_step(s, uid, cid, a_fail)
    step_read = mk_step(s, uid, cid, a_read)
    mk_cert(s, cid, uid)
    EXTRA += [
        ("mixed:failed step flips", "SELECT complete FROM trailstep WHERE id = :i",
         {"i": step_fail}, False),
        ("mixed:reading step untouched", "SELECT complete FROM trailstep WHERE id = :i",
         {"i": step_read}, True),
        ("mixed:certificate goes",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u", {"u": uid}, 0),
    ]

    # 7. The course's own activity list does not count the failed lab, and
    #    everything it does count is still complete. The re-count has to spare
    #    this certificate -- that is the guard the PR body promises.
    cid = mk_course(s, "course_still_complete")
    uid = mk_user(s)
    a1 = mk_activity(s, cid)
    a2 = mk_activity(s, cid)
    a_orphan = mk_activity(s, cid, listed_in_course=False)
    mk_lab(s, cid, a_orphan, uid, grade=10)
    mk_step(s, uid, cid, a1)
    mk_step(s, uid, cid, a2)
    step_orphan = mk_step(s, uid, cid, a_orphan)
    mk_cert(s, cid, uid)
    EXTRA += [
        ("spared:orphan step still flips", "SELECT complete FROM trailstep WHERE id = :i",
         {"i": step_orphan}, False),
        ("spared:certificate kept",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u", {"u": uid}, 1),
    ]

    # 8. One learner, two courses: a failed lab in the first, nothing wrong with
    #    the second. The DELETE is scoped to the first course's certifications,
    #    so only that certificate goes.
    uid = mk_user(s)
    bad = mk_course(s, "scoping_bad_course")
    a_bad = mk_activity(s, bad)
    mk_lab(s, bad, a_bad, uid, grade=5)
    mk_step(s, uid, bad, a_bad)
    cert_bad = mk_cert(s, bad, uid)
    good = mk_course(s, "scoping_good_course")
    a_good = mk_activity(s, good)
    mk_step(s, uid, good, a_good)
    cert_good = mk_cert(s, good, uid)
    EXTRA += [
        ("scoping:failed course loses its certificate",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u "
         "AND certification_id = :c", {"u": uid, "c": cert_bad}, 0),
        ("scoping:other course keeps its certificate",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u "
         "AND certification_id = :c", {"u": uid, "c": cert_good}, 1),
    ]

    # 9. Two learners on one lab: one failed it, one passed. Every rule here is
    #    scoped to a learner, and one learner per course cannot tell a correct
    #    scope from a missing one. The failing learner's grade must not reach
    #    the passing learner's step or certificate.
    cid = mk_course(s, "two_learners_one_lab")
    failer = mk_user(s)
    passer = mk_user(s)
    aid = mk_activity(s, cid)
    lab = mk_lab(s, cid, aid, failer, grade=15)
    mk_submission(s, lab, passer, grade=85)
    step_failer = mk_step(s, failer, cid, aid)
    step_passer = mk_step(s, passer, cid, aid)
    cert_failer = mk_cert(s, cid, failer)
    cert_passer = next(_ids)
    s.add(CertificateUser(id=cert_passer, user_id=passer,
                          certification_id=cert_failer,
                          user_certification_uuid=f"usercert_{cert_passer}",
                          created_at=NOW, updated_at=NOW))
    s.commit()
    EXTRA += [
        ("learners:the failing step flips",
         "SELECT complete FROM trailstep WHERE id = :i", {"i": step_failer}, False),
        ("learners:the passing step is untouched",
         "SELECT complete FROM trailstep WHERE id = :i", {"i": step_passer}, True),
        ("learners:the failing learner loses the certificate",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u", {"u": failer}, 0),
        ("learners:the passing learner keeps it",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u", {"u": passer}, 1),
    ]

    # 10. A course with nothing in its activity list at all. This is the case
    #     the ``total_activities and`` term in the re-count guard decides, and
    #     the only one that tells the two branches apart. As written the term
    #     makes ``0 and ...`` falsy, the ``continue`` is skipped and the
    #     certificate goes -- which is right, because a course with no listed
    #     activities is never owed one. Drop the term and ``0 >= 0`` is true,
    #     the ``continue`` runs, and the certificate stays.
    cid = mk_course(s, "course_with_no_listed_activities")
    uid = mk_user(s)
    a_unlisted = mk_activity(s, cid, listed_in_course=False)
    mk_lab(s, cid, a_unlisted, uid, grade=10)
    step_unlisted = mk_step(s, uid, cid, a_unlisted)
    mk_cert(s, cid, uid)
    EXTRA += [
        ("empty_course:the failed step flips",
         "SELECT complete FROM trailstep WHERE id = :i",
         {"i": step_unlisted}, False),
        ("empty_course:the certificate goes",
         "SELECT COUNT(*) FROM certificateuser WHERE user_id = :u", {"u": uid}, 0),
    ]

print(f"seeded {len(EXTRA)} extra assertions")

# ------------------------------------------------------- run only the revision
from alembic import command
from alembic.config import Config

cfg = Config(INI)
cfg.set_main_option("sqlalchemy.url", URL)
command.stamp(cfg, PREV_HEAD)
command.upgrade(cfg, "head")

# ---------------------------------------------------------------- assertions
failures = []
with engine.connect() as c:
    for i, (name, _, _, _, _, want_complete, want_cert) in enumerate(CASES, start=1):
        got_complete = c.execute(
            text("SELECT complete FROM trailstep WHERE id = :i"), {"i": i}).scalar()
        got_cert = c.execute(
            text("SELECT COUNT(*) FROM certificateuser WHERE user_id = :u"), {"u": i}).scalar()
        ok_c = got_complete is want_complete
        ok_k = (got_cert > 0) is want_cert
        print(f"{'ok  ' if ok_c and ok_k else 'FAIL'} {name:<16} "
              f"complete={got_complete} (want {want_complete})  "
              f"certificates={got_cert} (want {'1' if want_cert else '0'})")
        if not (ok_c and ok_k):
            failures.append(name)

with engine.connect() as c:
    for label, sql, params, want in EXTRA:
        got = c.execute(text(sql), params).scalar()
        ok = got == want
        print(f"{'ok  ' if ok else 'FAIL'} {label:<45} got={got} (want {want})")
        if not ok:
            failures.append(label)

print("\nALL CASES PASS" if not failures else f"\nFAILURES: {failures}")
sys.exit(1 if failures else 0)
