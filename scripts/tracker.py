#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Application pipeline tracker (SQLite, stdlib only).

The jobs table doubles as the seen-listings cache (status 'seen') and the
application pipeline (saved / applied / interviewing / offer / rejected /
archived). Every status change is logged to the events table.

Subcommands:
  add    JSON            add/replace a listing from a JSON object on argv or stdin
  status ID STATUS       set status (saved|applied|interviewing|offer|rejected|archived|seen)
  save   ID              shortcut for: status ID saved
  applied ID             shortcut for: status ID applied
  note   ID TEXT...      attach a free-text note (logged as an event)
  score  ID N [REASON]   store Claude's 0-100 match score + reason
  show   ID              print one job (+ its events) as JSON
  list   [--status S] [--json]   list pipeline jobs (non-'seen' by default)
"""

from __future__ import annotations

import argparse
import json
import sys

import jf_common as jf


def _cmd_add(args) -> None:
    payload = args.json if args.json else sys.stdin.read()
    obj = json.loads(payload)
    items = obj if isinstance(obj, list) else [obj]
    conn = jf.db()
    ts = jf.now_iso()
    with conn:
        for it in items:
            conn.execute(
                """INSERT INTO jobs (id, source, title, company, location,
                       salary_min, salary_max, currency, url, description,
                       posted_at, first_seen_at, status, updated_at)
                   VALUES (:id, :source, :title, :company, :location,
                       :salary_min, :salary_max, :currency, :url, :description,
                       :posted_at, :ts, 'seen', :ts)
                   ON CONFLICT(id) DO UPDATE SET
                       title=excluded.title, company=excluded.company,
                       location=excluded.location, url=excluded.url,
                       updated_at=excluded.updated_at""",
                {
                    "id": it["id"], "source": it.get("source", ""),
                    "title": it.get("title", ""), "company": it.get("company", ""),
                    "location": it.get("location", ""),
                    "salary_min": it.get("salary_min"),
                    "salary_max": it.get("salary_max"),
                    "currency": it.get("currency", "AUD"),
                    "url": it.get("url", ""),
                    "description": it.get("description", ""),
                    "posted_at": it.get("posted_at", ""), "ts": ts,
                },
            )
    conn.close()
    print(f"added/updated {len(items)} job(s)")


def _set_status(job_id: str, status: str, note: str = "") -> None:
    if status not in jf.VALID_STATUSES:
        print(f"ERROR: invalid status '{status}'. Valid: "
              f"{', '.join(jf.VALID_STATUSES)}", file=sys.stderr)
        sys.exit(1)
    conn = jf.db()
    with conn:
        cur = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,))
        if not cur.fetchone():
            print(f"ERROR: no job with id '{job_id}'. Search first, or "
                  "tracker.py add.", file=sys.stderr)
            sys.exit(1)
        conn.execute("UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                     (status, jf.now_iso(), job_id))
        jf.log_event(conn, job_id, f"status:{status}", note)
    conn.close()
    print(f"{job_id} -> {status}")


def _cmd_note(args) -> None:
    text = " ".join(args.text)
    conn = jf.db()
    with conn:
        jf.log_event(conn, args.id, "note", text)
        conn.execute("UPDATE jobs SET updated_at = ? WHERE id = ?",
                     (jf.now_iso(), args.id))
    conn.close()
    print(f"noted on {args.id}")


def _cmd_score(args) -> None:
    reason = " ".join(args.reason) if args.reason else ""
    conn = jf.db()
    with conn:
        conn.execute(
            "UPDATE jobs SET score = ?, score_reason = ?, updated_at = ? WHERE id = ?",
            (args.n, reason, jf.now_iso(), args.id),
        )
    conn.close()
    print(f"{args.id} scored {args.n}")


def _cmd_show(args) -> None:
    conn = jf.db()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
    if not row:
        print(f"ERROR: no job with id '{args.id}'", file=sys.stderr)
        sys.exit(1)
    events = conn.execute(
        "SELECT ts, type, note FROM events WHERE job_id = ? ORDER BY ts", (args.id,)
    ).fetchall()
    conn.close()
    obj = dict(row)
    obj["events"] = [dict(e) for e in events]
    print(json.dumps(obj, indent=2))


def _cmd_list(args) -> None:
    conn = jf.db()
    if args.status:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = ? ORDER BY updated_at DESC",
            (args.status,),
        ).fetchall()
    else:
        # pipeline view: everything the user has engaged with (not raw 'seen')
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status != 'seen' ORDER BY updated_at DESC"
        ).fetchall()
    conn.close()

    if args.json:
        print(json.dumps([dict(r) for r in rows], indent=2))
        return

    if not rows:
        print("No tracked applications yet. Save one with: "
              "/jobfinder:track save <id>")
        return
    for r in rows:
        salary = _fmt_salary(r["salary_min"], r["salary_max"])
        print(f"[{r['status']:<12}] {r['title']}  —  {r['company']}  "
              f"({r['location']}) {salary}")
        print(f"    id={r['id']}  updated={r['updated_at']}  url={r['url']}")


def _fmt_salary(lo, hi) -> str:
    if not lo and not hi:
        return ""
    if lo and hi:
        return f"A${int(lo):,}–A${int(hi):,}"
    return f"A${int(lo or hi):,}"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add"); a.add_argument("json", nargs="?")
    a.set_defaults(func=_cmd_add)

    s = sub.add_parser("status"); s.add_argument("id"); s.add_argument("status")
    s.set_defaults(func=lambda ar: _set_status(ar.id, ar.status))

    shortcuts = {"save": "saved", "applied": "applied", "interviewing": "interviewing",
                 "offer": "offer", "rejected": "rejected", "archived": "archived"}
    for name, status in shortcuts.items():
        sp = sub.add_parser(name); sp.add_argument("id")
        sp.set_defaults(func=(lambda st: lambda ar: _set_status(ar.id, st))(status))

    n = sub.add_parser("note"); n.add_argument("id"); n.add_argument("text", nargs="+")
    n.set_defaults(func=_cmd_note)

    sc = sub.add_parser("score"); sc.add_argument("id"); sc.add_argument("n", type=int)
    sc.add_argument("reason", nargs="*"); sc.set_defaults(func=_cmd_score)

    sh = sub.add_parser("show"); sh.add_argument("id"); sh.set_defaults(func=_cmd_show)

    ls = sub.add_parser("list"); ls.add_argument("--status"); ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=_cmd_list)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
