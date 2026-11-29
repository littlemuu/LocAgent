"""Offline replay on the five audited, hash-pinned local repair journals."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from repair_guidance import RepairGuidance, probe_key


def replay(path, expected_hash):
    rounds = defaultdict(set)
    changed = set()
    has_final_patch = None
    digest = sha256()
    with path.open("rb") as journal:
        for line in journal:
            digest.update(line)
            row = json.loads(line)
            kind, step = row["event"], row.get("step")
            if kind == "session":
                budget = row["steps"]
            elif kind == "request":
                rounds[step]  # Read-only and rejected rounds still advance the window.
            elif kind == "decision" and row["name"] == "bash diff" and row["decision"] in ("批准", "自动批准"):
                changed.add(step)
            elif kind == "tool" and isinstance(row["result"], dict):
                result = row["result"]
                if row["name"] == "edit" and result.get("exit_code") == 0:
                    changed.add(step)
                if row["name"] == "bash" and "exit_code" in result:
                    key = probe_key(json.loads(row["arguments"])["command"])
                    if key:
                        rounds[step].add(key)
            elif kind == "result":
                has_final_patch = bool(row["patch"])
    if digest.hexdigest() != expected_hash:
        raise ValueError(f"Journal differs from the audited trajectory: {path.name}")
    # For these five trajectories, reviewed writes only accumulate. No reversion or
    # unreviewed source mutation occurred. These old logs lack per-round diff hashes.
    if bool(changed) != has_final_patch or set(rounds) != set(range(1, budget + 1)):
        raise ValueError(f"Incomplete historical evidence: {path.name}")
    guard = RepairGuidance()
    guard.digest = "base"
    state = guard.digest
    stalls, countdowns = [], []
    for step, keys in sorted(rounds.items()):
        if budget - step + 1 == 5:
            countdowns.append(dict(step=step, diff_empty=state == "base"))
        if step in changed:
            state = f"after-{step}"
        if step < budget and guard.observe(keys, state):
            matching = [s for s in range(max(1, step-guard.window+1), step+1)
                        if rounds[s] & keys and s > max((n for n in changed if n <= step), default=0)]
            stalls.append(dict(after=step, target_step=step+1, matching_rounds=matching))
    return dict(session=path.stem, stalls=stalls, countdowns=countdowns, changed_rounds=sorted(changed))


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    audit = json.loads((directory.parent / "docs/interactive-diagnosis-rounds.json").read_text())
    for item in audit["sessions"]:
        print(json.dumps(replay(directory / "runs" / (item["session"] + ".jsonl"), item["journal_sha256"])))
