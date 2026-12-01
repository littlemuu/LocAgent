"""Replay the production guard on the five audited, hash-pinned local repair journals."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from repair_guidance import RepairGuidance, probe_key


def alternating_runs(rounds, changed):
    """Return maximal, contiguous, single-probe A/B/A/B/A runs on an unchanged diff."""
    runs = []
    recent = []
    for step, probes in rounds.items():
        if step in changed or len(probes) != 1:
            recent.clear()
            continue
        recent.append(next(iter(probes)))
        recent = recent[-5:]
        if len(recent) == 5:
            a, b, c, d, e = recent
            if a == c == e and b == d and a != b:
                if runs and runs[-1][1] == step - 1:
                    runs[-1][1] = step
                else:
                    runs.append([step - 4, step])
    return runs


def replay(path, expected_hash):
    """Keep raw command identities in memory only. Return round positions, never journal content."""
    rounds = {}
    changed, other_actions = set(), set()
    budget = has_final_patch = None
    digest = sha256()
    with path.open("rb") as journal:
        for line in journal:
            digest.update(line)
            row = json.loads(line)
            kind, step = row["event"], row.get("step")
            if kind == "session":
                budget = row["steps"]
            elif kind == "request":
                if step in rounds:
                    raise ValueError(f"Duplicate historical request in {path.name}")
                rounds[step] = defaultdict(set)
            elif kind == "decision" and row["name"] == "bash diff" and row["decision"] in ("批准", "自动批准"):
                changed.add(step)
            elif kind == "tool":
                result = row["result"]
                if isinstance(result, dict) and row["name"] == "edit" and result.get("exit_code") == 0:
                    changed.add(step)
                if isinstance(result, dict) and row["name"] == "bash" and "exit_code" in result:
                    command = json.loads(row["arguments"])["command"]
                    key = probe_key(command, result.get("shell_cwd"))
                    if key is not None:
                        rounds[step][key].add(sha256(command.encode()).digest())
                        continue
                other_actions.add(step)
            elif kind == "result":
                has_final_patch = bool(row["patch"])
    if digest.hexdigest() != expected_hash:
        raise ValueError(f"Journal differs from the audited trajectory: {path.name}")
    # These five exhausted their budgets. The audit found only cumulative edits and no reversions.
    if (not isinstance(budget, int) or bool(changed) != has_final_patch
            or list(rounds) != list(range(1, budget + 1))):
        raise ValueError(f"Incomplete historical evidence: {path.name}")

    guard = RepairGuidance()
    state = guard.digest = "base"
    stalls, countdowns, repeats, candidates = [], [], [], []
    last_change = 0
    for step, probes in rounds.items():
        if budget - step + 1 == 5:
            countdowns.append(dict(step=step, diff_empty=state == "base"))
        if step in changed:
            state = f"after-{step}"
            last_change = step
        keys = set(probes)
        start = max(1, step - guard.window + 1, last_change + 1)
        previous = {key for i in range(start, step) for key in rounds[i]}
        if step > last_change and keys & previous:
            repeats.append(step)
            # The model could act only upon delivery. Count only whole, pure repeat rounds
            # in the alerted diff segment, including a repeated probe on the final request.
            if stalls and stalls[-1]["after"] > last_change and keys <= previous and step not in other_actions:
                candidates.append(step)
        match = guard.observe_match(keys, state)
        if match and step < budget:
            matching = [step + offset for offset in match["offsets"]]
            originals = set.union(*(rounds[i][match["key"]] for i in matching))
            reason = match["pattern"]
            if reason == "repeated_probe":
                reason = "identical_command" if len(originals) == 1 else "equivalent_command"
            stalls.append(dict(after=step, target_step=step+1, matching_rounds=matching, reason=reason))
    return dict(session=path.stem, journal_sha256=expected_hash, total_rounds=len(rounds),
                first_repeated_round=next(iter(repeats), None), repeated_rounds=repeats,
                stalls=stalls, countdowns=countdowns, changed_rounds=sorted(changed),
                alternating_runs=alternating_runs(rounds, changed),
                potential_saved_rounds=len(candidates), candidate_rounds=candidates)


def main():
    directory = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=directory / "runs",
                        help="directory containing the original five JSONL journals")
    args = parser.parse_args()
    audit = json.loads((directory.parent / "docs/interactive-diagnosis-rounds.json").read_text())
    for item in audit["sessions"]:
        print(json.dumps(replay(args.runs / (item["session"] + ".jsonl"), item["journal_sha256"])))


if __name__ == "__main__":
    main()
