#!/usr/bin/env bash
# End-to-end smoke test for the jobfinder plugin.
#
# Run on YOUR machine (not the build sandbox — the sandbox proxy blocks the job
# APIs). Requires uv and, for the live parts, Adzuna credentials:
#
#   export ADZUNA_APP_ID=xxxx
#   export ADZUNA_APP_KEY=yyyy
#   tests/smoke.sh
#
# Uses an isolated JOBFINDER_HOME so it never touches your real ~/.jobfinder.
# Exits non-zero on the first failure.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPTS="$ROOT/scripts"
export JOBFINDER_HOME="$(mktemp -d)"
trap 'rm -rf "$JOBFINDER_HOME"' EXIT

pass() { printf '  PASS  %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1"; exit 1; }

echo "jobfinder smoke test  (JOBFINDER_HOME=$JOBFINDER_HOME)"
echo

# --- Offline: tracker round-trip (no network, no keys) --------------------
echo "[1] tracker pipeline (offline)"
echo '{"id":"test:1","source":"test","title":"Platform Engineer","company":"Acme","location":"Sydney NSW","url":"https://example.com/1","salary_min":140000,"salary_max":170000,"currency":"AUD"}' \
  | uv run "$SCRIPTS/tracker.py" add >/dev/null
uv run "$SCRIPTS/tracker.py" save test:1 >/dev/null
uv run "$SCRIPTS/tracker.py" applied test:1 >/dev/null
uv run "$SCRIPTS/tracker.py" score test:1 88 "strong skills overlap" >/dev/null
uv run "$SCRIPTS/tracker.py" list --json | grep -q '"status": "applied"' \
  && pass "add -> save -> applied -> score round-trip" \
  || fail "tracker round-trip"

# --- Offline: ingest a text profile document ------------------------------
echo "[2] ingest (offline)"
DOC="$JOBFINDER_HOME/resume.md"
printf '# Jane Dev\nSenior Platform Engineer, 8 yrs. Kubernetes, Go, AWS. Sydney.\n' > "$DOC"
uv run "$SCRIPTS/ingest.py" "$DOC" | grep -q "Kubernetes" \
  && pass "extracts text from a document" || fail "ingest"

# --- Offline: apply channel detection + email scan ------------------------
echo "[2b] apply channel routing (offline)"
uv run "$SCRIPTS/apply.py" prep test:1 | grep -q '"channel": "form"' \
  && pass "no-email listing routes to the form channel" || fail "apply prep (form)"
printf 'To apply, email your CV to careers@acme.example.net today.\n' \
  | uv run "$SCRIPTS/apply.py" scan | grep -q 'careers@acme.example.net' \
  && pass "scan finds a genuine application email" || fail "apply scan (found)"
printf 'Questions? noreply@adzuna.com or info via our seek.com.au page.\n' \
  | uv run "$SCRIPTS/apply.py" scan | grep -q '"emails": \[\]' \
  && pass "scan filters no-reply / job-board noise" || fail "apply scan (noise)"

# --- Live: everything below needs Adzuna credentials ----------------------
if [[ -z "${ADZUNA_APP_ID:-}" || -z "${ADZUNA_APP_KEY:-}" ]]; then
  echo
  echo "SKIP live API tests — set ADZUNA_APP_ID and ADZUNA_APP_KEY to run them."
  echo "Offline tests passed."
  exit 0
fi

echo "[3] configure --check (live)"
uv run "$SCRIPTS/configure.py" --check | grep -q "Adzuna:  PASS" \
  && pass "Adzuna health check" || fail "Adzuna --check"

echo "[4] Adzuna search is AU-only, AUD (live)"
OUT="$(uv run "$SCRIPTS/adzuna.py" --what "software engineer" --where Sydney)"
echo "$OUT" | grep -q '"currency": "AUD"' && pass "salaries in AUD" || fail "currency"
echo "$OUT" | python3 -c '
import json,sys
data=json.load(sys.stdin)
assert data, "no listings returned"
bad=[l for l in data if l["location"] and not any(s in l["location"].lower() for s in ("australia","nsw","sydney","vic","qld","wa","sa","act","nt","tas","melbourne","brisbane","perth","adelaide"))]
sys.exit(1 if bad else 0)
' && pass "all locations look Australian" || fail "non-AU location leaked"

echo "[5] search dedupe (live)"
uv run "$SCRIPTS/search.py" --what "software engineer" --where Sydney >/dev/null
SECOND="$(uv run "$SCRIPTS/search.py" --what "software engineer" --where Sydney)"
echo "$SECOND" | grep -q '"new_count": 0' \
  && pass "repeat search yields 0 new (seen-cache works)" \
  || fail "dedupe (expected new_count 0 on repeat)"

echo "[6] alerts run-twice (live)"
uv run "$SCRIPTS/alerts.py" save smoke --what "software engineer" --where Sydney >/dev/null
uv run "$SCRIPTS/alerts.py" run smoke >/dev/null
AGAIN="$(uv run "$SCRIPTS/alerts.py" run smoke)"
echo "$AGAIN" | grep -q '"new_count": 0' \
  && pass "second alert run has no new jobs" || fail "alerts diff"

echo
echo "All smoke tests passed."
