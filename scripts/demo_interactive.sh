#!/usr/bin/env bash
set -eu
umask 077
cd "$(dirname "$0")/.."
py=e2e-preparation-v1/.venv/bin/python
runs=${RUNS_DIR:-locagent-harness/runs}
sid=${SESSION_ID:-interactive-demo-$(date +%Y%m%d-%H%M%S)-$$}
cmd=("$py" -B locagent-harness/session.py --runs-dir "$runs" demo --session-id "$sid" --interactive)
echo "本地样例 · $sid · 费用 ¥0"
echo '建议在编辑提示输入 i，追加一句指令，再 y；在 rm 提示输入 n。'
if [[ ${1:-} == --guided ]]; then
    printf '%s\n' i '保留 target.py，并报告修改结果。' y n | "${cmd[@]}"
else
    "${cmd[@]}" "$@"
fi
