#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Adzuna Australia job-search adapter.

Importable (search()) and runnable (CLI, prints normalized JSON).

Geolock: the country segment of the URL is the hardcoded constant
jf.ADZUNA_COUNTRY == "au". There is deliberately no flag, env var, or config key
to change it — the AU index only returns Australian listings with AUD salaries.

Docs: https://developer.adzuna.com/  (register free for app_id + app_key)
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

import jf_common as jf

BASE = f"https://api.adzuna.com/v1/api/jobs/{jf.ADZUNA_COUNTRY}/search"
MAX_PER_PAGE = 50


def search(
    what: str,
    where: str = "",
    salary_min: int | None = None,
    max_days_old: int | None = None,
    distance: int | None = None,
    full_time: bool = False,
    pages: int = 1,
    cfg: dict | None = None,
) -> list[jf.Listing]:
    cfg = cfg or jf.load_config()
    app_id, app_key = jf.adzuna_creds(cfg)
    if not app_id or not app_key:
        raise RuntimeError(
            "Adzuna credentials missing. Run: /jobfinder:setup "
            "(or configure.py --set-adzuna)."
        )

    listings: list[jf.Listing] = []
    with httpx.Client(timeout=30) as client:
        for page in range(1, max(1, pages) + 1):
            params = {
                "app_id": app_id,
                "app_key": app_key,
                "results_per_page": MAX_PER_PAGE,
                "what": what,
                "content-type": "application/json",
                "sort_by": "relevance",
            }
            if where:
                params["where"] = where
            if salary_min:
                params["salary_min"] = int(salary_min)
            if max_days_old:
                params["max_days_old"] = int(max_days_old)
            if distance:
                params["distance"] = int(distance)
            if full_time:
                params["full_time"] = 1

            data = _get_with_retry(client, f"{BASE}/{page}", params)
            results = data.get("results", [])
            listings.extend(jf.normalize_adzuna(item) for item in results)
            if len(results) < MAX_PER_PAGE:
                break  # last page
    return listings


def _get_with_retry(client: httpx.Client, url: str, params: dict,
                    attempts: int = 4) -> dict:
    delay = 2.0
    for i in range(attempts):
        r = client.get(url, params=params)
        if r.status_code == 429:  # rate limited
            if i == attempts - 1:
                r.raise_for_status()
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 401:
            raise RuntimeError(
                "Adzuna returned 401 Unauthorized — check your app_id/app_key "
                "with /jobfinder:setup."
            )
        r.raise_for_status()
        return r.json()
    return {}


def main() -> None:
    p = argparse.ArgumentParser(description="Search Adzuna Australia.")
    p.add_argument("--what", required=True, help="keywords, e.g. 'devops engineer'")
    p.add_argument("--where", default="", help="AU location, e.g. Sydney")
    p.add_argument("--salary-min", type=int)
    p.add_argument("--max-days-old", type=int)
    p.add_argument("--distance", type=int, help="km radius around --where")
    p.add_argument("--full-time", action="store_true")
    p.add_argument("--pages", type=int, default=1)
    args = p.parse_args()

    try:
        results = search(
            what=args.what, where=args.where, salary_min=args.salary_min,
            max_days_old=args.max_days_old, distance=args.distance,
            full_time=args.full_time, pages=args.pages,
        )
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    print(json.dumps([jf.listing_public(l) for l in results], indent=2))


if __name__ == "__main__":
    main()
