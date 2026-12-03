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

print("\nALL CASES PASS" if not failures else f"\nFAILURES: {failures}")
sys.exit(1 if failures else 0)
