"""Reconstruct the unsent v2 repair request from its durable round-4 checkpoint (offline)."""
import argparse
import json
import re
from pathlib import Path

from context_budget import Budget
from diagnostics import DIAGNOSTIC
from locbench_multistep import FlashCounter
from repair_budget import RepairBudget
from replay_context_memory import visible
from session_store import records


def replay(path):
    journal = list(records(path))
    header = next(r for r in journal if r["event"] == "session")
    last = next(r for r in journal if r["event"] == "checkpoint" and r["step"] == 4)
    previous = next(r["body"] for r in journal if r["event"] == "request" and r["step"] == 4)
    original = dict(previous, messages=last["messages"])
    recorded = next(r["input_tokens"] for r in journal if r["event"] == "token_count" and r["step"] == 5)
    count = FlashCounter()
    args = count, header["strategy"], header["context_tokens"], header["keep_turns"]
    _, old = Budget(*args).preview(original, lambda *_a, **_kw: None)
    if old != recorded:
        raise ValueError("Legacy replay disagrees with the recorded input count")
    budget = RepairBudget(*args)
    changes = []

    def record(kind, **fields):
        if kind in ("compression", "budget_window", "tool_admission"):
            changes.append({k: fields[k] for k in ("action", "before_tokens", "after_tokens")})

    admitted = [budget.admit_tool(m, record) if m["role"] == "tool" else m for m in last["messages"]]
    after, size = budget.prepare(dict(original, messages=admitted), record)
    def last_round(messages):
        start = max(i for i, m in enumerate(messages) if m["role"] == "assistant")
        return messages[start:]

    def evidence(messages):
        text = "\n".join(visible(m)[1] for m in messages)
        paths = set(re.findall(r"(?<![\w.-])[\w./-]+\.py\b", text))
        files = {p.removeprefix("./") for p in paths} & header["source_hashes"].keys()
        errors = {line.strip() for line in text.splitlines() if DIAGNOSTIC.search(line.strip())}
        return files, errors

    latest = last_round(last["messages"])
    before_files, before_errors = evidence(latest)
    after_files, after_errors = evidence(last_round(after["messages"]))
    if before_files - after_files or before_errors - after_errors:
        raise ValueError("Final turn lost observed evidence")
    all_errors = evidence(last["messages"])[1]
    retained_errors = evidence(after["messages"])[1]
    return dict(session=header["session_id"], step=5, tokenizer=count.source,
                raw_tokens=count(original), legacy_tokens=old, new_tokens=size, limit=budget.tokens,
                actions=changes, latest_paths=sorted(before_files),
                latest_errors=len(before_errors), latest_unchanged=latest == last_round(after["messages"]),
                all_errors=len(all_errors), retained_errors=len(all_errors & retained_errors),
                offered_tools=[s["function"]["name"] for s in original["tools"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(replay(parser.parse_args().journal), ensure_ascii=False, indent=2))
