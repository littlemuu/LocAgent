"""Quantify four failure patterns in the five audited Dask repair sessions."""
from hashlib import sha256
import json
from pathlib import Path
import re

from repair_guidance import probe_key


# The checked-in diagnosis pins the original journals and the human-coded tool
# categories and journal line numbers used here. Only these five cases are supported.
DIAGNOSIS_SHA256 = "2a8f2d313820a7bb7196ca3390cbaf1ed7609b8b6a9ad57b7b46adc6a566d76b"
METRICS = ("repeat_probe", "delayed_edit_test", "over_retrieval", "cwd_scratch")
RECHUNK_LAYOUT = "((5000,), (54, 54, 54, 54, 54, 30), (62, 62, 62, 62, 62, 62))"
RESHAPE_ERROR = "ValueError: Setting chunks is not allowed when reducing the number of dimensions."


def verified_bytes(path, expected_hash):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected_hash:
        raise ValueError(f"Checksum differs from the audited evidence: {path.name}")
    return raw


def reproduction(session, command, result):
    """Two public, input-specific oracles. A passing test alone satisfies neither."""
    # The recorded 54 and 62 output chunks straddle the original 150 and 172
    # boundaries, respectively. This is the public performance symptom of 11354.
    compact = re.sub(r"\s+", "", command)
    if ("11354" in session and "5000,300,372" in compact and "600,150,172" in compact
            and ".rechunk(" in command and result.get("exit_code") == 0
            and RECHUNK_LAYOUT in result.get("stdout", "").splitlines()):
        return "crossed_input_chunk_boundaries"
    # The same ValueError on legitimate reductions is expected and cannot
    # establish the public bug. Require the reported equal-dimensional input.
    if ("11541" in session and "reshape_blockwise(" in compact and ".ones((3,)" in compact
            and "shape=(3,)" in compact and "chunks=((3,),)" in compact
            and result.get("exit_code") == 1 and RESHAPE_ERROR in result.get("stderr", "").splitlines()):
        return "reported_equal_dimension_exception"
    return None


def sandbox_failure(command, result, prior_cwds):
    if result.get("exit_code") in (None, 0):
        return None
    stderr = result.get("stderr", "")
    stale = re.search(r"\bcd: (/[^:\n]+): No such file or directory", stderr)
    if stale and stale[1] in prior_cwds:
        return "previous_cwd_missing"
    if (re.match(r"\s*cd\s+/tmp(?:\s*;|\s*&&)", command)
            and re.search(r"Operation not permitted|Permission denied", stderr)):
        return "temporary_directory_denied"
    return None


def repeated_rounds(keys_by_step, changes, window=6):
    """A repeat requires a match in a previous round within the inclusive window."""
    last_seen = {}
    repeats = []
    for step, keys in sorted(keys_by_step.items()):
        if step in changes:
            last_seen.clear()
            continue
        if any(key in last_seen and step - last_seen[key] < window for key in keys):
            repeats.append(step)
        for key in keys:
            last_seen[key] = step
    return repeats


def before_transition(steps, anchor, transitions):
    if anchor is None:
        return []
    end = min((s for s in transitions if s >= anchor), default=steps[-1] + 1)
    return [s for s in steps if anchor < s < end]


def audit_session(path, audit):
    session = audit["session"]
    rows = [json.loads(line) for line in verified_bytes(path, audit["journal_sha256"]).splitlines()]
    steps = [r["step"] for r in rows if r["event"] == "request"]
    annotated = audit["rounds"]
    if steps != list(range(1, audit["rounds_count"] + 1)) or steps != [r["step"] for r in annotated]:
        raise ValueError(f"Incomplete journal or annotations: {session}")
    keys_by_step = {step: set() for step in steps}
    changes = set()
    retrieval = set()
    prior_cwds = set()
    sandbox = {"previous_cwd_missing": [], "temporary_directory_denied": []}
    reproduced_at = reproduction_kind = None

    # In the five pinned journals, the only non-edit tool that can produce a
    # reviewed content change is bash. Rejected writes never open a new epoch.
    for row in rows:
        if (row["event"] == "decision" and row["name"] == "bash diff"
                and row["decision"] in ("批准", "自动批准")):
            changes.add(row["step"])

    for turn in annotated:
        step = turn["step"]
        for action in turn["actions"]:
            row = rows[action["journal_line"] - 1]
            if (row["event"], row["step"], row["name"]) != ("tool", step, action["tool"]):
                raise ValueError(f"Tool evidence line mismatch: {session}, round {step}")
            result = row["result"]
            if row["name"] == "edit" and result.get("exit_code") == 0:
                changes.add(step)
            args = json.loads(row["arguments"])
            if ({"read", "search"}.intersection(action["categories"])
                    and action["outcome"] == "returned" and result.get("stdout", "").strip()
                    and (audit["target"] == args.get("path")
                         or audit["target"] in args.get("command", ""))):
                retrieval.add(step)
            if row["name"] != "bash" or "exit_code" not in result:
                continue
            command = args["command"]
            key = probe_key(command)
            if key:
                keys_by_step[step].add(key)
            if reproduced_at is None:
                reproduction_kind = reproduction(session, command, result)
                if reproduction_kind:
                    reproduced_at = step
            failure = sandbox_failure(command, result, prior_cwds)
            if failure and step not in sandbox[failure]:
                sandbox[failure].append(step)
            if result["exit_code"] == 0 and re.search(r"\bpwd\b", command):
                prior_cwds.update(line for line in result["stdout"].splitlines()
                                  if line.startswith("/") and line.endswith("/candidate/tree"))

    transitions = changes | ({audit["first_pytest"]} if audit["first_pytest"] else set())
    interval = before_transition(steps, reproduced_at, transitions)
    read_at = audit["first_target_read"]
    evidence_at = max(read_at, reproduced_at) if read_at and reproduced_at else None
    evidence_interval = before_transition(steps, evidence_at, transitions)
    eligible = dict(repeat_probe=steps, delayed_edit_test=interval,
                    over_retrieval=evidence_interval, cwd_scratch=steps)
    hits = dict(repeat_probe=repeated_rounds(keys_by_step, changes),
                delayed_edit_test=interval[2:],  # Allow two rounds of follow-up diagnosis.
                over_retrieval=sorted(retrieval.intersection(evidence_interval)),
                cwd_scratch=sorted({step for rounds in sandbox.values() for step in rounds}))
    return dict(rounds=len(steps), reproduction_step=reproduced_at, reproduction_kind=reproduction_kind,
                evidence_read_step=read_at, first_target_pytest=audit["first_pytest"],
                changed_rounds=sorted(changes), hits=hits, eligible=eligible, sandbox_evidence=sandbox)


def summarize(sessions, metric, strict_exception=False):
    eligible = [s for s in sessions if s["eligible"][metric]
                and (not strict_exception or s["reproduction_kind"] == "reported_equal_dimension_exception")]
    return dict(sessions_hit=sum(bool(s["hits"][metric]) for s in eligible),
                sessions_eligible=len(eligible),
                rounds_hit=sum(len(s["hits"][metric]) for s in eligible),
                rounds_eligible=sum(len(s["eligible"][metric]) for s in eligible),
                cohort_sessions=len(sessions), cohort_rounds=sum(s["rounds"] for s in sessions))


def analyze_dask(runs: Path, diagnosis: Path) -> dict:
    audit = json.loads(verified_bytes(diagnosis, DIAGNOSIS_SHA256))
    sessions = {a["session"]: audit_session(runs / (a["session"] + ".jsonl"), a)
                for a in audit["sessions"]}
    values = list(sessions.values())
    return dict(sessions=sessions, metrics={k: summarize(values, k) for k in METRICS},
                strict_exception_delay=summarize(values, "delayed_edit_test", strict_exception=True))
