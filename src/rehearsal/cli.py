"""rehearse change.sql --config rehearsal.toml: try a schema change on a copy, with traffic, before the real one."""

import argparse
import json
import os
import tomllib
from pathlib import Path

from .run import rehearse, rehearse_safer

WORDS = {"ok": "GO", "careful": "CAREFUL", "fail": "DO NOT RUN THIS"}


def ms(value):
    return "-" if value is None else f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.1f} ms"


def text(result, name):
    lines = [f"{WORDS[result.verdict]}: {name}", ""]
    if result.error:
        lines.append(f"  The change fails: {result.error}")
    lines.append(f"  Longest time a user query was stuck: {ms(result.stopped * 1000)}")
    for step in result.steps:
        first = " ".join(step.sql.split())
        lines.append(f"    {ms((step.end - step.start) * 1000):>8}  {step.waiting} waiting  {first[:90]}")
    lines += ["", f"  {'query':28} {'usual':>9} {'worst during':>13} {'after':>9}  errors"]
    for q in result.queries:
        lines.append(f"  {q['name'][:28]:28} {ms(q['usual_ms']):>9} {ms(q['worst_during_ms']):>13} {ms(q['after_ms']):>9}  {q['failed'] or ''} {q['errors'][0] if q['errors'] else ''}")
    lines += ["", *(f"  Data: {x}" for x in result.lost), *(f"  Undo: {x}" for x in result.undo or [])]
    if result.undo == []:
        lines.append("  Undo: the undo script brings back the same structure and data")
    return "\n".join(lines).rstrip()


def html(path, results):
    page = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    Path(path).write_text(page.replace("/*DATA*/null", json.dumps(results).replace("</", "<\\/")), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rehearse", description=__doc__)
    parser.add_argument("up", help="SQL file with the change")
    parser.add_argument("--down", help="SQL file that undoes it, to check that it really does")
    parser.add_argument("--config", default="rehearsal.toml")
    parser.add_argument("--server", default=os.environ.get("REHEARSAL_SERVER"), help="a PostgreSQL where throwaway databases can be created")
    parser.add_argument("--source", default=os.environ.get("REHEARSAL_SOURCE"), help="the database to copy. It is only read")
    parser.add_argument("--report-running", type=float, default=0, metavar="SECONDS", help="pretend a slow report is reading when the change starts")
    parser.add_argument("--lock-timeout", type=float, metavar="SECONDS", help="give up instead of making users wait longer than this")
    parser.add_argument("--html", help="write a page with the timeline")
    args = parser.parse_args(argv)
    if not args.server:
        parser.error("say where to rehearse with --server or REHEARSAL_SERVER")
    if args.source and args.source == args.server:
        parser.error("--source and --server must be different databases")
    folder = Path(args.config).resolve().parent
    config = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    setup = (folder / config["setup"]).read_text(encoding="utf-8") if "setup" in config and not args.source else None
    options = {"source": args.source, "setup": setup, "report": args.report_running, "lock_timeout": args.lock_timeout}
    up = Path(args.up).read_text(encoding="utf-8")
    down = Path(args.down).read_text(encoding="utf-8") if args.down else None
    result = rehearse(args.server, up, config["query"], down=down, **options)
    print(text(result, args.up))
    results = [{"name": args.up} | result.data()]
    if result.stopped >= 0.05 and not result.error:
        plan, better = rehearse_safer(args.server, up, config["query"], **options)
        if better and better.verdict != "fail" and better.stopped < result.stopped / 2:
            print("\nA safer way to write it, already rehearsed:\n")
            print("\n".join(f"  {s};" for s in plan) + "\n")
            print(f"  Longest time a user query was stuck: {ms(better.stopped * 1000)} instead of {ms(result.stopped * 1000)}")
            results.append({"name": "safer version"} | better.data())
    if args.html:
        html(args.html, results)
        print(f"\nWrote {args.html}")
    return {"ok": 0, "careful": 1, "fail": 2}[result.verdict]
