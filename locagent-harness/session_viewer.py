"""Build a self-contained, read-only viewer from saved journals and replay scores."""
import argparse
from collections import Counter
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from session_store import records
from viewer_redact import clean

HOME = Path(__file__).resolve().parent
ASSETS = HOME / "viewer"
ARMS = ("none", "truncate", "summarize", "diagnostic", "memory")
STATUS = {"completed": "完成", "finish_tool": "完成", "plain_text_stop": "完成",
          "context_limit": "超预算停机", "budget_exhausted": "超预算停机", "ledger_stop": "超预算停机",
          "error": "中断", "failed": "中断"}


def display(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def memory_entries(value):
    if value is None:
        return []
    try:
        obj = json.loads(value) if isinstance(value, str) else value
        entries = obj["working_memory"]
        if isinstance(entries, list) and all(isinstance(item, dict) and "kind" in item and "value" in item for item in entries):
            return entries
    except (ValueError, TypeError, KeyError):
        pass
    return None


def identity(item):
    if "id" in item:
        return item["kind"], item["id"]
    kind = item["kind"]
    if kind == "traceback":
        return kind, ""
    if kind == "test":
        return kind, item["value"].partition(" → shell exit ")[0]
    return kind, item["value"]


def memory_diff(old, new):
    if old is None or new is None:
        return None
    removed = [item for item in old if item not in new]
    added = [item for item in new if item not in old]
    # Only pair unambiguous identities. Unrelated entries may share the same kind.
    old_counts = Counter(map(identity, removed))
    new_counts = Counter(map(identity, added))
    changes = []
    for item in removed[:]:
        key = identity(item)
        if old_counts[key] == new_counts[key] == 1:
            updated = next(x for x in added if identity(x) == key)
            changes.append({"old": item, "new": updated})
            added.remove(updated)
            removed.remove(item)
    return dict(added=added, removed=removed, modified=changes)


def new_round(step, resumed):
    return dict(step=step, resumed=resumed, attempts=1, changes=[], legacy=[], tools=[],
                memory=None, memory_text=None, before=None, input=None, actual=None, sent=False)


def canonical(msg):
    return json.dumps(msg, sort_keys=True, ensure_ascii=False)


def message_changes(old, new):
    """Diff only a known original history and the corresponding saved request."""
    matcher = SequenceMatcher(None, list(map(canonical, old)), list(map(canonical, new)), autojunk=False)
    return [dict(original=old[a:b], replacement=new[c:d]) for tag,a,b,c,d in matcher.get_opcodes()
            if tag != "equal" and a != b]


def parse_session(path, batch=False):
    turns, receipts, config = {}, {}, {}
    run_id = path.parent.parent.name + "/" + path.parent.name if batch else path.stem
    status, terminal, result, previous_config = "中断", None, {}, False
    original = []
    resumed = fresh_attempt = False
    for row in records(path):
        kind, step = row["event"], row.get("step")
        if kind == "session":
            config = row
        elif kind == "result":
            result = row
            terminal = row.get("status")
            status = STATUS.get(terminal)
        elif kind == "interrupted" and step in turns:
            turns[step]["interruption"] = row.get("signal")
        elif kind == "resume" and row.get("prepared_step") in turns:
            # This checkpoint resumes an already prepared request, including its compression log.
            turn = turns[row["prepared_step"]]
            turn["resumed"] = True
            turn["restored_memory_sha256"] = row.get("memory_sha256")
        elif kind == "provider_reuse" and step in turns:
            turns[step]["reused_receipt"] = row.get("response_id")
        elif kind == "resume" or (kind == "config" and previous_config):
            resumed = fresh_attempt = True
        if kind == "config":
            previous_config = True
        if kind == "checkpoint":
            original = row.get("messages", [])[2:]
        if type(step) is not int or step < 1 or kind not in {
                "token_count","compression","request","response","provider_reply","tool","tool_result","tool_clipped"}:
            continue
        if fresh_attempt or step not in turns:
            attempts = turns[step]["attempts"]+1 if step in turns else 1
            turns[step] = new_round(step, resumed)
            turns[step]["attempts"] = attempts
            resumed = fresh_attempt = False
        turn = turns[step]
        if kind == "token_count":
            turn.update(input=row.get("input_tokens"), budget=row.get("budget"), tokenizer=row.get("tokenizer"))
            if "working_memory" in row:
                turn.update(memory=memory_entries(row["working_memory"]), memory_text=row["working_memory"])
        elif kind == "compression":
            if turn["before"] is None:
                turn["before"] = row.get("before_tokens")
            turn["changes"].append(dict(before=row.get("before_tokens"), after=row.get("after_tokens"),
                                        roles=row.get("message_types"), original=row.get("original_messages"),
                                        replacement=row.get("replacement_messages")))
        elif kind == "request":
            turn["sent"] = True
            messages = row.get("body", {}).get("messages", [])
            if messages:
                content = next((m.get("content") for m in messages if m.get("name")=="working_memory"), None)
                turn.update(memory=memory_entries(content), memory_text=content)
                if original and turn["changes"] and all(c["original"] is None for c in turn["changes"]):
                    # Loc-Bench appends one ephemeral controller notice to each request.
                    turn["legacy"] = message_changes(original, messages[2:-1] if batch else messages[2:])
            if turn["input"] is None:
                turn["input"] = row.get("input_estimate")
        elif kind in ("response", "provider_reply"):
            choices = row.get("body", {}).get("choices") or []
            if choices:
                msg = choices[0].get("message", {})
                calls = msg.get("tool_calls") or []
                if batch and kind == "provider_reply":
                    original.append(dict(role="assistant", content=msg.get("content"), tool_calls=calls))
                if calls:
                    turn["tools"] = [dict(id=c.get("id"), name=c["function"]["name"],
                                          args=c["function"].get("arguments"), result=None) for c in calls]
            if kind == "response":
                usage = row.get("usage")
                usage = usage if isinstance(usage, dict) else {}
                turn["actual"] = usage.get("prompt_tokens")
                receipts[step] = (usage.get("total_tokens"), row.get("settled_nanocny"))
        elif kind in ("tool", "tool_result"):
            msg = row.get("message", {})
            if batch and msg:
                original.append(msg)
            call = next((c for c in turn["tools"] if c["result"] is None and (
                c["id"] == msg.get("tool_call_id") if msg else c["name"] == row.get("name"))), None)
            if call is None:
                call = dict(name=row.get("name"), args=row.get("arguments"), id=msg.get("tool_call_id"))
                turn["tools"].append(call)
            # A preview is enough here. Compression originals are retained in full above.
            text = display(clean(msg.get("content") if msg else row.get("result")))
            call["result"] = text[:600] + ("…" if len(text)>600 else "")
        elif kind == "tool_clipped":
            turn["changes"].append(dict(roles=["tool"], original=row.get("original_content"), replacement=row.get("replacement_content"),
                                        original_chars=row.get("original_chars"), sent_chars=row.get("sent_chars")))
    rounds = [turns[k] for k in sorted(turns)]
    prior = []
    previous_step = 0
    for turn in rounds:
        if turn["step"] != previous_step + 1:
            prior = None
        previous_step = turn["step"]
        turn["diff"] = memory_diff(prior, turn["memory"])
        prior = turn["memory"]
    def total(i):
        if not receipts or any(t["sent"] and t["step"] not in receipts for t in rounds):
            return None
        values = [r[i] for r in receipts.values()]
        return sum(values) if all(type(v) is int for v in values) else None
    budget = config.get("context_tokens") or next((t.get("budget") for t in rounds if t.get("budget")), None)
    return clean(dict(id=config.get("session_id", run_id), strategy=config.get("strategy", path.parent.name if batch else None),
                      budget=budget, status=status, terminal=terminal, rounds=rounds,
                      tokens=result.get("tokens", total(0)), cost=result.get("settled_nanocny", total(1)),
                      source="Loc-Bench" if batch or config.get("mode") == "locbench" else ("脚本会话" if config.get("scripted") else "Harness"),
                      example=config.get("example") is True))


def load_replay(folder):
    path = folder/"per-case.json"
    if not path.exists():
        return []
    cases = json.loads(path.read_bytes())
    sidecar = folder/"round-evidence.json"
    details = json.loads(sidecar.read_bytes()) if sidecar.exists() else {}
    if details and details.get("kinds") != ["gold_path","patch_filename","error_line"]:
        raise ValueError("Unexpected replay evidence schema")
    indexed = {(r["instance_id"], r["trajectory_sha256"]):r for r in details.get("cases", [])}
    output = []
    for case in cases:
        key = case["instance_id"], case["trajectory_sha256"]
        matched = indexed.get(key, {})
        if matched and len(matched["rounds"]) != case["rounds"]:
            raise ValueError("Replay round count mismatch")
        output.append(dict(id=key[0], count=case["rounds"], anchors=matched.get("anchors", []),
                           rounds=matched.get("rounds", []), variants=[
                               v for v in case["variants"] if v["strategy"] in ("truncate","memory")]))
    return clean(output)


def generate(runs, replay, output):
    sessions = [parse_session(p) for p in sorted(runs.glob("*.jsonl")) if not p.is_symlink()]
    # Also support real sessions from the local three-arm pilot, with the same journal events.
    sessions.extend(parse_session(p, batch=True) for p in sorted(runs.glob("locbench-memory60-*/*/*/session.jsonl"))
                    if p.parent.name in ARMS and not p.is_symlink())
    data = json.dumps(dict(sessions=sessions, replay=load_replay(replay)), separators=(",",":"), ensure_ascii=False)
    page = (ASSETS/"page.html").read_text().replace("/* VIEWER_STYLE */", (ASSETS/"style.css").read_text())
    page = page.replace("/* VIEWER_APP */", (ASSETS/"app.js").read_text())
    page = page.replace("/* VIEWER_DATA */", data.replace("<", "\\u003c").replace("&","\\u0026"))
    if output.suffix.lower() != ".html":
        raise ValueError("Choose an .html output file")
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=output.parent, delete=False, encoding="utf-8") as tmp:
        tmp.write(page)
    os.replace(tmp.name, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=HOME/"runs")
    parser.add_argument("--replay", type=Path, default=HOME/"docs/offline-replay-r1")
    parser.add_argument("--output", type=Path, default=HOME/"runs/session-viewer/index.html")
    args = parser.parse_args()
    generate(args.runs, args.replay, args.output)
    print(args.output.resolve())
