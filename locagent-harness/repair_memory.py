"""Dev24-only per-session notes and exact command repetition observations."""

import json
import re
from collections import deque

from progress import normalized_result


INSTRUCTION = (
    "\nMaintain short repair notes with update_repair_notes. Record confirmed facts, tried approaches "
    "and observable results, your current hypothesis, and the next discriminating action. Replace stale "
    "notes after edits or checks, and distinguish guesses from confirmed facts. The controller refreshes "
    "the current notes periodically and after edits or tests. If it reports repetition, review the notes "
    "and choose a different hypothesis or a check that distinguishes the remaining possibilities."
)
FIELDS = ("confirmed_facts", "attempts_and_results", "hypothesis", "next_step")
NOTE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "update_repair_notes",
        "description": "Replace the four repair-note fields with concise current evidence and a plan.",
        "parameters": {
            "type": "object",
            "properties": {field: {"type": "string", "maxLength": 320} for field in FIELDS},
            "required": list(FIELDS),
            "additionalProperties": False,
        },
    },
}

# This is a refresh trigger, not a claim that tests ran or passed.
TEST_START = re.compile(
    r"(?:^|[;&|\n])\s*(?:(?:[A-Za-z_]\w*=\S+|env|command)\s+)*"
    r"(?:[\w./-]*/)?(?:pytest|py\.test|tox|nosetests|runtests\.py)(?=\s|$)"
    r"|(?:^|[;&|\n])\s*(?:(?:[A-Za-z_]\w*=\S+|env|command)\s+)*"
    r"(?:[\w./-]*/)?python(?:[23](?:\.\d+)?)?\s+"
    r"(?:-m\s+(?:pytest|unittest|tox)\b|[\w./-]*(?:runtests|test[_\w-]*|repro[_\w-]*)\.py\b)"
    r"|(?:^|[;&|\n])\s*(?:make\s+(?:test|check)\b|(?:\./)?bin/test\b)"
)
TEST_RESULT = re.compile(r"\b[1-9]\d* (?:passed|failed|skipped)\b|\bRan [1-9]\d* tests?\b")

# Unlike the phase-six source-change observer, include docs, configuration, and other
# unignored paths that would appear in a proposed patch. This reads without indexing.
DIFF_FINGERPRINT = """import hashlib, os, stat, subprocess, sys
h = hashlib.sha256(subprocess.check_output(
    ['git', 'diff', '--binary', '--no-ext-diff', sys.argv[1], '--', '.']))
paths = subprocess.check_output(['git', 'ls-files', '--others', '--exclude-standard', '-z'])
for path in sorted(set(paths.split(b'\\0')) - {b''}):
    info = os.lstat(path)
    h.update(b'\\0' + path + b'\\0' + str(stat.S_IFMT(info.st_mode) | (info.st_mode & 0o111)).encode() + b'\\0')
    if stat.S_ISLNK(info.st_mode):
        h.update(hashlib.sha256(os.readlink(path)).digest())
    elif stat.S_ISREG(info.st_mode):
        with open(path, 'rb') as f:
            contents = hashlib.sha256()
            for block in iter(lambda: f.read(65536), b''):
                contents.update(block)
        h.update(contents.digest())
print(h.hexdigest())
"""


def diff_fingerprint(box):
    result = box.exec_raw(["/opt/miniconda3/bin/python", "-c", DIFF_FINGERPRINT, box.base])
    result.check_returncode()
    return result.stdout.decode("ascii").strip()


def test_attempt(command, result):
    if TEST_START.search(command):
        return True
    if isinstance(result, dict):
        text = result.get("stdout", "") + "\n" + result.get("stderr", "")
        return bool(TEST_RESULT.search(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)))
    return False


class CommandRepeats:
    def __init__(self, before):
        self.fingerprint = before
        self.commands = {}

    def after(self, name, args, result, after):
        observed = self.fingerprint is not None and after is not None
        changed = after != self.fingerprint
        self.fingerprint = after
        if changed or not observed:
            self.commands.clear()
            return changed and observed, None
        command = args.get("command") if name == "bash" else None
        if not isinstance(command, str):
            return False, None
        count, previous = self.commands.get(command, (0, None))
        _, sample = normalized_result(result)
        self.commands[command] = (count + 1, sample)
        return False, {"occurrence": count + 1, "repeat_number": count, "previous_result": previous} if count else None


class RepairMemory:
    def __init__(self, interval, stall_threshold):
        self.interval = interval
        self.stall_threshold = stall_threshold
        self.notes = dict.fromkeys(FIELDS, "")
        self.evidence = deque(maxlen=4)
        self.consecutive = 0

    def update(self, **notes):
        if notes.keys() != self.notes.keys() or any(type(text) is not str or len(text) > 320 for text in notes.values()):
            raise ValueError("Provide all four note fields as strings of at most 320 characters")
        self.notes = {field: note.strip() for field, note in notes.items()}
        return {"notes_updated": True}

    def after(self, step, *, progress, edited, changes, tests, notes_updated):
        self.consecutive = 0 if progress else self.consecutive + 1
        stalled = self.consecutive > 0 and self.consecutive % self.stall_threshold == 0
        reasons = [
            reason for reason, enabled in (
                ("periodic", step % self.interval == 0),
                ("edit", edited),
                ("test", bool(tests)),
                ("notes_updated", notes_updated),
                ("no_progress", stalled),
            ) if enabled
        ]
        if edited:
            self.evidence.append({"step": step, "changed_paths": sorted(changes)[:10]})
        for result in tests[-2:]:
            self.evidence.append({"step": step, "observed_check": result})
        if not reasons:
            return None
        note = {"step": step, **self.notes, "recent_observations": list(self.evidence)}
        if stalled:
            note["reminder"] = (
                f"No new location, result, or product change for {self.consecutive} steps. "
                "Review the notes and try a different hypothesis or a discriminating check."
            )
        return reasons, "Current repair notes: " + json.dumps(note, ensure_ascii=False)
