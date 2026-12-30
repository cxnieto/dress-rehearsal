# dress-rehearsal

Try a PostgreSQL schema change on a copy, with users on it, before you run it for real.

```
CAREFUL: add_index.sql

  Longest time a user query was stuck: 413.4 ms
    341.1 ms  0 waiting  CREATE INDEX orders_month ON orders (created_at, total)
    419.8 ms  7 waiting  ALTER TABLE orders ADD CONSTRAINT orders_code UNIQUE (code)

  Undo: after undoing, this is left over: CREATE INDEX orders_month ...

A safer way to write it, already rehearsed:

  CREATE INDEX CONCURRENTLY orders_month ON orders (created_at, total);
  CREATE UNIQUE INDEX CONCURRENTLY orders_code ON orders (code);
  ALTER TABLE orders ADD CONSTRAINT orders_code UNIQUE USING INDEX orders_code;

  Longest time a user query was stuck: 0.0 ms instead of 413.4 ms
```

Linters such as [Squawk](https://github.com/sbdchd/squawk) read the SQL and warn about known risks. That is quick and you should use one too. This does the other half: it runs the change and measures. It answers what a linter cannot see:

- **How long** do users wait, with *your* number of rows and *your* queries?
- **What data** changes or disappears? "orders.total: 1,500,000 values changed, for example '0.01' became '0'".
- Does the **code that is still running** break while you deploy?
- Does the **undo script** really undo it? It compares tables, defaults, indexes, constraints, views, triggers, functions, types, sequences and policies.

![Timeline of each user query before, during and after the change, and the same with the safer version](docs/report.png)

## Try it

Requires Python 3.11+ and Docker. To copy an existing database you also need `pg_dump` and `pg_restore`.

```powershell
git clone https://github.com/cxnieto/dress-rehearsal
cd dress-rehearsal
pip install -e .
docker compose up -d
$env:REHEARSAL_SERVER = "postgresql://postgres@127.0.0.1:5544/postgres"
cd examples/shop
rehearse add_index.sql --down add_index.down.sql --html report.html
```

## With your database

```toml
# rehearsal.toml: what your users do
[[query]]
name = "open an order"
sql = "SELECT id, status, total FROM orders WHERE id = :id"
per_second = 50
values = { id = "SELECT id FROM orders ORDER BY random() LIMIT 1000" }
```

```powershell
rehearse change.sql --source postgresql://reader@db.example.com/shop
```

`--source` is only read, with `pg_dump`. Everything else happens in a new database on `--server`, which is deleted at the end. Real data ends up on that server for a while, so treat it with the same care.

**The change that looks instant.** `ADD COLUMN` takes a millisecond, unless a slow report is reading the table. Then the change waits for the report, and everyone else waits for the change. `--report-running 10` rehearses that, and `--lock-timeout 2` shows what happens if the change gives up instead.

## Does it judge right?

`python evals/run.py` rehearses 20 changes on a table of 1.5 million rows and compares each verdict with what the PostgreSQL manual says should happen: it blocks users, it is harmless, it breaks queries or it loses data. A stop counts as blocking from 0.3 s.

**18 of 20** match. The other two (`SET NOT NULL` and a foreign key) do block, but for 0.22 s and 0.07 s with this many rows, so it called them fine. That is the point of measuring, and also its limit: with 100 times more rows the answer changes. Rehearse with a full copy.

It proposed a safer version for five of the blocking changes, and rehearsed them. Four went down to no measurable stop. The fifth also rewrites the whole table, and still stopped users for 1.6 s.

## Limits

- The copy is on another machine, with an empty cache and no replicas. Times are an estimate; who blocks whom is not.
- Traffic is what you write in the config. A query you forget is a query it cannot warn about.
- If your traffic writes data, the check for lost data is skipped, because it could not tell who changed what.
- Safer versions are proposed for four kinds of change. They are rehearsed too, but read them: they no longer run in one transaction, so a failure halfway leaves the first steps done.
- A `UNIQUE` or `NOT NULL` that fails on old data fails here first. That is a good day.
