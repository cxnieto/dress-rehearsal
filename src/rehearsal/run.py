"""Runs a schema change on a copy, under traffic, and reports what your users would have felt."""

import contextlib
import statistics
import threading
import time
from dataclasses import asdict, dataclass, field

import psycopg
from psycopg import sql

from .copy import losses, remember, shape, tables, throwaway
from .script import outside_transaction, safer, split
from .traffic import Traffic, clock, load

BLOCKED = """SELECT DISTINCT s.pid FROM pg_stat_activity s WHERE s.datname = current_database()
    AND s.application_name = 'rehearsal traffic' AND cardinality(pg_blocking_pids(s.pid)) > 0"""


@dataclass
class Step:
    sql: str
    start: float
    end: float
    waiting: int = 0
    error: str = ""


@dataclass
class Result:
    steps: list
    queries: list
    shots: list = field(repr=False)
    lost: list
    undo: list | None
    stopped: float
    error: str = ""

    @property
    def verdict(self):
        """'fail', 'careful' or 'ok'."""
        if self.error or any(q["errors"] for q in self.queries):
            return "fail"
        return "careful" if self.lost or self.undo or self.stopped >= 0.5 else "ok"

    def data(self):
        return asdict(self) | {"verdict": self.verdict}


def watch(url, steps, stop):
    """Counts how many user queries are stuck behind each statement."""
    with psycopg.connect(url, autocommit=True) as db:
        while not stop.wait(0.02):
            count = len(db.execute(BLOCKED).fetchall())
            if steps and count > steps[-1].waiting:
                steps[-1].waiting = count


def migrate(url, statements, steps, together, lock_timeout):
    """Runs the statements like most tools do: in one transaction, unless one of them cannot be."""
    single = together and not any(map(outside_transaction, statements))
    with psycopg.connect(url, autocommit=not single, application_name="rehearsal migration") as db:
        if lock_timeout:
            db.execute(f"SET lock_timeout = {int(lock_timeout * 1000)}")
        for statement in statements:
            steps.append(Step(statement, clock(), 0))
            try:
                db.execute(statement)
            except psycopg.Error as e:
                steps[-1].error = str(e).split("\n")[0]
                if single:
                    db.rollback()
                return steps[-1].error
            finally:
                steps[-1].end = clock()
    if steps:
        steps[-1].end = clock()
    return ""


def slow_reader(url, seconds, ready):
    """A report that reads every table and takes its time. Changes have to wait for it, and users wait for the change."""
    with contextlib.suppress(psycopg.OperationalError), psycopg.connect(url, application_name="rehearsal report") as db:
        for schema, name in tables(db):
            db.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(schema, name)))
        ready.set()
        time.sleep(seconds)


def longest_stop(shots, start, end):
    """The longest time a user query took while the change was running, over the usual worst."""
    usual = [s.seconds for s in shots if s.end < start and not s.error]
    during = [s.seconds for s in shots if s.end >= start and s.due <= end]
    return max(0.0, max(during, default=0) - (max(usual) if usual else 0))


def summary(shots, names, start, end):
    out = []
    for name in names:
        mine = [s for s in shots if s.name == name]
        before = [s.seconds for s in mine if s.end < start and not s.error]
        during = [s for s in mine if s.end >= start and s.due <= end]
        after = [s for s in mine if s.due > end]
        errors = sorted({s.error for s in during + after if s.error})
        out.append(
            {
                "name": name,
                "usual_ms": 1000 * statistics.median(before) if before else None,
                "worst_during_ms": 1000 * max((s.seconds for s in during), default=0),
                "after_ms": 1000 * statistics.median([s.seconds for s in after if not s.error] or [0]),
                "errors": errors[:3],
                "failed": sum(bool(s.error) for s in during + after),
            }
        )
    return out


def rehearse(server, up, queries, source=None, setup=None, down=None, together=True, warm=2.0, cool=1.0, lock_timeout=None, report=0.0):
    """`up` and `down` are SQL scripts or lists of statements. `queries` is the list from the config."""
    statements = split(up) if isinstance(up, str) else list(up)
    with throwaway(server, source, setup) as url:
        with psycopg.connect(url, autocommit=True) as db:
            kept, structure = remember(db), shape(db)
            loaded = load(db, queries)
            touches = any(q["sql"].lstrip()[:6].upper() != "SELECT" for q in queries)
        steps, stop = [], threading.Event()
        watcher = threading.Thread(target=watch, args=(url, steps, stop), daemon=True)
        watcher.start()
        with Traffic(url, loaded) as traffic:
            time.sleep(warm)
            if report:
                ready = threading.Event()
                threading.Thread(target=slow_reader, args=(url, report, ready), daemon=True).start()
                ready.wait(10)
            start = clock()
            error = migrate(url, statements, steps, together, lock_timeout)
            end = clock()
            time.sleep(cool)
        stop.set()
        watcher.join()
        with psycopg.connect(url, autocommit=True) as db:
            lost = [] if error or touches else losses(db, kept)
            undo = None
            if down and not error:
                undo = []
                failed = migrate(url, split(down) if isinstance(down, str) else down, [], together, None)
                if failed:
                    undo.append(f"the undo script fails: {failed}")
                else:
                    left, now = set(structure), set(shape(db))
                    undo += [f"after undoing, this is missing: {x}" for x in sorted(left - now)] + [f"after undoing, this is left over: {x}" for x in sorted(now - left)]
                    undo += [] if touches else [f"after undoing, {x}" for x in losses(db, kept)]
        zero = traffic.start
        for step in steps:
            step.start, step.end = step.start - zero, step.end - zero
        for shot in traffic.shots:
            shot.due, shot.end = shot.due - zero, shot.end - zero
        start, end = start - zero, end - zero
        return Result(steps, summary(traffic.shots, [q.name for q in loaded], start, end), traffic.shots, lost, undo, longest_stop(traffic.shots, start, end), error)


def rehearse_safer(server, up, queries, **options):
    """Rehearses the same change with safer statements. None if there is nothing to propose."""
    statements = split(up) if isinstance(up, str) else list(up)
    proposal = [safer(s) for s in statements]
    if not any(proposal):
        return None, None
    flat = [x for s, p in zip(statements, proposal, strict=True) for x in (p or [s])]
    return flat, rehearse(server, flat, queries, **(options | {"together": False, "down": None}))
