#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27"]
# ///
"""Manage ~/.jobfinder/config.json and run live health probes.

Usage:
  configure.py --set-adzuna            # prompt on stdin for app_id + app_key
  configure.py --set-defaults          # prompt for default location / salary / recency
  configure.py --set-source wfa on|off # toggle a job source
  configure.py --check                 # live probe each enabled source, print PASS/FAIL
  configure.py --show                  # print config with the key masked

Keys are read from stdin (never passed as argv) so they don't land in shell
history or the tool-call transcript. --check does the smallest possible request
per source and reports actionable errors.
"""

from __future__ import annotations

import argparse
import getpass
import sys

import jf_common as jf


def _prompt(label: str, secret: bool = False, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    if secret:
        val = getpass.getpass(f"{label}{suffix}: ").strip()
    else:
        sys.stderr.write(f"{label}{suffix}: ")
        sys.stderr.flush()
        val = sys.stdin.readline().strip()
    return val or default


def set_adzuna() -> None:
    cfg = jf.load_config()
    print("Enter your Adzuna API credentials (free at "
          "https://developer.adzuna.com/). Input is not echoed.", file=sys.stderr)
    app_id = _prompt("Adzuna app_id", secret=True)
    app_key = _prompt("Adzuna app_key", secret=True)
    if not app_id or not app_key:
        print("ERROR: both app_id and app_key are required.", file=sys.stderr)
        sys.exit(1)
    cfg["adzuna"]["app_id"] = app_id
    cfg["adzuna"]["app_key"] = app_key
    jf.save_config(cfg)
    print("Saved Adzuna credentials to ~/.jobfinder/config.json (chmod 600).")


def set_defaults() -> None:
    cfg = jf.load_config()
    d = cfg["defaults"]
    d["where"] = _prompt("Default location (blank = all Australia)",
                         default=d.get("where", ""))
    salary = _prompt("Default minimum salary AUD (blank = none)",
                     default=str(d.get("salary_min") or ""))
    d["salary_min"] = int(salary) if salary.isdigit() else None
    days = _prompt("Only jobs posted within N days",
                   default=str(d.get("max_days_old") or 30))
    d["max_days_old"] = int(days) if days.isdigit() else 30
    jf.save_config(cfg)
    print("Saved defaults.")


def set_source(name: str, state: str) -> None:
    cfg = jf.load_config()
    if name not in cfg["sources"]:
        print(f"ERROR: unknown source '{name}'. Known: "
              f"{', '.join(cfg['sources'])}", file=sys.stderr)
        sys.exit(1)
    cfg["sources"][name] = state.lower() in ("on", "true", "1", "yes")
    jf.save_config(cfg)
    print(f"Source '{name}' set to {cfg['sources'][name]}.")


def show() -> None:
    cfg = jf.load_config()
    app_id, app_key = jf.adzuna_creds(cfg)
    masked = (app_key[:3] + "…" + app_key[-2:]) if len(app_key) > 5 else ("set" if app_key else "unset")
    print(f"Data dir:      {jf.DATA_DIR}")
    print(f"Adzuna app_id: {'set' if app_id else 'unset'}")
    print(f"Adzuna app_key: {masked}")
    print(f"Sources:       {cfg['sources']}")
    print(f"Defaults:      {cfg['defaults']}")


def check() -> None:
    cfg = jf.load_config()
    ok = True

    if cfg["sources"].get("adzuna", True):
        ok &= _check_adzuna(cfg)
    else:
        print("Adzuna:  SKIP (disabled in config)")

    if cfg["sources"].get("wfa", True):
        _check_wfa()  # best-effort source: never fails the overall check
    else:
        print("WFA:     SKIP (disabled in config)")

    sys.exit(0 if ok else 1)


def _check_adzuna(cfg) -> bool:
    import httpx
    app_id, app_key = jf.adzuna_creds(cfg)
    if not app_id or not app_key:
        print("Adzuna:  FAIL — no credentials. Run: configure.py --set-adzuna")
        return False
    url = f"https://api.adzuna.com/v1/api/jobs/{jf.ADZUNA_COUNTRY}/search/1"
    params = {"app_id": app_id, "app_key": app_key, "results_per_page": 1,
              "what": "engineer", "content-type": "application/json"}
    try:
        r = httpx.get(url, params=params, timeout=20)
        if r.status_code == 401:
            print("Adzuna:  FAIL — 401 unauthorized. Check app_id/app_key.")
            return False
        r.raise_for_status()
        count = r.json().get("count", 0)
        print(f"Adzuna:  PASS — reachable, {count} jobs match a test query.")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"Adzuna:  FAIL — {type(e).__name__}: {e}")
        return False


def _check_wfa() -> None:
    import httpx
    url = "https://www.workforceaustralia.gov.au/api/v1/global/vacancies/"
    headers = {"User-Agent": "Mozilla/5.0 (jobfinder health check)",
               "Accept": "application/json"}
    params = {"searchText": "engineer", "pageNumber": 1}
    try:
        r = httpx.get(url, params=params, headers=headers, timeout=20)
        if r.status_code == 200:
            print("WFA:     PASS — internal API reachable.")
        else:
            print(f"WFA:     WARN — HTTP {r.status_code} (best-effort source; "
                  "searches will fall back to Adzuna only).")
    except Exception as e:  # noqa: BLE001
        print(f"WFA:     WARN — {type(e).__name__} (best-effort source; "
              "searches will fall back to Adzuna only).")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--set-adzuna", action="store_true")
    p.add_argument("--set-defaults", action="store_true")
    p.add_argument("--set-source", nargs=2, metavar=("NAME", "ON/OFF"))
    p.add_argument("--check", action="store_true")
    p.add_argument("--show", action="store_true")
    args = p.parse_args()

    if args.set_adzuna:
        set_adzuna()
    elif args.set_defaults:
        set_defaults()
    elif args.set_source:
        set_source(args.set_source[0], args.set_source[1])
    elif args.check:
        check()
    elif args.show:
        show()
    else:
        p.print_help()


if __name__ == "__main__":
    main()
