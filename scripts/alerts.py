#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Saved-search alerts: persist searches, re-run them, surface only new jobs.

Subcommands:
  save   NAME --what "..." [--where ..] [--salary-min N] [--max-days-old N]
  list
  remove NAME
  run    [NAME]        run one saved search (or all); print ONLY listings not
                       seen before (they're inserted as this runs, so the next
                       run is quiet unless something genuinely new appears)

`run` delegates to search.run_search(), which already does the seen-diff via
upsert_seen(). Output mirrors search.py so the alerts skill can score new jobs
with the same rubric.
"""

from __future__ import annotations

import argparse
import json
import sys

import jf_common as jf
import search as search_mod


def _cmd_save(args) -> None:
    params = {
        "what": args.what, "where": args.where or "",
        "salary_min": args.salary_min, "max_days_old": args.max_days_old,
        "source": args.source,
    }
    conn = jf.db()
    with conn:
        conn.execute(
            """INSERT INTO searches (name, params, created_at, last_run_at)
               VALUES (?, ?, ?, NULL)
               ON CONFLICT(name) DO UPDATE SET params=excluded.params""",
            (args.name, json.dumps(params), jf.now_iso()),
        )
    conn.close()
    print(f"saved search '{args.name}': {params}")


def _cmd_list(args) -> None:
    conn = jf.db()
    rows = conn.execute(
        "SELECT name, params, last_run_at FROM searches ORDER BY name"
    ).fetchall()
    conn.close()
    if not rows:
        print("No saved searches. Create one with: "
              "/jobfinder:alerts save <name> <query>")
        return
    for r in rows:
        params = json.loads(r["params"])
        last = r["last_run_at"] or "never"
        print(f"• {r['name']}: what='{params.get('what')}' "
              f"where='{params.get('where')}' (last run: {last})")


def _cmd_remove(args) -> None:
    conn = jf.db()
    with conn:
        cur = conn.execute("DELETE FROM searches WHERE name = ?", (args.name,))
    conn.close()
    print(f"removed '{args.name}'" if cur.rowcount else f"no search named '{args.name}'")


def _cmd_run(args) -> None:
    conn = jf.db()
    if args.name:
        rows = conn.execute("SELECT name, params FROM searches WHERE name = ?",
                            (args.name,)).fetchall()
        if not rows:
            print(f"ERROR: no saved search named '{args.name}'", file=sys.stderr)
            conn.close()
            sys.exit(1)
    else:
        rows = conn.execute("SELECT name, params FROM searches ORDER BY name").fetchall()
    saved = [(r["name"], json.loads(r["params"])) for r in rows]
    conn.close()

    cfg = jf.load_config()
    report = []
    for name, params in saved:
        try:
            new, found = search_mod.run_search(
                what=params["what"], where=params.get("where", ""),
                salary_min=params.get("salary_min"),
                max_days_old=params.get("max_days_old"),
                source=params.get("source", "all"), cfg=cfg,
            )
        except Exception as e:  # noqa: BLE001
            report.append({"alert": name, "error": str(e)})
            continue
        conn = jf.db()
        with conn:
            conn.execute("UPDATE searches SET last_run_at = ? WHERE name = ?",
                         (jf.now_iso(), name))
        conn.close()
        report.append({
            "alert": name,
            "new_count": len(new),
            "total_found": len(found),
            "new_listings": [jf.listing_public(l) for l in new],
        })

    print(json.dumps({"alerts": report}, indent=2))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sv = sub.add_parser("save")
    sv.add_argument("name")
    sv.add_argument("--what", required=True)
    sv.add_argument("--where", default="")
    sv.add_argument("--salary-min", type=int)
    sv.add_argument("--max-days-old", type=int)
    sv.add_argument("--source", default="all", choices=["all", "adzuna", "wfa"])
    sv.set_defaults(func=_cmd_save)

    ls = sub.add_parser("list"); ls.set_defaults(func=_cmd_list)
    rm = sub.add_parser("remove"); rm.add_argument("name"); rm.set_defaults(func=_cmd_remove)
    rn = sub.add_parser("run"); rn.add_argument("name", nargs="?"); rn.set_defaults(func=_cmd_run)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
