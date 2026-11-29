"""Project-memory proposals from completed tool calls and human review decisions."""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
import re
import shlex
from pathlib import Path
from statistics import median


@dataclass(frozen=True)
class Candidate:
    category: str
    text: str
    steps: tuple


# Only fixed vocabulary crosses from a journal into a candidate. In particular,
# source paths, test node IDs, -k expressions and review text stay in the journal.
NO_GIT = "The tempdir source copy has no .git directory."
RELATIVE = "Use workspace-relative paths with file tools."
REPEATED_SEARCH = "Run a focused test before repeating a search with the same hits."
WRITE_MODE = "Check source file write permissions if an edit is denied."
INTERPRETER = "The test interpreter is available at $VIRTUAL_ENV/bin/python."
PACKAGES = {name: name for name in
            ("numpy", "pandas", "scipy", "pytest", "distributed", "pyarrow",
             "partd", "fsspec", "xarray")}
PACKAGES["dask_expr"] = "dask-expr"
MISSING_IMPORT = re.compile(r"""(?m)^(?:E\s+)?ModuleNotFoundError: No module named ['"]([a-z_]+)['"]\s*$""")
IMPORT_PROBE = re.compile(
    r"""python3?\s+-c\s+(?P<quote>['"])import\s+(?P<module>[\w.]+)(?:\s+as\s+\w+)?"""
    r"""(?:;\s*print\(\w+\.\w+(?:\(\))?\))?(?P=quote)""", re.ASCII)
TAIL = re.compile(r"\s+(?:2>&1\s*)?\|\s*tail\s+-(?:n\s*)?\d+\s*$")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
PYTEST_SUMMARY = re.compile(
    r"(?m)^=*\s*(?P<counts>\d+ (?:passed|skipped|deselected|warnings?|xfailed|xpassed)"
    r"(?:, \d+ (?:passed|skipped|deselected|warnings?|xfailed|xpassed))*)"
    r" in (?P<seconds>\d{1,6}(?:\.\d+)?)s(?: \([\d:]+\))?\s*=*\s*$"
)


def _unwrap(command):
    command = re.sub(r'^\s*cd (?:\.|\$\(pwd\)|"\$\(pwd\)")\s*(?:;|&&)\s*', "", command)
    return re.sub(r"\s+2>&1\s*$", "", TAIL.sub("", command)).strip()


def _pytest_template(command):
    if any(c in command for c in "\n\r;&|`$<>"):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if args and args[0] == "pytest":
        prefix, flags = "pytest", args[1:]
    elif len(args) >= 3 and args[0] in ("python", "python3") and args[1:3] == ["-m", "pytest"]:
        prefix, flags = "python -m pytest", args[3:]
    else:
        return None
    has_selector = filtered = quiet = False
    it = iter(flags)
    for flag in it:
        if flag in {"-q", "--quiet"}:
            quiet = True
        elif flag == "-k" and next(it, ""):
            filtered = True
        elif re.fullmatch(r"[\w./][\w./:\[\]-]*", flag, flags=re.ASCII):
            has_selector = True
        else:
            return None
    template = "Use " + prefix
    if has_selector:
        template += " <test-selector>"
    if filtered:
        template += " -k <expression>"
    if quiet:
        template += " -q"
    return template


def _pytest_seconds(result):
    # tail's status can mask a failure. Require pytest's final success summary.
    if result.get("exit_code") != 0:
        return None
    output = str(result.get("stdout") or result.get("stderr", ""))
    lines = ANSI.sub("", output).strip().splitlines()
    summary = PYTEST_SUMMARY.fullmatch(lines[-1]) if lines else None
    if summary and re.search(r"\b[1-9]\d* passed\b", summary["counts"]):
        return float(summary["seconds"])
    return None


def _missing_modules(command, result, is_pytest, piped):
    if not result.get("exit_code") and not piped:
        return set()
    output = ANSI.sub("", str(result.get("stderr", "")) + "\n" + str(result.get("stdout", "")))
    missing = set(MISSING_IMPORT.findall(output)) & PACKAGES.keys()
    if not missing:
        return set()
    if is_pytest and re.search(r"(?m)^_+ ERROR collecting ", output):
        return missing
    # Historical probes can chain several real imports before the failing one.
    # Accept only a sequence of import/version probes. Echoes, source reads,
    # --version and arbitrary Python programs cannot establish a missing module.
    while match := IMPORT_PROBE.match(command):
        suffix = command[match.end():].lstrip()
        if not suffix:
            return missing & {match["module"]}
        if not suffix.startswith(";"):
            break
        command = suffix[1:].lstrip()
    return set()


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _outside(args):
    path = args.get("path")
    return isinstance(path, str) and (path.startswith("/") or ".." in path.split("/"))


def _layout(args):
    path = args.get("path")
    if not isinstance(path, str) or _outside(args):
        return None
    parts = path.removeprefix("./").split("/")
    if len(parts) < 2 or any(p in ("", ".", "..") for p in parts):
        return None
    if parts[0] == "docs" and parts[-1].endswith((".md", ".rst")):
        return "Documentation lives in docs/."
    if parts[-1].endswith(".py"):
        if parts[-1].startswith("test_") or parts[-1].endswith("_test.py"):
            if parts[0] == "tests":
                return "Tests live in tests/."
            if "tests" in parts[1:-1] and parts[0].isidentifier():
                return "Tests live alongside the package modules."
        if len(parts) > 2 and parts[0] == "src" and parts[1].isidentifier():
            return "Package sources live in src/."
    return None


def _read_calls(reply):
    # Noninteractive locator journals store the call in provider_reply and
    # the actual outcome separately in tool_result, joined by tool_call_id.
    calls = {}
    for choice in _object(reply.get("body")).get("choices") or []:
        message = _object(_object(choice).get("message"))
        for call in message.get("tool_calls") or []:
            fn = _object(_object(call).get("function"))
            call_id = _object(call).get("id")
            if fn.get("name") == "read_file" and isinstance(call_id, str) and call_id:
                args = _object(fn.get("arguments"))
                calls[call_id] = (_outside(args), _layout(args))
    return calls


def extract_candidates(events):
    """Inspect one journal in order. No file access, model calls or raw excerpts."""
    facts = defaultdict(set)
    runs = defaultdict(list)
    tempdir = False
    test_venv = None
    read_step, read_calls = None, {}
    for event in events:
        kind = event.get("event")
        if kind == "result":
            break
        if kind in ("isolation", "session"):
            tempdir = event.get("sandbox") == "tempdir"
        if kind == "session":
            test_venv = event.get("test_venv")
        if kind == "isolation" and isinstance(test_venv, str) and test_venv:
            if event.get("interpreter") == str(Path(test_venv) / "bin/python"):
                facts["env", INTERPRETER].add(0)
        step = event.get("step")
        if type(step) is not int or step < 1:
            continue
        if kind == "provider_reply":
            read_step, read_calls = step, _read_calls(event)
        if kind == "tool_result" and step == read_step:
            message = _object(event.get("message"))
            call_id = message.get("tool_call_id")
            if message.get("role") == "tool" and isinstance(call_id, str) and call_id in read_calls:
                outside, layout = read_calls.pop(call_id)
                payload = _object(message.get("content"))
                if outside and payload == {"error": "ValueError"}:
                    facts["tool", RELATIVE].add(step)
                if layout and "total_lines" in payload and isinstance(payload.get("text"), str):
                    facts["layout", layout].add(step)
        if kind == "decision" and event.get("decision") == "用户要求修改":
            feedback = event.get("feedback")
            if not isinstance(feedback, str):
                continue
            if tempdir and re.search(r"(?:没有|无)\s*\.git|(?:no|without) (?:a )?\.git\b", feedback, re.I):
                facts["env", NO_GIT].add(step)
            if re.search(r"(?:已列出这些命中|这些命中.{0,24}已经返回|repeat(?:ed|ing) (?:the )?same search)", feedback, re.I):
                facts["pitfall", REPEATED_SEARCH].add(step)
        if kind != "tool" or not isinstance(event.get("result"), dict):
            continue
        name, result = event.get("name"), event["result"]
        args = _object(event.get("arguments"))
        error = str(result.get("error", ""))
        if name == "read" and result.get("exit_code") == 0:
            layout = _layout(args)
            if layout:
                facts["layout", layout].add(step)
        if name in ("read", "edit") and _outside(args):
            docker_boundary = (result.get("exit_code") and str(result.get("stderr", "")).rstrip()
                               .endswith("ValueError: path_outside_repository"))
            if docker_boundary or error.removeprefix("ValueError: ") == "Path outside task tree":
                facts["tool", RELATIVE].add(step)
        if name == "edit" and ("Permission denied" in error or result.get("errno") == 13):
            facts["pitfall", WRITE_MODE].add(step)
        command = args.get("command")
        if name != "bash" or not isinstance(command, str) or "exit_code" not in result:
            continue
        stderr = str(result.get("stderr", ""))
        if tempdir and re.search(r"(?:^|[;&|]\s*)git\s", command) and "fatal: not a git repository" in stderr:
            facts["env", NO_GIT].add(step)
        source = _unwrap(command)
        template = _pytest_template(source)
        for module in _missing_modules(source, result, template, TAIL.search(command)):
            label = "optional dask-expr" if module == "dask_expr" else PACKAGES[module]
            text = f"The {label} package is unavailable in the test environment."
            facts["env", text].add(step)
        if template:
            seconds = _pytest_seconds(result)
            if seconds is not None:
                runs[template].append((step, seconds))
    for template, observations in runs.items():
        seconds = max(1, round(median(t for _, t in observations)))
        facts["test", f"{template} (about {seconds} s)."].update(s for s, _ in observations)
    return sorted(
        (Candidate(category, text, tuple(sorted(steps))) for (category, text), steps in facts.items()),
        key=lambda item: (item.steps[0], item.category, item.text),
    )


def main():
    from session_store import records

    parser = argparse.ArgumentParser(description="Preview project-memory candidates from completed journals")
    parser.add_argument("journals", type=Path, nargs="+")
    for index, path in enumerate(parser.parse_args().journals, 1):
        candidates = extract_candidates(records(path))
        print(f"Journal {index} ({len(candidates)} candidates)")
        for item in candidates:
            steps = ", ".join(map(str, item.steps))
            print(f"  [{item.category}] {item.text} (steps {steps})")


if __name__ == "__main__":
    main()
