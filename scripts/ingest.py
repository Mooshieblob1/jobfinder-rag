#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdf>=4.0", "python-docx>=1.1"]
# ///
"""Extract plain text from resume / CV / career documents.

Usage:
  ingest.py FILE [FILE ...]

Supports .pdf, .docx, .md, .txt (and .doc is rejected with guidance). Each file's
text is written to ~/.jobfinder/profile/raw/<name>.txt and echoed to stdout under
a clear === header === so the calling skill can read everything in one pass and
synthesize the structured profile.

Extraction only — this script does NOT interpret content. The skill (Claude) turns
the raw text into profile.json / profile.md.
"""

from __future__ import annotations

import sys
from pathlib import Path

import jf_common as jf


def extract_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")  # try empty password
        except Exception:  # noqa: BLE001
            raise RuntimeError(
                "PDF is password-protected. Remove the password and re-export."
            )
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages).strip()
    if not text:
        raise RuntimeError(
            "No text layer found — this looks like a scanned/image PDF. "
            "Export a text-based PDF (or paste the text into a .txt/.md file)."
        )
    return text


def extract_docx(path: Path) -> str:
    import docx

    doc = docx.Document(str(path))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts).strip()


def extract_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").strip()


EXTRACTORS = {
    ".pdf": extract_pdf,
    ".docx": extract_docx,
    ".md": extract_text,
    ".markdown": extract_text,
    ".txt": extract_text,
    ".text": extract_text,
    ".rtf": extract_text,
}


def ingest_one(path: Path) -> tuple[str, str | None]:
    """Return (text, error). Exactly one is non-None."""
    if not path.exists():
        return "", f"file not found: {path}"
    ext = path.suffix.lower()
    if ext == ".doc":
        return "", (".doc (old Word format) is not supported — open it and "
                    "'Save As' .docx or PDF, then re-run.")
    fn = EXTRACTORS.get(ext)
    if fn is None:
        return "", f"unsupported file type '{ext}' (use pdf, docx, md, or txt)."
    try:
        text = fn(path)
    except Exception as e:  # noqa: BLE001
        return "", str(e)
    if not text:
        return "", "no text extracted (file appears empty)."
    return text, None


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: ingest.py FILE [FILE ...]", file=sys.stderr)
        sys.exit(2)

    jf.ensure_dirs()
    any_ok = False
    for arg in sys.argv[1:]:
        path = Path(arg).expanduser()
        text, err = ingest_one(path)
        if err:
            print(f"=== {path.name} — ERROR ===", flush=True)
            print(f"[skip] {err}\n", flush=True)
            continue
        out = jf.PROFILE_RAW_DIR / (path.stem + ".txt")
        out.write_text(text, encoding="utf-8")
        any_ok = True
        print(f"=== {path.name} ({len(text)} chars → {out}) ===")
        print(text)
        print()

    if not any_ok:
        print("No documents ingested successfully.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
