"""Splits SQL files and knows a few safer ways to write the same change."""

import re

TOKEN = re.compile(r"(--[^\n]*|/\*.*?\*/|\$(\w*)\$.*?\$\2\$|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|;)", re.S)


def split(sql):
    """Statements in order. Strings, comments and $$ bodies may contain semicolons."""
    out, start = [], 0
    for match in TOKEN.finditer(sql):
        if match[0] == ";":
            out.append(sql[start : match.start()])
            start = match.end()
    out.append(sql[start:])
    bare = [re.sub(r"^(\s|--[^\n]*\n|/\*.*?\*/)+", "", s, flags=re.S).strip() for s in out]
    return [s for s in bare if s and not s.startswith("--")]


NAME = r'((?:"[^"]+"|[\w.])+)'


def _index(m):
    return [f"CREATE {m[1] or ''}INDEX CONCURRENTLY {m[2]}"]


def _not_null(m):
    table, column, check = m[1], m[2], f"{m[2].strip(chr(34))}_not_null"
    return [
        f"ALTER TABLE {table} ADD CONSTRAINT {check} CHECK ({column} IS NOT NULL) NOT VALID",
        f"ALTER TABLE {table} VALIDATE CONSTRAINT {check}",
        f"ALTER TABLE {table} ALTER COLUMN {column} SET NOT NULL",
        f"ALTER TABLE {table} DROP CONSTRAINT {check}",
    ]


def _constraint(m):
    return [f"ALTER TABLE {m[1]} ADD CONSTRAINT {m[2]} {m[3]} NOT VALID", f"ALTER TABLE {m[1]} VALIDATE CONSTRAINT {m[2]}"]


def _unique(m):
    return [
        f"CREATE UNIQUE INDEX CONCURRENTLY {m[2]} ON {m[1]} {m[3]}",
        f"ALTER TABLE {m[1]} ADD CONSTRAINT {m[2]} UNIQUE USING INDEX {m[2]}",
    ]


SAFER = [
    (r"CREATE\s+(UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY)(.+)", _index),
    (rf"ALTER\s+TABLE\s+{NAME}\s+ALTER\s+(?:COLUMN\s+)?{NAME}\s+SET\s+NOT\s+NULL", _not_null),
    (rf"ALTER\s+TABLE\s+{NAME}\s+ADD\s+CONSTRAINT\s+{NAME}\s+((?:FOREIGN\s+KEY|CHECK)\b(?:(?!NOT\s+VALID).)+)", _constraint),
    (rf"ALTER\s+TABLE\s+{NAME}\s+ADD\s+CONSTRAINT\s+{NAME}\s+UNIQUE\s*(\(.+\))", _unique),
]


def safer(statement):
    """An equivalent list of statements that holds weaker locks, or None. It is a proposal: rehearse it too."""
    for pattern, build in SAFER:
        match = re.fullmatch(pattern, statement.strip(), re.I | re.S)
        if match:
            return [re.sub(r"\s+", " ", s).strip() for s in build(match)]
    return None


def outside_transaction(statement):
    return bool(re.search(r"\bCONCURRENTLY\b|^\s*(VACUUM|ALTER\s+SYSTEM|REINDEX\s+DATABASE)", statement, re.I))
