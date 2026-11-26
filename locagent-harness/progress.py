"""Observable workspace, location and result signals. No model calls."""
import hashlib
import json
import re
from pathlib import PurePosixPath


FILE = r"[\w./-]+\.(?:pyx?|pxd|c|h|cpp|js|ts|rs|sh)"
FILES = re.compile(r"(?<![\w/.-])(" + FILE + r")(?![\w.-])")


def repo_path(path):
    path = str(PurePosixPath(path.removeprefix("/testbed/")))
    return path if not path.startswith(("/", "../")) else None


def locations(name, args, result):
    """Recover only recognizable source views. Opaque shell programs have unknown coverage."""
    if not isinstance(result, dict) or result.get("error") or not isinstance(args, dict):
        return []
    spans = []
    out = result.get("stdout", "")
    if name == "read" and result.get("exit_code") == 0:
        lines = [int(n) for n in re.findall(r"(?m)^(\d+): ", out)]
        if lines:
            spans.append((args["path"], min(lines), max(lines)))
    if name == "get_symbol" and "source" in result:
        spans.append((result["id"].partition(":")[0], result["start"], result["end"]))
    if name == "bash" and out:
        command = args.get("command", "")
        # Each observed, path-prefixed grep hit identifies one line even for recursive searches.
        for path, n in re.findall(r"(?m)^(" + FILE + r")[:-](\d+)[:-]", out):
            spans.append((path, int(n), int(n)))
        # Successful explicit views. Avoid parsing source embedded in Python/heredocs.
        if result.get("exit_code") == 0:
            for segment in re.split(r'&&|;|\n', command.split("<<", 1)[0]):
                head = segment.strip()
                sed = re.fullmatch(r"""sed\s+-n\s+['"]?(\d+)(?:,(\d+))?p['"]?\s+(""" + FILE + r")", head)
                if sed:
                    spans.append((sed[3], int(sed[1]), int(sed[2] or sed[1])))
                cat = re.fullmatch(r"cat\s+(" + FILE + r")", head)
                if cat:
                    # Separate sentinel for a full-file request (actual stdout may be clipped).
                    spans.append((cat[1], 1, None))
                if head.startswith(("grep ", "rg ")):
                    sources = FILES.findall(head.split("|")[0])
                    if len(sources) == 1 and "-n" in head:
                        for n in re.findall(r"(?m)^(\d+)[:-]", out):
                            spans.append((sources[0], int(n), int(n)))
    return [(p, a, b) for path, a, b in spans if (p := repo_path(path))]


def normalized_result(result):
    if isinstance(result, dict):
        text = result.get("error") or (result.get("stdout", "") + "\n" + result.get("stderr", ""))
        if not text.strip() and "exit_code" not in result:
            text = json.dumps(result, sort_keys=True, ensure_ascii=False)
        code = result.get("exit_code", "")
    else:
        text, code = str(result), ""
    exception = re.findall(r"(?m)^(?:[\w.]+\.)?\w*(?:Error|Exception|Warning):[^\n]*", text)
    if exception and (code or "Traceback (most recent call last)" in text):
        text = exception[-1]
    text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text)
    text = re.sub(r'/testbed/', '', text)
    text = re.sub(r'(?<!\w)/(?:[\w.-]+/)+([\w.-]+)', r'<abs>/\1', text)
    text = re.sub(r'\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?\b|\b\d+(?:\.\d+)?\s*(?:seconds?|ms|s)\b', '<time>', text)
    sample = " ".join(text.split())
    key = hashlib.sha256(f"{code}:{sample}".encode()).hexdigest()
    return key, sample[-160:] or f"exit {code}"


class Signals:
    def __init__(self):
        self.ranges = {}
        self.results = set()

    def observe(self, tools, product_changes):
        opened, repeats = set(), []
        new_location = new_result = False
        for tool in tools:
            name, args, result = tool
            for path, start, end in locations(name, args, result):
                opened.add(path)
                hi = float("inf") if end is None else end
                previous = self.ranges.get(path, [])
                if not any(a <= start and b >= hi for a, b in previous):
                    new_location = True
                    merged = []
                    for a, b in sorted([*previous, [start, hi]]):
                        if merged and a <= merged[-1][1] + 1:
                            merged[-1][1] = max(b, merged[-1][1])
                        else:
                            merged.append([a, b])
                    self.ranges[path] = merged
                else:
                    repeats.append(f"{path} lines {start}-{end or 'end'}")
            key, sample = normalized_result(result)
            if key not in self.results:
                new_result = True
                self.results.add(key)
            else:
                repeats.append(sample)
        return dict(progress=bool(product_changes) or new_location or new_result, opened=sorted(opened),
                    new_location=new_location, new_result=new_result,
                    repeat=repeats[-1] if repeats else None)


class Guard:
    def __init__(self, n):
        self.n = n
        self.streak = 0

    def after(self, signal):
        self.streak = 0 if signal["progress"] else self.streak + 1
        if self.streak < self.n:
            return None
        self.streak = 0
        detail = signal["repeat"] or "unchanged command result"
        return (f"No observed product edit, new location or new result for {self.n} turns. "
                f"Repeated observation: {detail}. Try a small check that distinguishes your hypotheses.")


class OpenObserver:
    """Wrap only the model's bash/read invocation. Audit stays out of the wire messages."""
    def __init__(self, box):
        from pathlib import Path
        from uuid import uuid4
        self.box = box
        self.script = Path(__file__).with_name("observe_opens.py").read_text()
        self.output = "/tmp/phase3-observer-" + uuid4().hex + ".json"

    def call(self, function, args):
        original = self.box.exec_raw
        def measured(command, **kwargs):
            return original(["/opt/miniconda3/bin/python", "-c", self.script, self.output, *command], **kwargs)
        self.box.exec_raw = measured
        try:
            result = function(**args)
        finally:
            self.box.exec_raw = original
        audit = original(["cat", self.output])
        if audit.returncode:
            return result, {"files": [], "complete": False}
        data = json.loads(audit.stdout)
        # Don't reuse a stale receipt if a future command fails before starting.
        original(["unlink", self.output]).check_returncode()
        return result, data
