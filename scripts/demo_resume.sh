#!/usr/bin/env bash
# One live local read-only session, a real SIGINT, recovery and offline replay.
set -eu
umask 077
cd "$(dirname "$0")/.."
py=e2e-preparation-v1/.venv/bin/python
h=locagent-harness
runs="${RUNS_DIR:-$h/runs}"
sid="${SESSION_ID:-resume-memory-$(date +%Y%m%d-%H%M%S)}"
creds="${CREDENTIALS:-$HOME/.config/locagent/deepseek.env}"
case_id=dask__dask-10796
if [[ -e "$runs/$sid.jsonl" || -e "$runs/$sid.ledger.json" || -e "$runs/$sid" ]]; then
    echo 'Session ID already exists. Use session.py resume for an existing run.' >&2
    exit 1
fi
echo "Starting $sid on $case_id; shared ceiling CNY 0.50"
rc=0
"$py" -B "$h/session.py" --runs-dir "$runs" locate --session-id "$sid" --id "$case_id" \
    --strategy memory --context-tokens 8192 --limit-cny 0.5 --credentials "$creds" --demo-sigint || rc=$?
if [[ "$rc" != 130 ]]; then
    echo "Expected a SIGINT exit (130), got $rc. The journal and ledger are preserved; no new run was scheduled." >&2
    exit 1
fi
"$py" -B "$h/verify_demo_resume.py" before "$runs" "$sid"
echo "Resuming $sid with its original ledger"
"$py" -B "$h/session.py" --runs-dir "$runs" resume "$sid" --credentials "$creds"
"$py" -B "$h/session.py" --runs-dir "$runs" replay "$sid" > "$runs/$sid/replay.jsonl"
"$py" -B "$h/verify_demo_resume.py" after "$runs" "$sid"
"$py" -B "$h/session_viewer.py" --runs "$runs" --output "$runs/session-viewer/index.html"
echo "Verification: $runs/$sid/verification.json"
if [[ -n "${SCREENSHOTS_DIR:-}" ]]; then
    node scripts/screenshot_resume.cjs "$runs" "$sid" "$SCREENSHOTS_DIR"
fi
