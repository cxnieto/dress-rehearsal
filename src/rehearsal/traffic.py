"""Pretends to be your users: runs your queries at a steady pace and writes down how each one went."""

import random
import re
import threading
import time
from dataclasses import dataclass

import psycopg

clock = time.perf_counter


@dataclass
class Query:
    name: str
    sql: str
    per_second: float
    values: dict


@dataclass
class Shot:
    name: str
    due: float
    end: float
    error: str = ""

    @property
    def seconds(self):
        """From when the user asked, so time spent in the queue counts too."""
        return self.end - self.due


def load(db, spec):
    """`spec` is the [[query]] list of the config. `values` are SQL queries that give possible parameters."""
    out = []
    for item in spec:
        values = {k: [r[0] for r in db.execute(v).fetchall()] for k, v in item.get("values", {}).items()}
        out.append(Query(item["name"], re.sub(r"(?<!:):(\w+)", r"%(\1)s", item["sql"].replace("%", "%%")), item.get("per_second", 20), values))
    return out


class Traffic:
    def __init__(self, url, queries, timeout=30.0):
        self.url, self.queries, self.timeout = url, queries, timeout
        self.shots, self.threads, self.stopping = [], [], threading.Event()

    def __enter__(self):
        self.start = clock()
        for query in self.queries:
            workers = max(1, min(8, round(query.per_second / 10)))
            for n in range(workers):
                thread = threading.Thread(target=self.work, args=(query, workers / query.per_second, n / query.per_second), daemon=True)
                thread.start()
                self.threads.append(thread)
        return self

    def work(self, query, every, offset):
        rng, due, db = random.Random(f"{query.name}{offset}"), self.start + offset, None
        while not self.stopping.is_set():
            pause = due - clock()
            if pause > 0 and self.stopping.wait(pause):
                break
            values, error = {k: rng.choice(v) if v else None for k, v in query.values.items()}, ""
            try:
                if db is None or db.closed:
                    db = psycopg.connect(self.url, autocommit=True, application_name="rehearsal traffic", options=f"-c statement_timeout={int(self.timeout * 1000)}")
                db.execute(query.sql, values, prepare=False).fetchall() if query.sql.lstrip()[:6].upper() == "SELECT" else db.execute(query.sql, values)
            except psycopg.Error as e:
                error = str(e).split("\n")[0]
            self.shots.append(Shot(query.name, due, clock(), error))
            due = max(due + every, clock() - every)
        if db:
            db.close()

    def __exit__(self, *_):
        self.stopping.set()
        for thread in self.threads:
            thread.join(self.timeout)
