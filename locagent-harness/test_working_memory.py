import json

from context_budget import Budget, packed
from working_memory import compact_history, extract, memory_message


class CharCount:
    source = "fixture"
    def __call__(self, body):
        return len(packed(body))


def tool(name, args, result, call_id="call"):
    return [{"role": "assistant", "tool_calls": [{"id": call_id, "function": {
        "name": name, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}]


def entries(message):
    return [(r["kind"], r["value"]) for r in json.loads(message["content"])["working_memory"]]


def test_working_memory_survives_deleted_tool_and_respects_anchors():
    prefix = [{"role": "system", "content": "rules"}, {"role": "user", "content": "issue"}]
    old = tool("bash", {"command": "x" * 7000}, {"stderr": "x" * 6000 + "\nValueError: crucial"})
    extra = [{"role": "system", "content": "extra"}]
    recent = tool("read", {"path": "src/b.py"}, {"stdout": "recent"}, "recent")
    body = {"messages": prefix + old + extra + recent, "tools": []}
    stages = []
    budget = Budget(CharCount(), "memory", 4096, 1)
    new, _ = budget.preview(body, lambda *a, **kw: None, stages.append)
    assert new["messages"][:2] == prefix and new["messages"][3:] == extra + recent
    note = new["messages"][2]
    assert note["name"] == "working_memory" and ("diagnostic", "ValueError: crucial") in entries(note)
    assert stages[0]["messages"][3]["content"] != old[1]["content"]
    assert body["messages"][3] == old[1]
    assert budget.prepare(new, lambda *a, **kw: None)[0] == new


def test_cap_evicts_oldest_and_deduplicates_across_notes_and_outputs():
    old = memory_message([("diagnostic", "TypeError: oldest"), ("diagnostic", "TypeError: repeated")])
    messages = [old, *tool("bash", {}, {"stderr": "\n".join(
        [f"ValueError: observation {i:02d}" for i in range(35)] + ["TypeError: repeated"])})]
    note, = compact_history(messages, CharCount(), 4096, lambda _: True)
    saved = entries(note)
    assert len(packed({"messages": [note], "tools": []})) <= 4096 * 15 // 100
    assert saved[-1] == ("diagnostic", "TypeError: repeated")
    assert len(set(saved)) == len(saved) and ("diagnostic", "TypeError: oldest") not in saved
    retained = [int(value[-2:]) for _, value in saved[:-1]]
    assert retained == list(range(retained[0], 35)) and retained[0] > 0


def test_observed_evidence_and_last_complete_trace_only():
    old_trace = 'Traceback (most recent call last):\n  File "a.py", line 2\nValueError: first'
    latest = old_trace.replace("a.py", "b.py").replace("first", "last")
    messages = [
        *tool("localize", {}, {"entities": ["src/a.py:foo"], "files": ["src/a.py"]}),
        *tool("read", {"path": "src/b.py"}, {"exit_code": 0}),
        *tool("edit", {"path": "src/c.py"}, {"exit_code": 0}),
        *tool("edit", {"path": "src/unwritten.py"}, {"exit_code": 1}),
        *tool("bash", {"command": "cd /testbed && python -m pytest -q"}, {
            "exit_code": 1, "stdout": old_trace + "\n" + latest + "\n1 failed\nTraceback (most recent call last):"}),
        {"role": "assistant", "content": "I tried the import change but it failed."},
    ]
    note, = compact_history(messages, CharCount(), 16384, lambda _: True)
    saved = entries(note)
    assert [v for k, v in saved if k == "traceback"] == [latest]
    assert ("diagnostic", "ValueError: first") in saved
    assert [v for k, v in saved if k == "candidate_file"] == ["src/a.py", "src/b.py"]
    assert [v for k, v in saved if k == "edited_file"] == ["src/c.py"]
    assert ("test", "python -m pytest -q → shell exit 1 · 1 failed") in saved
    assert ("failed_attempt", messages[-1]["content"]) in saved


def test_retrieval_seed_and_tool_result_link_by_id():
    first = tool("edit", {"path": "wrong.py"}, {"exit_code": 1}, "a")
    second = tool("read", {"path": "real.py"}, {"exit_code": 0}, "b")
    messages = [{"role": "user", "content": 'Base revision locations: [{"path":"seed.py"}]'},
                {"role": "assistant", "tool_calls": first[0]["tool_calls"] + second[0]["tool_calls"]},
                second[1], first[1]]
    assert list(extract(messages)) == [(0, "candidate_file", "seed.py"), (2, "candidate_file", "real.py")]


def test_python_shell_edit_records_bound_write_target_only():
    code = """python - <<'PYCODE'
p = 'src/first.py'
data = open(p).read()
p = 'src/second.py'
open(p, 'w').write(data)
if False:
    open('never.py', 'w')
PYCODE"""
    assert list(extract(tool("bash", {"command": code}, {"exit_code": 0}))) == [
        (1, "edited_file", "src/second.py")]
    assert list(extract(tool("bash", {"command": code}, {"exit_code": 1}))) == []

def test_test_pipeline_keeps_redirection_and_labels_shell_status():
    cmd = "cd /testbed && pytest tests/a.py 2>&1 | tail -4"
    items = list(extract(tool("bash", {"command": cmd}, {"stdout": "1 failed", "exit_code": 0})))
    assert items == [(1, "test", "pytest tests/a.py 2>&1 | tail -4 → shell exit 0 · 1 failed")]


def test_budget_remerges_protected_note_without_creating_duplicate():
    prefix = [{"role": "system", "content": "rules"}, {"role": "user", "content": "issue"}]
    prior = memory_message([("diagnostic", "ValueError: prior"), ("candidate_file", "Makefile")])
    old = tool("read", {"path": "Makefile", "label": "x" * 6000}, {"exit_code": 0})
    recent = tool("read", {"path": "recent.py"}, {"exit_code": 0}, "recent")
    original = prefix + [prior] + old + recent
    body, _ = Budget(CharCount(), "memory", 4096, 1).prepare(
        {"messages": original, "tools": []}, lambda *a, **kw: None)
    assert body["messages"][:2] == prefix and body["messages"][3:] == recent
    assert entries(body["messages"][2]) == entries(prior)
