"""Rule-based evidence from the visible, outgoing conversation only."""
import ast
import json
import re

from diagnostics import DIAGNOSTIC, strings
from progress import locations, repo_path
from repair_memory import TEST_START, TEST_RESULT
from session_store import safe


NAME = "working_memory"
PREFIX = "Base revision locations: "
SEARCH = {"localize", "search_code", "get_symbol", "search_text", "search_symbols", "locagent_retrieve"}
KINDS = {"diagnostic", "traceback", "candidate_file", "edited_file", "test", "failed_attempt"}
FAILURE = re.compile(r"\b(?:failed|did(?:n't| not) (?:work|fix|help|resolve)|"
                     r"does(?:n't| not) work|could(?:n't| not)|unsuccessful|no (?:effect|luck))\b", re.I)
HEREDOC = re.compile(r"""(?:^|&&|;|\n)\s*(?:[\w./-]*/)?python[\d.]*\s+(?:-\s+)?<<\s*['"]?(\w+)['"]?[^\n]*\n(.*?)^\1\s*$""",
                     re.M | re.S)
PATH = re.compile(r"(?:/testbed/|\./)?[\w.-]+(?:/[\w.-]+)*\.[\w-]+")
FRAME = re.compile(r'^File ".+", line \d+')
TERMINAL = re.compile(r"[\w.]+(?::.*)?$")


def decoded(value):
    if isinstance(value, str):
        try:
            return json.JSONDecoder().raw_decode(value.lstrip())[0]
        except ValueError:
            return None
    return value


def candidates(value):
    if isinstance(value, list):
        for item in value:
            yield from candidates(item)
    elif isinstance(value, dict):
        for field in ("path", "id", "files", "entities", "functions", "matches", "hits", "results"):
            if field in value:
                yield from candidates(value[field])
    elif isinstance(value, str):
        path = value.partition(":")[0]
        if re.fullmatch(r"[\w./-]+", path):
            yield path


def diagnostic_items(content):
    for part in strings(content, scalars=True):
        stack = None
        for line in part.splitlines():
            stripped = line.strip()
            match = DIAGNOSTIC.search(stripped)
            if match and match.lastgroup == "trace":
                stack = [line]
            elif stack is not None:
                if not stripped or line[:1].isspace() or FRAME.match(stripped) or line.startswith("[Previous line repeated"):
                    stack.append(line)
                elif TERMINAL.fullmatch(line):
                    yield "traceback", "\n".join([*stack, line])
                    stack = None
                else:
                    stack = None
            if match and match.lastgroup != "trace" and not FRAME.match(stripped):
                yield "diagnostic", line


def python_edits(command):
    """Recognize direct, unconditional writes in Python shell heredocs without executing them."""
    for match in HEREDOC.finditer(command):
        try:
            tree = ast.parse(match[2])
        except (SyntaxError, ValueError, RecursionError):
            continue
        paths = {}
        def literal(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return paths.get(node.id)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Path" and node.args:
                return literal(node.args[0])
            return None
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        paths[target.id] = literal(stmt.value)
            if isinstance(stmt, ast.With):
                expressions = [item.context_expr for item in stmt.items]
            elif isinstance(stmt, (ast.Assign, ast.Expr)):
                expressions = [stmt.value]
            else:
                continue
            for expr in expressions:
                if not isinstance(expr, ast.Call):
                    continue
                fn = expr.func
                if isinstance(fn, ast.Attribute) and fn.attr == "write":
                    inner = fn.value
                    if not isinstance(inner, ast.Call):
                        continue
                    expr, fn = inner, inner.func
                path = None
                if isinstance(fn, ast.Name) and fn.id == "open" and expr.args:
                    mode = next((v.value for v in expr.keywords if v.arg == "mode"), None)
                    if len(expr.args) > 1:
                        mode = expr.args[1]
                    if (literal(mode) or "")[:1] in ("w", "a", "x"):
                        path = literal(expr.args[0])
                elif isinstance(fn, ast.Attribute) and fn.attr in {"write_text", "write_bytes"}:
                    path = literal(fn.value)
                if path and PATH.fullmatch(path):
                    yield path


def tool_items(fn, content):
    name, args = fn.get("name"), decoded(fn.get("arguments"))
    result = decoded(content)
    if not isinstance(args, dict) or result is None:
        return
    obj = result if isinstance(result, dict) else {}
    success = not obj.get("error") and obj.get("exit_code", 0) == 0
    if success and name in SEARCH:
        for path in candidates(result):
            yield "candidate_file", path
    if success and name in {"search_text", "locagent_retrieve"} and isinstance(obj.get("text"), str):
        pattern = r"^([^:\n]+):\d+: " if name == "search_text" else r"^path=([^;\n]+); lines=\d+-\d+;"
        for path in re.findall(pattern, obj["text"], re.M):
            yield "candidate_file", path
    if success and name in {"read", "read_file", "edit"} and isinstance(args.get("path"), str):
        yield ("edited_file" if name == "edit" else "candidate_file"), args["path"]
    if name != "bash" or not isinstance(args.get("command"), str):
        return
    command = args["command"]
    output = str(obj.get("stdout", "")) + "\n" + str(obj.get("stderr", ""))
    if obj.get("exit_code") is not None:
        for path, _, _ in locations(name, args, obj):
            yield "candidate_file", path
    if success and obj.get("exit_code") == 0:
        for path in python_edits(command):
            yield "edited_file", path
        for segment in re.split(r'[;&|\n]', command.split("<<", 1)[0]):
            sed = re.fullmatch(r"""\s*sed\s+-i\S*\s+['"].*?['"]\s+(['"]?)([\w./-]+)\1\s*""", segment)
            if sed:
                yield "edited_file", sed[2]
        if re.search(r"(?:^|&&|;)\s*git diff\b", command):
            for line in output.splitlines():
                if line.startswith("+++ b/"):
                    yield "edited_file", line[6:]
    test = TEST_START.search(command)
    if test and "exit_code" in obj:
        # Preserve redirections/pipelines, whose exit code belongs to the entire shell command.
        invocation = command[test.start():].lstrip(";&|\n ").splitlines()[0].strip()
        lines = [line.strip() for line in output.splitlines()]
        summary = next((line for line in reversed(lines) if TEST_RESULT.search(line)), "")
        if not summary:
            summary = next((line for line in reversed(lines) if DIAGNOSTIC.search(line)), "")
        yield "test", f"{invocation} → shell exit {obj['exit_code']}" + (" · " + summary if summary else "")


def extract(messages):
    """Yield (source message index, kind, value) in observation order."""
    calls = {}
    for index, message in enumerate(messages):
        role, content = message["role"], message.get("content") or ""
        items = []
        if message.get("name") == NAME and role == "user":
            note = decoded(content)
            if isinstance(note, dict):
                items.extend((item["kind"], item["value"]) for item in note.get(NAME, [])
                             if isinstance(item, dict) and item.get("kind") in KINDS
                             and isinstance(item.get("value"), str))
        elif role == "tool":
            items.extend(tool_items(calls.get(message.get("tool_call_id"), {}), content))
            items.extend(diagnostic_items(content))
        elif role == "assistant":
            for call in message.get("tool_calls", []):
                calls[call.get("id")] = call.get("function", {})
            for line in content.splitlines():
                if FAILURE.search(line):
                    items.append(("failed_attempt", line.strip()))
        elif role == "user" and content.startswith(PREFIX):
            items.extend(("candidate_file", path) for path in candidates(decoded(content[len(PREFIX):])))
        for kind, value in items:
            if kind in {"candidate_file", "edited_file"}:
                value = repo_path(value)
            if value:
                yield index, kind, safe(value)


def memory_message(items):
    return {"role": "user", "name": NAME, "content": json.dumps(
        {NAME: [dict(kind=k, value=v) for k, v in items]}, ensure_ascii=False, separators=(",", ":"))}


def compact_history(original, count, budget, fit):
    """Deduplicate by latest observation. Tracebacks are indivisible evidence."""
    recent = {}
    last_stack = None
    for _, kind, value in extract(original):
        key = kind, value
        recent.pop(key, None)
        if kind == "traceback":
            recent.pop(last_stack, None)
            last_stack = key
        recent[key] = None
    cap = min(1024, budget * 15 // 100)
    def size(note):
        return count({"messages": [note], "tools": []})
    selected = []
    for item in reversed(recent):
        candidate = memory_message([item, *reversed(selected)])
        if size(candidate) > cap:
            if size(memory_message([item])) > cap:
                continue
            break
        selected.append(item)
    # Shrink further if the protected prompt and recent turns leave less room.
    if selected and not fit(None):
        return [memory_message(reversed(selected))]
    while len(selected) > 1:
        note = memory_message(reversed(selected))
        if fit(note):
            return [note]
        selected.pop()
    return [memory_message(reversed(selected))] if selected else []
