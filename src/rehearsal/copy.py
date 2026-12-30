"""Makes a throwaway copy of a database, remembers its data and says what changed."""

import subprocess
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

BEFORE = "_rehearsal_before"
TABLES = """SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND n.nspname NOT IN ('pg_catalog', 'information_schema', %s)
    AND n.nspname NOT LIKE 'pg_toast%%' ORDER BY 1, 2"""
COLUMNS = """SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
    WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum"""
KEY = """SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
    WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY a.attnum"""


def with_name(url, name):
    return urlunsplit(urlsplit(url)._replace(path="/" + name))


@contextmanager
def throwaway(server, source=None, setup=None):
    """A new database on `server`: a copy of `source`, or whatever the `setup` SQL creates. Dropped at the end."""
    name = f"rehearsal_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = with_name(server, name)
    try:
        if source:
            dump = subprocess.Popen(["pg_dump", "--no-owner", "--no-privileges", "--format=custom", source], stdout=subprocess.PIPE)
            subprocess.run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", "-d", url], stdin=dump.stdout, check=True)
            if dump.wait():
                raise RuntimeError("pg_dump failed")
        if setup:
            with psycopg.connect(url, autocommit=True) as db:
                db.execute(setup)
        with psycopg.connect(url, autocommit=True) as db:
            db.execute("ANALYZE")
        yield url
    finally:
        with psycopg.connect(server, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def tables(db):
    return [tuple(r) for r in db.execute(TABLES, (BEFORE,)).fetchall()]


def columns(db, table):
    return dict(db.execute(COLUMNS, (table.as_string(db),)).fetchall())


def remember(db):
    """Copies every table into another schema, to compare later. Needs as much disk as the data."""
    db.execute(sql.SQL("DROP SCHEMA IF EXISTS {s} CASCADE; CREATE SCHEMA {s}").format(s=sql.Identifier(BEFORE)))
    kept = {}
    for i, (schema, name) in enumerate(tables(db)):
        table = sql.Identifier(schema, name)
        keys = [r[0] for r in db.execute(KEY, (table.as_string(db),)).fetchall()]
        copy = sql.Identifier(BEFORE, f"t{i}")
        db.execute(sql.SQL("CREATE TABLE {} AS TABLE {}").format(copy, table))
        if keys:
            fields = sql.SQL(", ").join(map(sql.Identifier, keys))
            db.execute(sql.SQL("CREATE INDEX ON {} ({}); ANALYZE {}").format(copy, fields, copy))
        kept[schema, name] = {"copy": copy, "columns": columns(db, table), "keys": keys}
    return kept


def losses(db, kept):
    """What the change did to data that already existed, as sentences."""
    out, now = [], set(tables(db))
    for (schema, name), before in kept.items():
        label = name if schema == "public" else f"{schema}.{name}"
        rows = db.execute(sql.SQL("SELECT count(*) FROM {}").format(before["copy"])).fetchone()[0]
        if (schema, name) not in now:
            if rows:
                out.append(f"table {label} is gone, with {rows:,} rows")
            continue
        table = sql.Identifier(schema, name)
        after = columns(db, table)
        for column in before["columns"]:
            if column not in after:
                field = sql.Identifier(column)
                full = db.execute(sql.SQL("SELECT count({}) FROM {}").format(field, before["copy"])).fetchone()[0]
                if full:
                    out.append(f"column {label}.{column} is gone, with {full:,} values")
        keys = before["keys"]
        if not keys or any(k not in after for k in keys):
            left = db.execute(sql.SQL("SELECT count(*) FROM {}").format(table)).fetchone()[0]
            if left < rows:
                out.append(f"{label}: {rows - left:,} rows are gone")
            continue
        match = sql.SQL(" AND ").join(sql.SQL("b.{k}::text = a.{k}::text" if before["columns"][k] != after[k] else "b.{k} = a.{k}").format(k=sql.Identifier(k)) for k in keys)
        missing = db.execute(sql.SQL("SELECT count(*) FROM {} b WHERE NOT EXISTS (SELECT 1 FROM {} a WHERE {})").format(before["copy"], table, match)).fetchone()[0]
        if missing:
            out.append(f"{label}: {missing:,} rows are gone")
        shared = [c for c in before["columns"] if c in after and c not in keys]
        if shared:
            counts = sql.SQL(", ").join(sql.SQL("count(*) FILTER (WHERE b.{c}::text IS DISTINCT FROM a.{c}::text)").format(c=sql.Identifier(c)) for c in shared)
            found = db.execute(sql.SQL("SELECT {} FROM {} b JOIN {} a ON {}").format(counts, before["copy"], table, match)).fetchone()
            for column, count in zip(shared, found, strict=True):
                if count:
                    c = sql.Identifier(column)
                    sample = db.execute(
                        sql.SQL("SELECT b.{c}::text, a.{c}::text FROM {} b JOIN {} a ON {} WHERE b.{c}::text IS DISTINCT FROM a.{c}::text LIMIT 1").format(before["copy"], table, match, c=c)
                    ).fetchone()
                    out.append(f"{label}.{column}: {count:,} values changed, for example {sample[0]!r} became {sample[1]!r}")
    return out


OWN = "n.nspname NOT IN ('pg_catalog', 'information_schema', %(before)s) AND n.nspname NOT LIKE 'pg_toast%%'"
EXTENSION = "NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = {}.oid AND d.deptype = 'e')"
SHAPE = [
    f"""SELECT c.oid::regclass || '.' || a.attname || ' ' || CASE a.attgenerated WHEN '' THEN 'default ' ELSE 'generated ' END || pg_get_expr(e.adbin, e.adrelid)
        FROM pg_attrdef e JOIN pg_class c ON c.oid = e.adrelid JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = e.adnum WHERE {OWN}""",
    f"""SELECT c.oid::regclass || '.' || a.attname || ' identity ' || a.attidentity::text FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE a.attidentity <> '' AND {OWN}""",
    f"""SELECT 'view ' || c.oid::regclass || ' ' || pg_get_viewdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('v', 'm') AND {EXTENSION.format("c")} AND {OWN}""",
    f"""SELECT 'sequence ' || c.oid::regclass FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relkind = 'S' AND {OWN}""",
    f"""SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE NOT t.tgisinternal AND {OWN}""",
    f"""SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prokind IN ('f', 'p') AND {EXTENSION.format("p")} AND {OWN}""",
    f"""SELECT 'type ' || t.oid::regtype || ' ' || string_agg(quote_literal(v.enumlabel), ', ' ORDER BY v.enumsortorder) FROM pg_enum v
        JOIN pg_type t ON t.oid = v.enumtypid JOIN pg_namespace n ON n.oid = t.typnamespace WHERE {OWN} GROUP BY t.oid""",
    f"""SELECT 'policy ' || p.polname || ' on ' || c.oid::regclass || ' ' || coalesce(pg_get_expr(p.polqual, p.polrelid), '') || ' ' || coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '')
        FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {OWN}""",
]


def shape(db):
    """The structure as comparable text, to check that an undo script really undoes."""
    found = [f"{s}.{t}: {columns(db, sql.Identifier(s, t))}" for s, t in tables(db)]
    found += [r[0] for r in db.execute("SELECT indexdef FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog', %s) ORDER BY 1", (BEFORE,))]
    rule = "SELECT conrelid::regclass || ' ' || conname || ' ' || pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid <> 0 AND contype <> 'n' ORDER BY 1"
    found += [r[0] for r in db.execute(rule)]
    nulls = """SELECT attrelid::regclass || '.' || attname || ' not null' FROM pg_attribute JOIN pg_class c ON c.oid = attrelid
        JOIN pg_namespace n ON n.oid = relnamespace WHERE attnotnull AND attnum > 0 AND relkind = 'r' AND nspname NOT IN ('pg_catalog', 'information_schema', %s) ORDER BY 1"""
    found += [r[0] for r in db.execute(nulls, (BEFORE,))]
    for query in SHAPE:
        found += [r[0] for r in db.execute(query, {"before": BEFORE})]
    return sorted(found)
