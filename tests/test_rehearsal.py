import os

import psycopg
import pytest

from rehearsal import rehearse
from rehearsal.copy import throwaway
from rehearsal.script import outside_transaction, safer, split

SERVER = os.environ.get("REHEARSAL_SERVER")
needs_server = pytest.mark.skipif(not SERVER, reason="set REHEARSAL_SERVER")
SETUP = """CREATE TABLE item (id int PRIMARY KEY, name text, price numeric(10, 2));
    INSERT INTO item SELECT n, 'item ' || n, n / 3.0 FROM generate_series(1, 5000) n;"""
READ = [{"name": "read", "sql": "SELECT name FROM item WHERE id = :id", "per_second": 40, "values": {"id": "SELECT id FROM item LIMIT 100"}}]


def go(up, **options):
    return rehearse(SERVER, up, options.pop("queries", READ), setup=SETUP, warm=0.4, cool=0.4, **options)


def test_statements_are_split_outside_strings_and_bodies():
    sql = "-- first; not here\nSELECT 'a;b'; CREATE FUNCTION f() RETURNS int AS $x$ BEGIN; END; $x$ LANGUAGE plpgsql;\n/* c; */ SELECT \"q;\""
    assert len(split(sql)) == 3


@pytest.mark.parametrize(
    ("sql", "part"),
    [
        ("create unique index i on t (a)", "CREATE unique INDEX CONCURRENTLY i on t (a)"),
        ("ALTER TABLE t ALTER COLUMN a SET NOT NULL", "CHECK (a IS NOT NULL) NOT VALID"),
        ("ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (a) REFERENCES u (id)", "REFERENCES u (id) NOT VALID"),
        ("ALTER TABLE t ADD CONSTRAINT u UNIQUE (a, b)", "UNIQUE USING INDEX u"),
    ],
)
def test_known_changes_have_a_safer_version(sql, part):
    assert any(part in s for s in safer(sql))


def test_nothing_is_proposed_when_it_is_already_safe():
    assert safer("CREATE INDEX CONCURRENTLY i ON t (a)") is None
    assert safer("ALTER TABLE t ADD CONSTRAINT f CHECK (a > 0) NOT VALID") is None
    assert outside_transaction("create index concurrently i on t (a)")


@needs_server
def test_a_harmless_change_passes_and_its_undo_is_checked():
    assert go("ALTER TABLE item ADD COLUMN note text", down="ALTER TABLE item DROP COLUMN note").verdict == "ok"
    result = go("ALTER TABLE item ADD COLUMN note text; CREATE INDEX n ON item (name)", down="ALTER TABLE item DROP COLUMN note")
    assert any("left over" in x and "CREATE INDEX n" in x for x in result.undo)


@needs_server
def test_lost_data_is_described():
    result = go("ALTER TABLE item ALTER COLUMN price TYPE numeric(10, 0); DELETE FROM item WHERE id > 4990")
    assert "item: 10 rows are gone" in result.lost
    assert any(x.startswith("item.price:") and "became" in x for x in result.lost)


@needs_server
def test_code_that_still_uses_the_old_name_breaks():
    result = go("ALTER TABLE item RENAME COLUMN name TO title")
    assert result.verdict == "fail" and "does not exist" in result.queries[0]["errors"][0]


@needs_server
def test_a_slow_report_turns_a_quick_change_into_a_stop():
    change = "ALTER TABLE item ADD COLUMN note text"
    assert go(change, report=1.0).stopped > 0.7
    guarded = go(change, report=1.0, lock_timeout=0.1)
    assert "lock timeout" in guarded.error and guarded.stopped < 0.5


@needs_server
def test_a_real_database_is_copied_and_left_alone():
    with throwaway(SERVER, setup=SETUP) as source:
        result = rehearse(SERVER, "DROP TABLE item", READ, source=source, warm=0.4, cool=0.4)
        assert "table item is gone, with 5,000 rows" in result.lost
        with psycopg.connect(source) as db:
            assert db.execute("SELECT count(*) FROM item").fetchone()[0] == 5000


@needs_server
def test_the_copy_is_removed():
    go("SELECT 1")
    with psycopg.connect(SERVER) as db:
        assert db.execute("SELECT count(*) FROM pg_database WHERE datname LIKE 'rehearsal\\_%'").fetchone()[0] == 0


@needs_server
@pytest.mark.parametrize(
    ("up", "left"),
    [
        ("ALTER TABLE item ALTER COLUMN name SET DEFAULT 'x'", "item.name default 'x'"),
        ("CREATE VIEW cheap AS SELECT id FROM item WHERE price < 1", "view cheap"),
        ("CREATE TYPE size AS ENUM ('s', 'm')", "type size 's', 'm'"),
        ("CREATE SEQUENCE tickets", "sequence tickets"),
        ("CREATE FUNCTION one() RETURNS int LANGUAGE sql AS 'SELECT 1'", "FUNCTION public.one()"),
        ("ALTER TABLE item ENABLE ROW LEVEL SECURITY; CREATE POLICY mine ON item USING (id > 0)", "policy mine on item"),
        (
            "CREATE FUNCTION t() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'; CREATE TRIGGER touch BEFORE UPDATE ON item FOR EACH ROW EXECUTE FUNCTION t()",
            "CREATE TRIGGER touch",
        ),
    ],
)
def test_an_undo_that_forgets_something_is_told(up, left):
    result = go(up, down="SELECT 1")
    assert result.verdict == "careful" and any(left in x for x in result.undo)
