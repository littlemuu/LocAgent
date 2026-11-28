#!/usr/bin/env bash
# The outer process records the same session through a possible Ctrl-C and resume.
set -eu
umask 077
cd "$(dirname "$0")/.."
if [[ ${1:-} != --limit-cny || ${2:-} != 0.5 ]]; then
    echo 'Usage after budget approval: scripts/demo_interactive_real.sh --limit-cny 0.5' >&2
    exit 2
fi
if [[ ${3:-} == --recorded && $# == 3 ]]; then
    : "${DEMO_SESSION_ID:?Missing recording session ID}"
    cli=(e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py)
    creds=${CREDENTIALS:-$HOME/.config/locagent/deepseek.env}
    rc=0
    "${cli[@]}" start --interactive --sandbox auto --session-id "$DEMO_SESSION_ID" \
        --id dask__dask-10796 --strategy memory --context-tokens 8192 --steps 12 \
        --limit-cny "$2" --credentials "$creds" \
        --instruction 'First localize the issue with the localize tool. Use edit to propose a source change for review. For this operator demo, separately propose a bash redirection to create a disposable .interactive-demo-note in the task directory; if declined, leave it absent. Continue the task after operator feedback and finish with the actual verification status.' || rc=$?
    if [[ $rc == 130 ]]; then
        exec "${cli[@]}" resume "$DEMO_SESSION_ID" --credentials "$creds"
    fi
    exit "$rc"
fi
[[ $# == 2 ]] || exit 2
recorder=${ASCIINEMA_BIN:-locagent-harness/runs/observability-tools/bin/asciinema}
if [[ ! -x "$recorder" ]]; then recorder=$(command -v asciinema); fi
export ASCIINEMA_CONFIG_HOME
ASCIINEMA_CONFIG_HOME=$(mktemp -d)
trap 'rm -rf -- "$ASCIINEMA_CONFIG_HOME"' EXIT
cast=locagent-harness/docs/interactive-real-demo.cast
if [[ -e $cast ]]; then echo 'Recording already exists.' >&2; exit 1; fi
export DEMO_SESSION_ID="interactive-real-$(date +%Y%m%d-%H%M%S)-$$"
# Output-only local recording. Only TERM enters the asciicast header.
echo '操作：输入 i 加入「先确认测试命令再改代码」。第一次 edit 选 e 给意见；临时标记的重定向命令选 n。'
echo "会话 $DEMO_SESSION_ID"
"$recorder" rec --env TERM --title 'LocAgent Dask · real interactive session' \
    -c 'exec scripts/demo_interactive_real.sh --limit-cny 0.5 --recorded' "$cast"
# asciinema v2 reports recording success even if the child command failed.
e2e-preparation-v1/.venv/bin/python -B - "$DEMO_SESSION_ID" <<'PY'
from pathlib import Path
import json
import sys
sys.path.insert(0, "locagent-harness")
from session_store import records
path = Path("locagent-harness/runs") / (sys.argv[1] + ".jsonl")
last = next((r for r in records(path) if r["event"] == "result"), None)
if last is None:
    sys.exit("会话未结束，请保留账本、日志和录制。")
calls = json.loads(path.with_suffix(".ledger.json").read_bytes())["calls"]
paid = [c for c in calls if c["status"] == "received"]
print(f"状态 {last['status']}，已结算 {len(paid)} 笔，待核对 {len(calls)-len(paid)} 笔，"
      f"合计 {sum(c['usage']['total_tokens'] for c in paid)} token，"
      f"¥{sum(c['settled_nanocny'] for c in paid)/1e9:.9f}")
PY
