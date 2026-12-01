"""Local repair reminders. Only bounded, hashed probe identities enter checkpoints."""
import ast
from collections import Counter
from hashlib import sha256
import json
import re
import shlex

STALL = "你已多次得到相同的复现结果。请说明新发现的证据，或提出一个最小修改并运行目标测试验证。"
SCRATCH_NOTE = ('Shell commands start in the last accepted directory under "$WORKSPACE" or "$SCRATCH". '
                'Use "$WORKSPACE" for the workspace root and "$SCRATCH" for persistent drafts outside '
                'the final patch. Use these variables across commands, as review copies may move.')
LEGACY_SCRATCH_NOTE = ("Each shell command starts in the workspace root. Use workspace-relative paths and "
                       'keep drafts in "$SCRATCH", a writable session directory outside the final patch.')


def observation_value(node):
    if isinstance(node, (ast.Name, ast.Constant)):
        return True
    if isinstance(node, ast.Attribute):
        return observation_value(node.value)
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "len" and len(node.args) == 1 and not node.keywords
            and observation_value(node.args[0]))


def normalized_python(source):
    try:
        tree = ast.parse(source.strip())
    except (ValueError, SyntaxError, RecursionError):
        return None
    # Ordinary file inspection is not a runtime reproduction.
    if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
           and node.func.attr in {"read", "read_text", "readlines", "read_bytes"}
           for node in ast.walk(tree)):
        return None
    # Only collapse repeated observations between state-changing statements.
    statements = []
    seen = set()
    for node in tree.body:
        expr = node.value if isinstance(node, ast.Expr) else None
        key = ast.dump(node)
        if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                and expr.func.id == "print" and not expr.keywords and expr.args
                and all(observation_value(arg) for arg in expr.args)):
            if key in seen:
                continue
            seen.add(key)
        else:
            seen.clear()
        statements.append(key)
    return json.dumps(statements)


# Only literal, short-circuiting directory changes can be discarded. Keep
# the original probe text (including heredoc delimiters and quoting) intact.
SAME_DIR_PREFIX = re.compile(r'^[ \t]*cd[ \t]+(?P<dir>\.|"\$WORKSPACE")[ \t]*&&\s*')


def probe_key(command, cwd=None):
    """Recognize test invocations and Python probes, never ordinary source reads."""
    if not isinstance(command, str):
        return None
    command = re.sub(r'^\s*cd\s+\$\(pwd\)\s*;\s*', '', command)
    while cwd and (prefix := SAME_DIR_PREFIX.match(command)):
        if prefix["dir"] != "." and cwd != "workspace/":
            break
        command = command[prefix.end():]
    # Keep shell interpolation distinct from a quoted (literal) here-document.
    heredoc = re.fullmatch(
        r"""\s*(\S*python(?:3(?:\.\d+)?)?)\s+(?:-\s+)?<<\s*(['"]?)(\w+)\2[ \t]*\n(.*?)\n\3[ \t]*\s*""",
        command, re.DOTALL)
    try:
        words = ([heredoc[1], "-c", heredoc[4], "heredoc-literal" if heredoc[2] else "heredoc-expanded"]
                 if heredoc else shlex.split(command))
    except ValueError:
        return None
    if not words:
        return None
    program = words[0].rsplit("/", 1)[-1]
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", program):
        if words[1:2] == ["-c"] and len(words) >= 3:
            body = normalized_python(words[2])
            if body is None:
                return None
            words[2] = body
        elif words[1:2] == ["-m"]:
            if words[2:3] not in (["pytest"], ["unittest"], ["tox"]):
                return None
        elif len(words) < 2 or not words[1].endswith(".py"):
            return None
    else:
        shell_script = program in {"sh", "bash"} and len(words) > 1 and words[1].endswith(".sh")
        test_runner = program in {"pytest", "py.test", "tox", "nosetests"}
        make_test = words[:2] in (["make", "test"], ["make", "check"])
        if not (shell_script or test_runner or make_test or program.endswith(".sh")):
            return None
    # Older journals and checkpoints predate cwd persistence and always start at the root.
    identity = words if cwd in (None, "workspace/") else [cwd, words]
    return sha256(json.dumps(identity).encode()).hexdigest()


class RepairGuidance:
    def __init__(self, window=6, threshold=3, state=None):
        if not 2 <= threshold <= window:
            raise ValueError("Require 2 <= probe threshold <= probe window")
        self.window, self.threshold = window, threshold
        self.history = list((state or {}).get("history", []))
        self.warned = (state or {}).get("warned", False)
        self.digest = (state or {}).get("digest")

    def snapshot(self):
        return dict(history=self.history.copy(), warned=self.warned, digest=self.digest)

    def observe(self, keys, digest):
        return self.observe_match(keys, digest) is not None

    def observe_match(self, keys, digest):
        """Advance one round. Offsets in the returned witness are relative to this round."""
        keys = set(keys)
        if digest != self.digest or digest is None:
            keys.clear()
            self.history.clear()
            self.warned = False
        self.digest = digest
        self.history.append(sorted(keys))
        self.history = self.history[-self.window:]
        counts = Counter(key for batch in self.history for key in batch)
        repeated = {key for key, count in counts.items() if count >= self.threshold}
        if not repeated:
            self.warned = False
        if self.warned or not repeated.intersection(keys):
            return None
        self.warned = True
        key = min(repeated.intersection(keys))
        positions = [i for i, batch in enumerate(self.history) if key in batch][-self.threshold:]
        # An A/X/A/Y/A trace reaches the same threshold, but is not an A/B alternation.
        pattern = "repeated_probe"
        if (all(b - a == 2 for a, b in zip(positions, positions[1:]))
                and all(self.history[i] == [key] for i in positions)):
            middle = self.history[positions[0] + 1]
            if len(middle) == 1 and all(self.history[i + 1] == middle for i in positions[:-1]):
                pattern = "alternating"
        offsets = [i - positions[-1] for i in positions]
        return dict(key=key, pattern=pattern, offsets=offsets)


def countdown(empty):
    status = "状态未知" if empty is None else ("为空" if empty else "非空")
    return f"剩余 5 轮，当前工作树 diff {status}。请尽快完成必要修改、运行目标测试验证并调用 finish。"


def cwd_hint(result):
    err = result.get("stderr", "")
    if re.search(r"\bcd: [^\n]+: No such file or directory", err):
        return dict(result, stderr=err.rstrip() + '\nUse cd "$WORKSPACE" for the workspace root '
                    'or cd "$SCRATCH" for persistent drafts.\n')
    return result


def configured_guidance(config, checkpoint):
    if config.get("repair_guidance"):
        return RepairGuidance(config.get("probe_window", 6), config.get("probe_threshold", 3),
                              (checkpoint or {}).get("guidance_state"))
    return None
