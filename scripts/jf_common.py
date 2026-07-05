"""Shared helpers for the jobfinder plugin scripts.

Imported (not run) by the other scripts in this directory. `uv run <script>.py`
puts the script's own directory first on sys.path, so a sibling `import jf_common`
resolves without any packaging.

Responsibilities:
  * Locate and create the ~/.jobfinder data directory.
  * Load config (env vars override config.json).
  * Open the SQLite database and migrate the schema on demand.
  * Define the normalized Listing shape and per-source normalizers.
  * Provide upsert_seen(): insert never-before-seen listings, return the new ones.

No third-party dependencies — stdlib only — so every script that imports this
stays cheap to launch.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #

# Everything the user owns lives here, in the home directory, NOT in the plugin
# install dir (which changes on every update) and NEVER in the git repo.
DATA_DIR = Path(os.environ.get("JOBFINDER_HOME", Path.home() / ".jobfinder"))
CONFIG_PATH = DATA_DIR / "config.json"
PROFILE_DIR = DATA_DIR / "profile"
PROFILE_RAW_DIR = PROFILE_DIR / "raw"
PROFILE_JSON = PROFILE_DIR / "profile.json"
PROFILE_MD = PROFILE_DIR / "profile.md"
DB_PATH = DATA_DIR / "jobfinder.db"
APPLICATIONS_DIR = DATA_DIR / "applications"

# The one geolock constant. Adzuna's country index; Australian states/territories
# used to sanity-check every listing's location before it is stored.
ADZUNA_COUNTRY = "au"
AU_STATES = {
    "australia", "nsw", "new south wales", "vic", "victoria", "qld", "queensland",
    "sa", "south australia", "wa", "western australia", "tas", "tasmania",
    "act", "australian capital territory", "nt", "northern territory",
}
# Major AU cities — helps accept listings whose location string omits the state.
AU_CITIES = {
    "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra", "hobart",
    "darwin", "gold coast", "newcastle", "wollongong", "geelong", "townsville",
    "cairns", "toowoomba", "ballarat", "bendigo", "launceston",
}


def ensure_dirs() -> None:
    """Create the data directory tree if it does not exist yet."""
    for d in (DATA_DIR, PROFILE_DIR, PROFILE_RAW_DIR, APPLICATIONS_DIR):
        d.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG: dict[str, Any] = {
    "adzuna": {"app_id": "", "app_key": ""},
    "sources": {"adzuna": True, "wfa": True},
    "defaults": {"where": "", "salary_min": None, "max_days_old": 30},
}


def load_config() -> dict[str, Any]:
    """Return config, merging file contents over defaults.

    Env vars ADZUNA_APP_ID / ADZUNA_APP_KEY take precedence over the file so a
    smoke test or CI run can supply keys without writing them to disk.
    """
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if CONFIG_PATH.exists():
        try:
            stored = json.loads(CONFIG_PATH.read_text())
        except (json.JSONDecodeError, OSError):
            stored = {}
        _deep_merge(cfg, stored)

    env_id = os.environ.get("ADZUNA_APP_ID")
    env_key = os.environ.get("ADZUNA_APP_KEY")
    if env_id:
        cfg["adzuna"]["app_id"] = env_id
    if env_key:
        cfg["adzuna"]["app_key"] = env_key
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    """Write config.json with owner-only permissions (0600)."""
    ensure_dirs()
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass  # best effort (e.g. on filesystems without POSIX perms)


def adzuna_creds(cfg: dict[str, Any] | None = None) -> tuple[str, str]:
    cfg = cfg or load_config()
    return cfg["adzuna"].get("app_id", ""), cfg["adzuna"].get("app_key", "")


def _deep_merge(base: dict, overlay: dict) -> None:
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v


# --------------------------------------------------------------------------- #
# Listing model + normalizers
# --------------------------------------------------------------------------- #


@dataclass
class Listing:
    """One job, normalized across sources. `id` is "<source>:<native id>"."""

    id: str
    source: str
    title: str
    company: str
    location: str
    url: str
    description: str = ""
    salary_min: float | None = None
    salary_max: float | None = None
    currency: str = "AUD"  # geolock: always AUD
    posted_at: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d["raw"] = json.dumps(d["raw"], ensure_ascii=False)
        return d


def is_australian(location: str) -> bool:
    """Heuristic AU check used as a geolock backstop in the orchestrator."""
    loc = (location or "").lower()
    if not loc:
        return True  # don't discard on missing data; source is already AU-scoped
    tokens = set(re.split(r"[\s,/|-]+", loc))
    if tokens & AU_STATES or tokens & AU_CITIES:
        return True
    # multi-word matches (e.g. "new south wales")
    return any(s in loc for s in AU_STATES | AU_CITIES)


def normalize_adzuna(item: dict[str, Any]) -> Listing:
    loc = item.get("location", {}) or {}
    company = item.get("company", {}) or {}
    category = item.get("category", {}) or {}
    return Listing(
        id=f"adzuna:{item.get('id', '')}",
        source="adzuna",
        title=(item.get("title") or "").strip(),
        company=(company.get("display_name") or "").strip(),
        location=(loc.get("display_name") or "").strip(),
        url=item.get("redirect_url", ""),
        description=(item.get("description") or "").strip(),
        salary_min=_num(item.get("salary_min")),
        salary_max=_num(item.get("salary_max")),
        currency="AUD",
        posted_at=item.get("created", ""),
        raw={"category": category.get("label", ""),
             "salary_is_predicted": item.get("salary_is_predicted")},
    )


def normalize_wfa(item: dict[str, Any]) -> Listing:
    loc = item.get("location", {}) or {}
    location = loc.get("label") if isinstance(loc, dict) else (loc or "")
    vid = item.get("vacancyId") or item.get("id") or ""
    return Listing(
        id=f"wfa:{vid}",
        source="wfa",
        title=(item.get("title") or "").strip(),
        company=(item.get("employerName") or item.get("employer") or "").strip(),
        location=(location or "").strip(),
        url=f"https://www.workforceaustralia.gov.au/individuals/jobs/details/{vid}",
        description=(item.get("description") or "").strip(),
        salary_min=None,
        salary_max=None,
        currency="AUD",
        posted_at=item.get("creationDate") or item.get("createdDate") or "",
        raw={"isApplyOnlineJob": item.get("isApplyOnlineJob")},
    )


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def listing_public(lst: "Listing", desc_limit: int = 400) -> dict[str, Any]:
    """Compact dict for JSON handed to Claude — description trimmed to a snippet."""
    d = asdict(lst)
    d["description"] = snippet(lst.description, desc_limit)
    d.pop("raw", None)
    return d


# --------------------------------------------------------------------------- #
# Database
# --------------------------------------------------------------------------- #

VALID_STATUSES = (
    "seen", "saved", "applied", "interviewing", "offer", "rejected", "archived",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            TEXT PRIMARY KEY,
    source        TEXT,
    title         TEXT,
    company       TEXT,
    location      TEXT,
    salary_min    REAL,
    salary_max    REAL,
    currency      TEXT DEFAULT 'AUD',
    url           TEXT,
    description   TEXT,
    posted_at     TEXT,
    first_seen_at TEXT,
    status        TEXT DEFAULT 'seen',
    score         INTEGER,
    score_reason  TEXT,
    raw           TEXT,
    updated_at    TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id  TEXT,
    ts      TEXT,
    type    TEXT,
    note    TEXT
);
CREATE TABLE IF NOT EXISTS searches (
    name        TEXT PRIMARY KEY,
    params      TEXT,
    created_at  TEXT,
    last_run_at TEXT
);
"""


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def db() -> sqlite3.Connection:
    """Open the database, creating the directory and schema on first use."""
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def upsert_seen(listings: Iterable[Listing]) -> list[Listing]:
    """Insert listings not already in `jobs`; return only the newly-inserted ones.

    Existing rows are left untouched (so a saved/applied job keeps its status and
    score). This makes the jobs table double as the seen-listings cache: the diff
    that powers alerts is simply "which of these ids were new".
    """
    conn = db()
    new: list[Listing] = []
    ts = now_iso()
    try:
        with conn:
            for lst in listings:
                cur = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (lst.id,))
                if cur.fetchone():
                    continue
                row = lst.to_row()
                row["first_seen_at"] = ts
                row["updated_at"] = ts
                row["status"] = "seen"
                conn.execute(
                    """INSERT INTO jobs
                       (id, source, title, company, location, salary_min,
                        salary_max, currency, url, description, posted_at,
                        first_seen_at, status, raw, updated_at)
                       VALUES
                       (:id, :source, :title, :company, :location, :salary_min,
                        :salary_max, :currency, :url, :description, :posted_at,
                        :first_seen_at, :status, :raw, :updated_at)""",
                    row,
                )
                new.append(lst)
    finally:
        conn.close()
    return new


def log_event(conn: sqlite3.Connection, job_id: str, type_: str, note: str = "") -> None:
    conn.execute(
        "INSERT INTO events (job_id, ts, type, note) VALUES (?, ?, ?, ?)",
        (job_id, now_iso(), type_, note),
    )


def snippet(text: str, limit: int = 400) -> str:
    """Collapse whitespace and truncate — keeps JSON handed to Claude compact."""
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
