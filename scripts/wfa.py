#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Workforce Australia (workforceaustralia.gov.au) job-search adapter.

IMPORTANT: Workforce Australia has NO official public search API. This talks to
the unauthenticated internal JSON API that the site's own front-end uses. It is
undocumented and could change or gain bot-protection without notice, so this
adapter is BEST-EFFORT: on any error (network, non-200, parse) it prints a
warning to stderr and returns an empty list — it never raises into the search
pipeline. Adzuna remains the reliable primary source.

Geolock: Workforce Australia is an Australian-government board — every listing is
Australian by construction.

Importable: search(), detail(). Runnable: --search-text / --detail CLI.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

import jf_common as jf

API = "https://www.workforceaustralia.gov.au/api/v1/global/vacancies"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept": "application/json"}


def search(
    search_text: str,
    job_age: int | None = None,
    where: str = "",
    pages: int = 1,
) -> list[jf.Listing]:
    """Best-effort search. Returns [] on any failure (warning to stderr)."""
    listings: list[jf.Listing] = []
    try:
        with httpx.Client(timeout=30, headers=HEADERS) as client:
            for page in range(1, max(1, pages) + 1):
                params = {
                    "searchText": search_text,
                    "pageNumber": page,
                    "sort": "DateAddedDescending",
                }
                if job_age:
                    params["jobAge"] = int(job_age)
                r = client.get(f"{API}/", params=params)
                if r.status_code != 200:
                    _warn(f"HTTP {r.status_code} on page {page}")
                    break
                items = _extract_items(r.json())
                if not items:
                    break
                listings.extend(jf.normalize_wfa(it) for it in items)
                _respect_rate_limit(r)
    except Exception as e:  # noqa: BLE001
        _warn(f"{type(e).__name__}: {e}")
        return []

    # locationCodes are undocumented, so we search nationwide and post-filter by
    # the human-readable location label when the user asked for a place.
    if where:
        w = where.lower()
        listings = [l for l in listings if w in l.location.lower()] or listings
    return listings


def detail(vacancy_id: str) -> dict | None:
    """Fetch the full vacancy record (Adzuna truncates; WFA gives full text)."""
    vid = vacancy_id.split(":", 1)[-1]  # accept "wfa:123" or "123"
    try:
        with httpx.Client(timeout=30, headers=HEADERS) as client:
            r = client.get(f"{API}/{vid}")
            if r.status_code != 200:
                _warn(f"detail HTTP {r.status_code}")
                return None
            return r.json()
    except Exception as e:  # noqa: BLE001
        _warn(f"detail {type(e).__name__}: {e}")
        return None


def _extract_items(payload) -> list[dict]:
    """The API has used a few envelope shapes over time — handle them all."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("vacancies", "results", "items", "data", "value"):
            v = payload.get(key)
            if isinstance(v, list):
                return v
    return []


def _respect_rate_limit(r: httpx.Response) -> None:
    remaining = r.headers.get("x-rate-limit-remaining")
    reset = r.headers.get("x-rate-limit-reset")
    try:
        if remaining is not None and int(remaining) <= 1 and reset:
            time.sleep(min(float(reset), 10.0))
    except (TypeError, ValueError):
        pass


def _warn(msg: str) -> None:
    print(f"[wfa] warning: {msg} — skipping Workforce Australia results.",
          file=sys.stderr)


def main() -> None:
    p = argparse.ArgumentParser(description="Search Workforce Australia (best-effort).")
    p.add_argument("--search-text")
    p.add_argument("--where", default="")
    p.add_argument("--job-age", type=int)
    p.add_argument("--pages", type=int, default=1)
    p.add_argument("--detail", metavar="VACANCY_ID",
                   help="fetch full detail for one vacancy id")
    args = p.parse_args()

    if args.detail:
        d = detail(args.detail)
        print(json.dumps(d, indent=2) if d else "null")
        return

    if not args.search_text:
        p.error("--search-text or --detail is required")

    results = search(args.search_text, job_age=args.job_age,
                     where=args.where, pages=args.pages)
    print(json.dumps([jf.listing_public(l) for l in results], indent=2))


if __name__ == "__main__":
    main()
