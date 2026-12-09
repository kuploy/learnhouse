"""Verify s9t0u1v2w3x4 -- the two trail unique constraints -- against PostgreSQL.

No test suite can say anything about this revision. The constraints are
model-declared, so every test database has them already and cannot hold the
duplicate rows the revision exists to clear. Only a database that looks like a
migrated install can: ``create_all``, then both constraints dropped, which is
exactly the state the live ones are in (learnhouse#104).

This throws away a database and rebuilds it, so point it at a scratch one and
nothing else.

What it builds and what it then requires:

* Two ``trailrun`` rows for one (trail, course, user), each with steps, one of
  them with a step for an activity the other also has. The finished enrolment
  is deliberately the HIGHER id, so a dedupe that keeps the lowest id fails
  here: ``admin.py:2421`` counts STATUS_COMPLETED runs for the operator, and
  that figure must not drop. After the upgrade: one run left, the completed
  one; every activity still has a step on it; and the step that says
  ``complete`` is the one that survived the collision.
* A third run for a different user, with its own step, which must be untouched.
* Three colliding steps on one run, one of them complete: one left, the
  complete one.
* A pair of steps that only ``teacher_verified`` separates, where the
  unverified one has the later ``update_date``: the verified one survives.
  Without that ORDER BY term the other wins, which is what makes the term
  measurable rather than decorative.
* Then both constraints are required to exist and to refuse a duplicate insert
  -- the point of the whole revision, and the thing a passing dedupe says
  nothing about.
* And the upgrade is run a second time over its own output, which must change
  nothing, and the downgrade is required to drop both constraints and to run
  twice without raising.

Foreign-key triggers are off while the rows go in, so the fixture needs no
parent rows. They are back on before alembic runs, because the cascade from
``trailrun`` to ``trailstep`` is the reason the revision moves the steps before
deleting the run -- with triggers off, a revision missing that step would pass.

Run a scratch PostgreSQL, then run this::

    docker run -d --name lh-verify-idx -p 55435:5432 \
        -e POSTGRES_USER=probe -e POSTGRES_PASSWORD=probe \
        -e POSTGRES_DB=probe postgres:16-alpine

    cd apps/api && python migrations/verify_s9t0u1v2w3x4.py

One line per phase, non-zero exit if anything is wrong. Override the database
with VERIFY_DB_URL and the alembic config with VERIFY_ALEMBIC_INI.
"""
import os
import sys

os.environ.setdefault(
    "LEARNHOUSE_AUTH_JWT_SECRET_KEY", "verify-only-secret-at-least-32-characters"
)
API = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, API)
os.chdir(API)

import importlib

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel

for root, dirs, files in os.walk("src/db"):
    rel = os.path.relpath(root, "src/db")
    base = "src.db" if rel == "." else "src.db." + rel.replace(os.sep, ".")
    for f in files:
        if f.endswith(".py") and f != "__init__.py":
            importlib.import_module(f"{base}.{f[:-3]}")

URL = os.environ.get("VERIFY_DB_URL", "postgresql://probe:probe@localhost:55435/probe")
INI = os.environ.get("VERIFY_ALEMBIC_INI", "alembic.ini")
os.environ["LEARNHOUSE_SQL_CONNECTION_STRING"] = URL
PREV_HEAD = "r8s9t0u1v2w3"
REVISION = "s9t0u1v2w3x4"
UQ_RUN = "uq_trailrun_trail_course_user"
UQ_STEP = "uq_trailstep_run_activity_user"

engine = create_engine(URL)
for _t in ("course_embedding",):
    if _t in SQLModel.metadata.tables:
        SQLModel.metadata.remove(SQLModel.metadata.tables[_t])

failures = []


def constraints():
    with engine.begin() as c:
        return {
            r[0]
            for r in c.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conname IN (:a, :b)"
                ),
                {"a": UQ_RUN, "b": UQ_STEP},
            )
        }


def rows(sql, **params):
    with engine.begin() as c:
        return [tuple(r) for r in c.execute(text(sql), params)]


def build():
    """A migrated install's shape, with the duplicates a live one has."""
    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    SQLModel.metadata.create_all(engine)
    with engine.begin() as c:
        # The state every migrated database is in: the models declare them, no
        # migration ever created them.
        c.execute(text(f'ALTER TABLE trailrun DROP CONSTRAINT "{UQ_RUN}"'))
        c.execute(text(f'ALTER TABLE trailstep DROP CONSTRAINT "{UQ_STEP}"'))
        c.execute(text("ALTER TABLE trailrun DISABLE TRIGGER ALL"))
        c.execute(text("ALTER TABLE trailstep DISABLE TRIGGER ALL"))
        # Runs 1 and 2 are the same (trail, course, user); run 3 is another
        # user. Run 2 is the finished enrolment AND the higher id, so a dedupe
        # that keeps the lowest id turns a completed enrolment into an
        # in-progress one -- which is what `admin.py:2421` counts.
        for rid, user, status in (
            (1, 7, "STATUS_IN_PROGRESS"),
            (2, 7, "STATUS_COMPLETED"),
            (3, 8, "STATUS_IN_PROGRESS"),
        ):
            c.execute(
                text(
                    "INSERT INTO trailrun (id, status, trail_id, course_id, org_id,"
                    " user_id, creation_date, update_date) VALUES (:id, :st, 1, 1,"
                    " 1, :u, '2026-01-01 00:00:00.000000',"
                    " '2026-01-01 00:00:00.000000')"
                ),
                {"id": rid, "u": user, "st": status},
            )
        # (step id, run, activity, user, complete, teacher_verified, update_date)
        steps = [
            (10, 1, 100, 7, False, False, "2026-01-01 00:00:00.000000"),
            (11, 1, 101, 7, False, False, "2026-01-01 00:00:00.000000"),
            # run 2 carries a step for activity 100 too, and this is the one
            # that says complete. After the runs merge, 10 and 12 collide.
            (12, 2, 100, 7, True, False, "2026-02-01 00:00:00.000000"),
            (13, 2, 102, 7, False, False, "2026-01-01 00:00:00.000000"),
            # another user's run, untouched by any of it
            (14, 3, 100, 8, True, False, "2026-01-01 00:00:00.000000"),
            # three on one run and one activity; 16 is the complete one and is
            # neither the lowest id nor the latest update_date
            (15, 3, 103, 8, False, False, "2026-03-01 00:00:00.000000"),
            (16, 3, 103, 8, True, False, "2026-01-01 00:00:00.000000"),
            (17, 3, 103, 8, False, False, "2026-04-01 00:00:00.000000"),
            # a pair that only `teacher_verified` separates: equal on
            # `complete`, and 19 is both the lower id's loser on update_date
            # and the one a teacher signed off. Without that term 18 wins on
            # update_date, so this is what pins it.
            (18, 3, 104, 8, True, False, "2026-05-01 00:00:00.000000"),
            (19, 3, 104, 8, True, True, "2026-01-01 00:00:00.000000"),
        ]
        for sid, run, act, user, complete, verified, upd in steps:
            c.execute(
                text(
                    "INSERT INTO trailstep (id, complete, teacher_verified, grade,"
                    " trailrun_id, trail_id, activity_id, course_id, org_id,"
                    " user_id, creation_date, update_date) VALUES (:id, :c, :tv,"
                    " '', :run, 1, :act, 1, 1, :u,"
                    " '2026-01-01 00:00:00.000000', :upd)"
                ),
                {
                    "id": sid,
                    "c": complete,
                    "tv": verified,
                    "run": run,
                    "act": act,
                    "u": user,
                    "upd": upd,
                },
            )
        c.execute(text("ALTER TABLE trailrun ENABLE TRIGGER ALL"))
        c.execute(text("ALTER TABLE trailstep ENABLE TRIGGER ALL"))


from alembic import command
from alembic.config import Config

cfg = Config(INI)
cfg.set_main_option("sqlalchemy.url", URL)

build()
print(
    f"a migrated install rebuilt: {len(rows('SELECT id FROM trailrun'))} runs, "
    f"{len(rows('SELECT id FROM trailstep'))} steps, "
    f"{len(constraints())} of the 2 constraints present"
)

command.stamp(cfg, PREV_HEAD)
command.upgrade(cfg, "head")

runs = sorted(rows("SELECT id, status::text FROM trailrun"))
if runs != [(2, "STATUS_COMPLETED"), (3, "STATUS_IN_PROGRESS")]:
    failures.append(
        f"runs left: {runs}, want [(2, 'STATUS_COMPLETED'), (3, "
        f"'STATUS_IN_PROGRESS')] -- the finished enrolment survives even though "
        f"it is the higher id, because admin.py:2421 counts it"
    )

# Every activity the learner had a step for still has one, on the kept run.
kept = sorted(rows("SELECT activity_id, complete FROM trailstep WHERE trailrun_id = 2"))
if kept != [(100, True), (101, False), (102, False)]:
    failures.append(
        f"the kept run's steps are {kept}, want [(100, True), (101, False), "
        f"(102, False)]: the steps of the run that went have to arrive, and the "
        f"complete row has to win the collision"
    )

other = sorted(rows("SELECT activity_id, complete FROM trailstep WHERE trailrun_id = 3"))
if other != [(100, True), (103, True), (104, True)]:
    failures.append(
        f"the other learner's run holds {other}, want [(100, True), (103, True), "
        f"(104, True)]"
    )

surviving = sorted(r[0] for r in rows("SELECT id FROM trailstep WHERE activity_id = 103"))
if surviving != [16]:
    failures.append(
        f"of the three colliding steps, {surviving} survived; want [16], the one "
        f"that says complete -- not the lowest id (15) and not the latest "
        f"update_date (17)"
    )

verified = sorted(r[0] for r in rows("SELECT id FROM trailstep WHERE activity_id = 104"))
if verified != [19]:
    failures.append(
        f"of the pair only teacher_verified separates, {verified} survived; want "
        f"[19], the one a teacher signed off -- 18 is the later update_date and "
        f"the lower id, so without that term it would win"
    )
print(
    f"after the upgrade: runs {runs}, the kept run's steps {kept}, "
    f"activity 103 left with {surviving}, activity 104 with {verified}"
)

have = constraints()
if have != {UQ_RUN, UQ_STEP}:
    failures.append(f"constraints after the upgrade: {sorted(have)}")
print(f"constraints created: {len(have)} of 2")

# The constraints have to refuse what they are for. A dedupe that left the
# table clean and the constraint uncreated passes every check above.
for table, cols, values in (
    ("trailrun", "status, trail_id, course_id, org_id, user_id, creation_date, update_date",
     "'STATUS_IN_PROGRESS', 1, 1, 1, 7, '2026-01-01 00:00:00.000000', '2026-01-01 00:00:00.000000'"),
    ("trailstep", "complete, teacher_verified, grade, trailrun_id, trail_id, activity_id,"
     " course_id, org_id, user_id, creation_date, update_date",
     # trailrun_id 2 is the run the dedupe keeps; (2, 100, 7) is a live pair.
     "false, false, '', 2, 1, 100, 1, 1, 7, '2026-01-01 00:00:00.000000', '2026-01-01 00:00:00.000000'"),
):
    try:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE %s DISABLE TRIGGER ALL" % table))
            c.execute(text("INSERT INTO %s (%s) VALUES (%s)" % (table, cols, values)))
        failures.append(f"{table} accepted a duplicate row after the upgrade")
    except IntegrityError:
        pass
    finally:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE %s ENABLE TRIGGER ALL" % table))
print("both constraints refuse a duplicate insert")

# Run it again over its own output. Nothing to dedupe, both constraints there,
# so the guards have to make it a no-op rather than an error.
before = (
    sorted(r[0] for r in rows("SELECT id FROM trailrun")),
    sorted(r[0] for r in rows("SELECT id FROM trailstep")),
)
command.stamp(cfg, PREV_HEAD)
try:
    command.upgrade(cfg, "head")
except Exception as exc:  # noqa: BLE001 -- the exception IS the finding
    failures.append(f"a second upgrade raised over its own output: {exc}")
after = (
    sorted(r[0] for r in rows("SELECT id FROM trailrun")),
    sorted(r[0] for r in rows("SELECT id FROM trailstep")),
)
if before != after:
    failures.append(f"a second upgrade changed rows: {before} -> {after}")
print("a second upgrade over its own output: nothing raised, no row moved")

command.downgrade(cfg, "-1")
left = constraints()
if left:
    failures.append(f"the downgrade left: {sorted(left)}")
command.stamp(cfg, REVISION)
try:
    command.downgrade(cfg, "-1")
except Exception as exc:  # noqa: BLE001 -- the exception IS the finding
    failures.append(f"a second downgrade raised over a schema it already cleared: {exc}")
print(f"after the downgrade: {len(left)} of 2 constraints left, and it runs twice over")

print("\nALL CHECKS PASS" if not failures else "\nFAILURES:")
for f in failures:
    print("  " + f)
sys.exit(1 if failures else 0)
