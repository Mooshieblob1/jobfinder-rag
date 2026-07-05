#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Search orchestrator: fan out to enabled sources, normalize, dedupe, store.

Usage:
  search.py --what "devops engineer" [--where Sydney] [--salary-min 120000]
            [--max-days-old 30] [--source all|adzuna|wfa] [--all-seen] [--pages N]

Pipeline:
  1. Query each enabled source (Adzuna primary; WFA best-effort, never fatal).
  2. Geolock backstop: drop any listing that fails the Australian-location check.
  3. Dedupe across sources (same url, or same normalized title+company).
  4. upsert_seen(): insert never-before-seen jobs; by default emit ONLY the new
     ones (so repeat searches stay quiet). --all-seen emits everything found.

Emits a JSON object to stdout: {"query": {...}, "new_count", "total_found",
"listings": [...]}. Listings are compact (snippet descriptions) to keep Claude's
context lean; Claude then scores them against the profile.
"""

from __future__ import annotations

import argparse
import json
import re
import sys

import jf_common as jf
import adzuna
import wfa


def run_search(
    what: str,
    where: str = "",
    salary_min: int | None = None,
    max_days_old: int | None = None,
    source: str = "all",
    pages: int = 1,
    cfg: dict | None = None,
) -> tuple[list[jf.Listing], list[jf.Listing]]:
    """Return (new_listings, all_found_deduped)."""
    cfg = cfg or jf.load_config()
    sources_cfg = cfg.get("sources", {})
    found: list[jf.Listing] = []

    want_adzuna = source in ("all", "adzuna") and sources_cfg.get("adzuna", True)
    want_wfa = source in ("all", "wfa") and sources_cfg.get("wfa", True)

    if want_adzuna:
        found.extend(adzuna.search(
            what=what, where=where, salary_min=salary_min,
            max_days_old=max_days_old, pages=pages, cfg=cfg,
        ))
    if want_wfa:
        # WFA is best-effort and returns [] on any error.
        found.extend(wfa.search(
            search_text=what, job_age=max_days_old, where=where, pages=pages,
        ))

    found = [l for l in found if jf.is_australian(l.location)]  # geolock backstop
    deduped = _dedupe(found)
    new = jf.upsert_seen(deduped)
    return new, deduped


def _dedupe(listings: list[jf.Listing]) -> list[jf.Listing]:
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    out: list[jf.Listing] = []
    for l in listings:
        if l.id in seen_ids:
            continue
        key = _fuzzy_key(l)
        if key and key in seen_keys:
            continue
        seen_ids.add(l.id)
        if key:
            seen_keys.add(key)
        out.append(l)
    return out


def _fuzzy_key(l: jf.Listing) -> str:
    if l.url:
        # strip tracking query params for a stabler match
        base = l.url.split("?", 1)[0].rstrip("/")
    else:
        base = ""
    t = re.sub(r"[^a-z0-9]+", "", l.title.lower())
    c = re.sub(r"[^a-z0-9]+", "", l.company.lower())
    return f"{t}|{c}" if (t and c) else base


def main() -> None:
    p = argparse.ArgumentParser(description="Search Australian job sources.")
    p.add_argument("--what", required=True)
    p.add_argument("--where", default="")
    p.add_argument("--salary-min", type=int)
    p.add_argument("--max-days-old", type=int)
    p.add_argument("--source", default="all", choices=["all", "adzuna", "wfa"])
    p.add_argument("--pages", type=int, default=1)
    p.add_argument("--all-seen", action="store_true",
                   help="emit every listing found, not just newly-seen ones")
    args = p.parse_args()

    cfg = jf.load_config()
    # Apply configured defaults when the caller didn't specify.
    d = cfg.get("defaults", {})
    where = args.where or d.get("where", "")
    salary_min = args.salary_min if args.salary_min is not None else d.get("salary_min")
    max_days_old = args.max_days_old if args.max_days_old is not None else d.get("max_days_old")

    try:
        new, found = run_search(
            what=args.what, where=where, salary_min=salary_min,
            max_days_old=max_days_old, source=args.source, pages=args.pages, cfg=cfg,
        )
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    emit = found if args.all_seen else new
    out = {
        "query": {"what": args.what, "where": where, "salary_min": salary_min,
                  "max_days_old": max_days_old, "source": args.source},
        "new_count": len(new),
        "total_found": len(found),
        "emitted": len(emit),
        "listings": [jf.listing_public(l) for l in emit],
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
