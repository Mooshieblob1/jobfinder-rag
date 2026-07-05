#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Apply-flow mechanics for the hybrid /jobfinder:apply skill (stdlib only).

The skill (Claude) does the judgement — reading the ad, writing the cover letter,
deciding the channel. This script does the deterministic plumbing around it:

  prep  ID        Load a stored listing, detect whether the ad accepts an EMAIL
                  application or is FORM-only, and report the resume files +
                  profile the skill should use. Emits JSON.
  scan            Read ad text on stdin, emit any application emails found. Used
                  to re-check the FULL ad (which the skill WebFetches) because the
                  stored description is often a truncated snippet.
  clip            Read text on stdin, put it on the system clipboard (wl-copy /
                  xclip / xsel). For the form path: the cover letter is copied so
                  the user just pastes. Never fatal — reports what happened.
  b64  PATH       Base64-encode a resume file into the shape Gmail's create_draft
                  wants for an attachment. Emits JSON {filename, mimeType, content}.

No network, no third-party deps — cheap to launch, safe to run offline.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jf_common as jf

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# Localparts / domains that are never a genuine "send your application here"
# address, so we don't misfire the email path onto a no-reply or a tracking bot.
_BLOCK_LOCALPARTS = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster",
    "webmaster", "mailer-daemon", "bounce", "bounces", "unsubscribe",
    "privacy", "abuse", "support", "notifications", "notification",
}
_BLOCK_DOMAINS = (
    "adzuna.com", "adzuna.co.uk", "example.com", "example.org", "sentry.io",
    "wixpress.com", "sentry.wixpress.com", "seek.com.au", "indeed.com",
    "linkedin.com", "workforceaustralia.gov.au", "google.com", "facebook.com",
    "schema.org", "w3.org", "gravatar.com",
)


def find_emails(text: str) -> list[str]:
    """Return de-duped, lower-cased application emails, filtering obvious noise."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in EMAIL_RE.findall(text or ""):
        addr = raw.lower().strip(".")
        if addr in seen:
            continue
        local, _, domain = addr.partition("@")
        if local in _BLOCK_LOCALPARTS:
            continue
        if any(domain == d or domain.endswith("." + d) for d in _BLOCK_DOMAINS):
            continue
        seen.add(addr)
        out.append(addr)
    return out


_MIME = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".rtf": "application/rtf",
    ".odt": "application/vnd.oasis.opendocument.text",
}

# Real, sendable document types beat plain text; a .txt/.md is a last resort.
_RESUME_PREF = [".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md"]
_DOC_SUFFIXES = {".pdf", ".docx", ".doc", ".odt", ".rtf"}


def is_transcription_artifact(path: Path) -> bool:
    """True if the file is a Claude image-PDF transcription, not a real resume.

    These start with a marker line like
        === resume1.pdf (transcribed from image PDF by Claude) ===
    and must never be attached to a real application.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(5):
                line = fh.readline()
                if not line:
                    break
                s = line.strip()
                if not s:
                    continue
                low = s.lower()
                return low.startswith("===") and "transcrib" in low
    except OSError:
        return False
    return False


def pick_resume(files: list[str]) -> str | None:
    """Best attachable resume: preferred type, skipping transcription artifacts."""
    real = [f for f in files if not is_transcription_artifact(Path(f))]

    def rank(f: str) -> int:
        suf = Path(f).suffix.lower()
        return _RESUME_PREF.index(suf) if suf in _RESUME_PREF else len(_RESUME_PREF)

    real.sort(key=rank)
    return real[0] if real else None


def _cmd_prep(args) -> None:
    conn = jf.db()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
    conn.close()
    if not row:
        print(f"ERROR: no job with id '{args.id}'. Search for it first "
              "(/jobfinder:search) — searching stores the listing.",
              file=sys.stderr)
        sys.exit(1)

    haystack = f"{row['description'] or ''}\n{row['raw'] or ''}"
    emails = find_emails(haystack)
    resume_files = sorted(
        str(p) for p in jf.PROFILE_RAW_DIR.glob("*") if p.is_file()
    ) if jf.PROFILE_RAW_DIR.exists() else []

    app_dir = jf.APPLICATIONS_DIR / args.id
    app_dir.mkdir(parents=True, exist_ok=True)

    resume_primary = pick_resume(resume_files)
    artifacts = [f for f in resume_files if is_transcription_artifact(Path(f))]
    primary_suffix = Path(resume_primary).suffix.lower() if resume_primary else None
    if resume_primary is None:
        resume_note = (
            "NO attachable resume found. "
            + ("The only file(s) present are Claude transcription artifacts, which "
               "are not real resumes and must not be attached. "
               if artifacts else
               "The raw docs folder has no resume. ")
            + "Add a real PDF/DOCX via /jobfinder:profile before attaching."
        )
    elif primary_suffix not in _DOC_SUFFIXES:
        resume_note = (
            f"only a plain-text resume ({Path(resume_primary).name}) is available; "
            "prefer a PDF/DOCX for real applications."
        )
    else:
        resume_note = None

    out = {
        "id": row["id"],
        "source": row["source"],
        "title": row["title"],
        "company": row["company"],
        "location": row["location"],
        "url": row["url"],
        "salary_min": row["salary_min"],
        "salary_max": row["salary_max"],
        "currency": row["currency"],
        "posted_at": row["posted_at"],
        "status": row["status"],
        "channel": "email" if emails else "form",
        "emails": emails,
        "resume_files": resume_files,
        "resume_primary": resume_primary,
        "resume_is_document": primary_suffix in _DOC_SUFFIXES,
        "resume_artifacts": artifacts,
        "resume_note": resume_note,
        "profile_md": str(jf.PROFILE_MD) if jf.PROFILE_MD.exists() else None,
        "applications_dir": str(app_dir),
        "description_len": len(row["description"] or ""),
        "note": (
            "channel is a first guess from the STORED description, which is often "
            "a truncated snippet. Fetch the full ad (WebFetch the url, or wfa.py "
            "--detail) and pipe it through `apply.py scan` before deciding — an "
            "email may only appear in the full text."
        ),
    }
    print(json.dumps(out, indent=2))


def _cmd_scan(args) -> None:
    text = sys.stdin.read()
    print(json.dumps({"emails": find_emails(text)}, indent=2))


def _cmd_clip(args) -> None:
    text = sys.stdin.read()
    tools = [
        ("wl-copy", ["wl-copy"]),
        ("xclip", ["xclip", "-selection", "clipboard"]),
        ("xsel", ["xsel", "--clipboard", "--input"]),
    ]
    for name, cmd in tools:
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text.encode(), check=True)
        except (subprocess.CalledProcessError, OSError) as e:
            print(json.dumps({"copied": False, "tool": name, "error": str(e)}))
            return
        print(json.dumps({"copied": True, "tool": name, "bytes": len(text)}))
        return
    print(json.dumps({
        "copied": False, "tool": None,
        "error": "no clipboard tool found (install wl-clipboard, xclip, or xsel)",
    }))


def _cmd_b64(args) -> None:
    p = Path(args.path)
    if not p.is_file():
        print(f"ERROR: no such file: {p}", file=sys.stderr)
        sys.exit(1)
    if is_transcription_artifact(p) and not args.force:
        print(f"ERROR: '{p.name}' is a Claude transcription artifact, not a real "
              "resume — refusing to attach it to an application. Add a real "
              "PDF/DOCX via /jobfinder:profile, or pass --force to override.",
              file=sys.stderr)
        sys.exit(2)
    data = p.read_bytes()
    if len(data) > 24 * 1024 * 1024:
        print("ERROR: file exceeds Gmail's 25MB attachment limit; link it from "
              "Drive instead.", file=sys.stderr)
        sys.exit(1)
    out = {
        "filename": p.name,
        "mimeType": _MIME.get(p.suffix.lower(), "application/octet-stream"),
        "content": base64.b64encode(data).decode("ascii"),
    }
    print(json.dumps(out))


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("prep", help="detect channel + gather inputs for a listing")
    pr.add_argument("id")
    pr.set_defaults(func=_cmd_prep)

    sc = sub.add_parser("scan", help="extract application emails from stdin text")
    sc.set_defaults(func=_cmd_scan)

    cl = sub.add_parser("clip", help="copy stdin text to the system clipboard")
    cl.set_defaults(func=_cmd_clip)

    b = sub.add_parser("b64", help="base64-encode a resume for a Gmail attachment")
    b.add_argument("path")
    b.add_argument("--force", action="store_true",
                   help="attach even a transcription artifact (not recommended)")
    b.set_defaults(func=_cmd_b64)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
