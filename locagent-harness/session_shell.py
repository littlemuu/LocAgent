"""Restore a reviewed shell's cwd in the current workspace/scratch copy."""
import shlex
from uuid import uuid4

from repair_guidance import cwd_hint


# Store paths relative to a logical root. Review forks and resumed sessions have
# different host paths on macOS. The metadata belongs to the fork/checkpoint and
# lives outside the source patch. Only the confined shell accesses the state.
PRELUDE = r'''
[[ ! -L "$SCRATCH" ]] && mkdir -p "$SCRATCH" || exit 1
_locagent_cwd_id() {
    builtin cd -P -- . 2>/dev/null || return 1
    case "$PWD" in
        "$WORKSPACE") _locagent_cwd=workspace/ ;;
        "$WORKSPACE"/*) _locagent_cwd="workspace/${PWD#"$WORKSPACE"/}" ;;
        "$SCRATCH") _locagent_cwd=scratch/ ;;
        "$SCRATCH"/*) _locagent_cwd="scratch/${PWD#"$SCRATCH"/}" ;;
        *) return 1 ;;
    esac
}
_locagent_restore() {
    local saved root rel
    [[ -f "$_locagent_state" && ! -L "$_locagent_state" ]] || return 0
    IFS= read -r -d '' saved < "$_locagent_state" || return 1
    case "$saved" in
        workspace/*) root=$WORKSPACE ;;
        scratch/*) root=$SCRATCH ;;
        *) return 1 ;;
    esac
    rel=${saved#*/}
    [[ "$rel" != /* && "/$rel/" != */../* ]] &&
        builtin cd -P -- "$root/$rel" 2>/dev/null &&
        _locagent_cwd_id && [[ "$saved" == "$_locagent_cwd" ]]
}
_locagent_save() {
    local tmp
    _locagent_cwd_id || _locagent_cwd=workspace/
    [[ ! -d "$_locagent_state" ]] || return
    tmp=$(command mktemp "$_locagent_state.XXXXXX") || return
    builtin printf '%s\0' "$_locagent_cwd" > "$tmp" && command mv -f -- "$tmp" "$_locagent_state"
}
builtin cd -P -- "$WORKSPACE" || exit 1
if ! _locagent_restore; then
    builtin cd -P -- "$WORKSPACE" || exit 1
    builtin printf '%s\n' 'Saved shell directory is unavailable; starting in "$WORKSPACE".' >&2
fi
_locagent_cwd_id || exit 1
builtin printf '%s%s\0' "$_locagent_marker" "$_locagent_cwd" >&2
trap '_locagent_save' EXIT
'''


def prepare_command(command, workspace, scratch, state_path):
    marker = "locagent-cwd-" + uuid4().hex + "="
    prefix = (f"export WORKSPACE={shlex.quote(str(workspace))} SCRATCH={shlex.quote(str(scratch))}\n"
              f"_locagent_state={shlex.quote(str(state_path))}\n_locagent_marker={marker}\n")
    return prefix + PRELUDE + command, marker


def shell_result(result, marker):
    # Strip the single private header before the model, journal and terminal see stderr.
    before, found, after = result.get("stderr", "").partition(marker)
    if found:
        cwd, end, stderr = after.partition("\0")
        if end:
            result = dict(result, shell_cwd=cwd, stderr=before + stderr)
    return cwd_hint(result)
