"""Rehearses 20 known changes and checks that each one is judged the way the manual says."""

import json
import os
import sys
import tomllib
from pathlib import Path

from changes import CHANGES

from rehearsal.run import rehearse, rehearse_safer

ROOT = Path(__file__).resolve().parents[1]
SERVER = os.environ.get("REHEARSAL_SERVER", "postgresql://postgres@127.0.0.1:5432/postgres")


def judged(result):
    if result.error or any(q["errors"] for q in result.queries):
        return "fails"
    if result.lost:
        return "loses"
    return "blocks" if result.stopped >= 0.3 else "fine"


def main():
    folder = ROOT / "examples/shop"
    queries = tomllib.loads((folder / "rehearsal.toml").read_text())["query"]
    writes = [*queries, {"name": "new order", "per_second": 10, "sql": "INSERT INTO orders VALUES (1600000 + nextval('new_order'), 'N-' || currval('new_order'), 1, 'paid', 1, 'x', now())"}]
    setup = (folder / "setup.sql").read_text() + "CREATE SEQUENCE new_order;"
    rows = []
    for name, sql, expected in CHANGES:
        spec = writes if expected in ("blocks", "fine") else queries
        result = rehearse(SERVER, sql, spec, setup=setup, warm=1.0, cool=0.6)
        row = {"change": name, "expected": expected, "judged": judged(result), "stopped": round(result.stopped, 2), "seconds": round(result.steps[-1].end - result.steps[0].start, 2)}
        row |= {"waiting": max(s.waiting for s in result.steps), "says": (result.lost or [result.error] or [""])[0] or next((q["errors"][0] for q in result.queries if q["errors"]), "")}
        if expected == "blocks":
            plan, better = rehearse_safer(SERVER, sql, spec, setup=setup, warm=1.0, cool=0.6)
            if better:
                row |= {"safer_stopped": round(better.stopped, 2), "safer_judged": judged(better), "plan": plan}
        rows.append(row)
        print({k: v for k, v in row.items() if k != "plan"}, flush=True)
    right = sum(r["expected"] == r["judged"] for r in rows)
    print(f"{right} of {len(rows)} judged as expected")
    (ROOT / "evals/results.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return right != len(rows)


if __name__ == "__main__":
    sys.exit(main())
