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

``downgrade()`` is checked four ways. After the first, none of the 32 may
remain. The second runs it again over the schema it just cleared and requires
that nothing raises. The third rebuilds the other installation -- one that ran
the chain properly, so all 32 predate this revision -- and requires that
upgrading and downgrading over it change nothing, because none of those indexes
is this revision's to remove. The fourth is the installation in between, 16
already there and 16 absent, because the three before it are all-or-nothing: a
downgrade that decided once for the whole revision would pass every one of them
and here would take the 16 it did not create (learnhouse#107).

The ``IF EXISTS`` on the ``DROP`` is NOT pinned by any of them, and taking it
off leaves this verifier green. The marker query decides whether each ``DROP``
runs, and an index that is not there carries no marker, so nothing this file can
build makes a ``DROP`` meet a missing index. Do not read the second check as
cover for it.

Three shapes used to walk past the reader below without a word, so a short owed
set read as a pass: an ``op.execute`` whose argument is not a literal string, a
second statement in one string that the pattern cannot read beside a first that
it can, and a ``DROP`` anywhere after a ``CREATE INDEX`` in the same string.
All three now stop the run (learnhouse#107).

Nothing here is a hand copy of the revision's list. The 39 indexes the four
source revisions write are parsed out of their own ``upgrade()`` bodies, and the
ones a ``create_all`` schema turns out to already have are what this revision
must leave alone. What is left is what it owes, and the revision's own list has
to equal it exactly. A wrong name planted in both this file and the revision
cannot survive, because this file holds no list to plant it in.

Run a scratch PostgreSQL, then run this::

    docker run -d --name lh-verify-idx -p 55435:5432 \
        -e POSTGRES_USER=probe -e POSTGRES_PASSWORD=probe \
        -e POSTGRES_DB=probe postgres:16-alpine

    cd apps/api && python migrations/verify_r8s9t0u1v2w3.py

It prints one line per phase and exits non-zero if anything is wrong. Override
the database with VERIFY_DB_URL, and the alembic config with VERIFY_ALEMBIC_INI.
"""
import os
import re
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

# The indexes the four source revisions create, parsed out of their own
# ``upgrade()`` bodies. Their ``downgrade()`` bodies are deliberately not read:
# a downgrade re-creates what its upgrade dropped, so reading the whole file
# inverts the answer for any revision that drops something.
import ast

SOURCE_REVISIONS = (
    "e5f6a7b8c9d0",
    "f6a7b8c9d0e1",
    "l3m4n5o6p7q8",
    "n4o5p6q7r8s9",
)
VERSIONS = os.path.join(API, "migrations", "versions")
# ``UNIQUE`` is in here because leaving it out cost a real index. Without it
# ``l3m4n5o6p7q8:78`` -- a CREATE UNIQUE INDEX -- was invisible to this reader,
# which reported 39 statements where there are 40. That one is model-declared
# and so excluded anyway, so the owed set was right by luck. A future unique
# index would have gone missing instead.
_CREATE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX(?:\s+IF\s+NOT\s+EXISTS)?"
    r"\s+(\S+)\s+ON\s+(\S+)\s*\(([^)]*)\)",
    re.I,
)


# Deliberately loose, and used only to decide whether _CREATE should have
# matched. It must stay independent of _CREATE: the two patterns agreeing is
# the whole point of the check.
#
# It used to carry a ``(?!.*\bDROP\b)`` lookahead, which under re.S reached to
# the end of the string: one DROP anywhere after a CREATE INDEX turned the
# detector off for the whole string, so the floor below could not fire on
# exactly the shape it exists for -- a revision that creates an index this
# reader cannot parse and drops something later. Gone (learnhouse#107). It is
# not needed: the floor now tests one statement at a time, and a lone
# ``DROP INDEX ...`` has no CREATE in it to match.
_LOOKS_LIKE_CREATE_INDEX = re.compile(r"\bCREATE\b.*\bINDEX\b", re.I | re.S)


def _execute_sql(rev, node):
    """The literal SQL an ``op.execute(...)`` call carries.

    Raises rather than returning nothing. An ``execute`` whose argument this
    reader cannot read -- ``sa.text(...)``, a name, an f-string, a joined
    variable -- used to fall through the branch below untouched: no SQL, no
    parse, and no floor to fire, because the floor only runs on a string it
    already holds. A revision that spelled its CREATE INDEX that way would be
    absent from the owed set and every count downstream would agree with the
    short answer (learnhouse#107).
    """
    if not node.args:
        raise SystemExit(f"{rev}: op.execute() with no argument")
    arg = node.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        raise SystemExit(
            f"{rev}: op.execute() argument is {type(arg).__name__}, not a literal "
            f"string, so this reader cannot tell whether it creates an index. "
            f"Give it a literal, or teach this reader the spelling."
        )
    return arg.value


def _statements(sql):
    """``sql`` split into statements, so the floor can be applied to each.

    Naive on purpose: a split on ``;``. It over-reports rather than under --
    a dollar-quoted body holding a ``;`` comes out in pieces, and a piece
    carrying both CREATE and INDEX would stop the run with a false alarm. That
    is the right way round: the alternative is the whole-string floor this
    replaces, which fired only when NOTHING in the string parsed, so a second
    CREATE INDEX beside a first one that parsed fine vanished in silence
    (learnhouse#107).
    """
    return [part for part in sql.split(";") if part.strip()]


def source_indexes():
    """(name, table, columns) for every index the source revisions create.

    Both spellings count: ``op.create_index(...)`` and a raw
    ``op.execute('CREATE INDEX ...')``.
    """
    found, statements = {}, 0
    for rev in SOURCE_REVISIONS:
        matches = [
            f for f in os.listdir(VERSIONS) if f.startswith(rev + "_") and f.endswith(".py")
        ]
        if len(matches) != 1:
            raise SystemExit(f"expected one file for {rev}, found {matches}")
        tree = ast.parse(open(os.path.join(VERSIONS, matches[0])).read())
        upgrades = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"
        ]
        if len(upgrades) != 1:
            raise SystemExit(f"{rev} has {len(upgrades)} upgrade() functions")
        for node in ast.walk(upgrades[0]):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            written = []
            if node.func.attr == "create_index":
                written.append(
                    (
                        node.args[0].value,
                        node.args[1].value,
                        tuple(e.value for e in node.args[2].elts),
                    )
                )
            elif node.func.attr == "execute":
                # The floor under _CREATE, applied one statement at a time.
                # Anything in an upgrade() that creates an index has to come out
                # of this reader understood, or the run stops. Without it, a
                # spelling the pattern does not cover -- CREATE UNIQUE INDEX was
                # one, and cost a real index -- drops out of the owed set in
                # silence and everything downstream agrees.
                for stmt in _statements(_execute_sql(rev, node)):
                    # finditer, not search: a single statement is one CREATE,
                    # but the split above is naive and a piece may hold more.
                    parsed = [
                        (
                            m.group(1),
                            m.group(2).strip('"'),
                            tuple(c.strip().strip('"') for c in m.group(3).split(",")),
                        )
                        for m in _CREATE.finditer(stmt)
                    ]
                    if _LOOKS_LIKE_CREATE_INDEX.search(stmt) and not parsed:
                        raise SystemExit(
                            f"{rev}: upgrade() creates an index this reader could "
                            f"not parse, so the owed set would be short: "
                            f"{stmt.strip()!r}"
                        )
                    written.extend(parsed)
            for name, table, cols in written:
                statements += 1
                key = (name, table, cols)
                if key in found:
                    continue
                if name in {n for n, _t, _c in found}:
                    raise SystemExit(f"{name} is written twice with different columns")
                found[key] = rev
    return found, statements


SOURCE, STATEMENTS = source_indexes()
print(
    f"source revisions: {STATEMENTS} CREATE INDEX statements, "
    f"{len(SOURCE)} distinct indexes"
)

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

failures = []

before = live_indexes()

# What a create_all schema already has, this revision must not claim. Those are
# the source indexes some model also declares, and they are measured here rather
# than listed, so a model that stops declaring one moves it into the owed set by
# itself.
already = sorted(k for k in SOURCE if k[0] in before)
INDEXES = [(n, t, list(c)) for n, t, c in sorted(SOURCE) if n not in before]
wanted = [n for n, _t, _c in INDEXES]
print(
    f"of those, {len(already)} already exist after create_all (a model declares "
    f"them) and {len(INDEXES)} do not"
)

# The revision's own list has to be exactly the owed set. A name or column it
# gets wrong, an entry it drops, and an index it adds that no source revision
# writes all fail here.
sys.path.insert(0, VERSIONS)
_rev = importlib.import_module("r8s9t0u1v2w3_create_the_indexes_create_all_never_made")
_theirs = sorted((n, t_, tuple(c)) for n, t_, c in _rev.INDEXES)
_ours = sorted((n, t_, tuple(c)) for n, t_, c in INDEXES)
if _theirs != _ours:
    failures.append(
        "the revision's list is not the owed set: only in the revision "
        f"{sorted(set(_theirs) - set(_ours))}, owed but absent from it "
        f"{sorted(set(_ours) - set(_theirs))}"
    )
print(f"the revision's own list: {len(_theirs)} entries, checked against the owed set")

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

# And it runs again on a schema that no longer has any of them. Stamp forward
# and downgrade once more: every index, and with it every marker, is already
# gone, so the second pass must find nothing of its own and do nothing.
#
# Read this for what it is. It does NOT pin the ``IF EXISTS`` on the DROP, and
# taking that off leaves this verifier green -- measured, not assumed. The
# marker query is what decides whether each DROP runs at all, and an index that
# is not there carries no marker, so no state this verifier can build makes a
# DROP meet a missing index. The ``IF EXISTS`` stays as the cheap guard against
# the gap between the marker SELECT and the DROP, and nothing here holds it.
command.stamp(cfg, "r8s9t0u1v2w3")
try:
    command.downgrade(cfg, "-1")
except Exception as exc:  # noqa: BLE001 -- the exception IS the finding
    failures.append(f"a second downgrade raised over a schema it already cleared: {exc}")
print("downgrade runs twice over, nothing raised (does not pin IF EXISTS -- see comment)")

# The installation that ran the chain properly. Rebuild the schema, create the
# 32 by hand the way the four earlier revisions do -- no marker, because they
# leave none -- then upgrade and downgrade over the top. The upgrade must create
# nothing and the downgrade must take nothing away, because none of these
# indexes is this revision's to remove.
with engine.begin() as c:
    c.execute(text("DROP SCHEMA public CASCADE"))
    c.execute(text("CREATE SCHEMA public"))
SQLModel.metadata.create_all(engine)
with engine.begin() as c:
    for name, table, cols in INDEXES:
        quoted = ", ".join('"%s"' % col for col in cols)
        c.execute(text('CREATE INDEX %s ON "%s" (%s)' % (name, table, quoted)))
command.stamp(cfg, PREV_HEAD)
command.upgrade(cfg, "head")
kept = [n for n in wanted if n in live_indexes()]
if len(kept) != len(wanted):
    failures.append(
        f"on an installation that already had them, the upgrade lost "
        f"{len(wanted) - len(kept)} indexes"
    )
command.downgrade(cfg, "-1")
survived = [n for n in wanted if n in live_indexes()]
print(
    f"an installation that already had them: {len(survived)} of {len(wanted)} "
    f"still there after upgrade and downgrade"
)
if len(survived) != len(wanted):
    failures.append(
        "the downgrade removed indexes this revision never created: "
        + ", ".join(n for n in wanted if n not in survived)
    )

# The installation in between, which neither phase above is. Half the owed set
# already there and unmarked, half absent. The upgrade must create only the
# absent half and mark only what it created; the downgrade must then take away
# exactly that half and leave the other half standing.
#
# Why it is worth its own phase (learnhouse#107): both phases above are
# all-or-nothing, so a downgrade that decides once for the whole revision --
# everything goes if any marker is found, nothing goes if none is -- passes
# both. Here that reads the markers of the half it made and would wrongly take
# the other half with it. Only a per-index marker check survives this.
half = len(INDEXES) // 2
pre_existing = INDEXES[:half]
absent = INDEXES[half:]
with engine.begin() as c:
    c.execute(text("DROP SCHEMA public CASCADE"))
    c.execute(text("CREATE SCHEMA public"))
SQLModel.metadata.create_all(engine)
with engine.begin() as c:
    for name, table, cols in pre_existing:
        quoted = ", ".join('"%s"' % col for col in cols)
        c.execute(text('CREATE INDEX %s ON "%s" (%s)' % (name, table, quoted)))
command.stamp(cfg, PREV_HEAD)
command.upgrade(cfg, "head")
mixed_after = live_indexes()
lost = [n for n, _t, _c in INDEXES if n not in mixed_after]
if lost:
    failures.append(f"mixed install: the upgrade left these absent: {', '.join(lost)}")
command.downgrade(cfg, "-1")
mixed_end = live_indexes()
wrongly_dropped = [n for n, _t, _c in pre_existing if n not in mixed_end]
wrongly_kept = [n for n, _t, _c in absent if n in mixed_end]
print(
    f"a half-and-half installation: {len(pre_existing)} pre-existing, "
    f"{len(absent)} created by the revision; after downgrade "
    f"{len(pre_existing) - len(wrongly_dropped)} of {len(pre_existing)} kept and "
    f"{len(absent) - len(wrongly_kept)} of {len(absent)} dropped"
)
if wrongly_dropped:
    failures.append(
        "mixed install: the downgrade dropped indexes it did not create: "
        + ", ".join(wrongly_dropped)
    )
if wrongly_kept:
    failures.append(
        "mixed install: the downgrade kept indexes it did create: "
        + ", ".join(wrongly_kept)
    )

print("\nALL CHECKS PASS" if not failures else "\nFAILURES:")
for f in failures:
    print("  " + f)
sys.exit(1 if failures else 0)
