import json

import pytest

from replay_development_failures import Call, Turn, measure, parse_log, summarize


def shell(command, stdout="", stderr="", code=0):
    return Call("bash", {"command": command}, dict(stdout=stdout, stderr=stderr, exit_code=code))


def read(path, text):
    return Call("read_file", {"path": path, "start_line": 1}, {"text": text})


def test_repeat_is_between_turns_within_six_and_resets_on_edit():
    a = shell("cd /testbed && sed -n '1,20p' x.py", stdout="data")
    turns = {n: Turn() for n in range(1, 17)}
    for n in (1, 6, 12, 13, 14, 15, 16):
        turns[n] = Turn([a, a])
    turns[14].changed = True
    row = measure(turns, set())
    assert row["hit_turns"]["repeat_probe"] == [6, 13, 16]
    assert row["hit_turns"]["over_retrieval"] == [6, 12, 13, 16]


def test_localization_requires_prior_complete_gold_read_and_redundant_whole_turn():
    a, b = read("a.py", "one"), read("b.py", "two")
    e = Call("search_text", {"query": "example"}, {"error": "closed"})
    turns = {1: Turn([a]), 2: Turn([a, a]), 3: Turn([b]), 4: Turn([a, e]), 5: Turn([b])}
    row = measure(turns, set(), {"a.py", "b.py"})
    assert row["all_gold_read_turn"] == 3
    assert row["hit_turns"]["over_retrieval"] == [5]
    assert row["observable_turns"]["cwd_scratch"] is None
    assert row["observable_turns"]["delayed_edit_test"] is None


def test_evidence_includes_stderr_cursor_entities_and_ignores_only_timing():
    cmd = shell("cat a.py", stdout="one")
    changed = shell("cat a.py", stdout="one", stderr="warning")
    changed.result["elapsed_seconds"] = 1
    slower = shell("cat a.py", stdout="one", stderr="warning")
    slower.result["elapsed_seconds"] = 2
    a = Call("search_text", {}, {"text": "one", "next_offset": 1})
    b = Call("search_text", {}, {"text": "one", "next_offset": 2})
    loc = Call("localize", {}, {"files": ["a.py"], "entities": ["a"]})
    more = Call("localize", {}, {"files": ["a.py"], "entities": ["a", "b"]})
    rejected = Call("read_file", {"path": "a"}, {"error": "ValueError"})
    turns = {i: Turn([call]) for i, call in enumerate(
        [cmd, changed, slower, a, b, loc, more, rejected, rejected], start=1)}
    metrics = measure(turns, set())["hit_turns"]
    assert metrics["over_retrieval"] == [3]
    assert metrics["repeat_probe"] == [2, 3, 5, 7]


def test_verified_issue_error_then_grace_and_attempted_test_ends_delay():
    signature = "ValueError: visible shape"
    fail = shell("cd /testbed && python repro.py", stderr=signature, code=1)
    inspect = shell("cat x.py", stdout="x")
    test = shell("cd /testbed && python -m pytest -q tests/test_x.py", code=2)
    turns = {1: Turn([fail]), 2: Turn([inspect]), 3: Turn([inspect]), 4: Turn([inspect]),
             5: Turn([test]), 6: Turn([inspect])}
    row = measure(turns, {signature})
    assert row["reproduction_turn"] == 1
    assert row["hit_turns"]["delayed_edit_test"] == [4]
    assert row["observable_turns"]["delayed_edit_test"] == 4
    assert measure(turns, {"TypeError: other error"})["reproduction_turn"] is None
    assert measure({1: Turn([fail])}, {signature})["observable_turns"]["delayed_edit_test"] is None


def test_path_failure_requires_directory_error_or_previously_observed_temp_file():
    missing = shell("cat /tmp/thing", stderr="cat: /tmp/thing: No such file or directory", code=1)
    turns = {1: Turn([missing]), 2: Turn([shell("touch /tmp/thing")]), 3: Turn([missing]),
             4: Turn([shell("cd missing", stderr="bash: cd: missing: No such file or directory", code=1)]),
             5: Turn([shell("python a.py", stderr="FileNotFoundError: unrelated.py", code=1)])}
    assert measure(turns, set())["hit_turns"]["cwd_scratch"] == [3, 4]


def test_na_aggregation_excludes_missing_sessions():
    observed = measure({1: Turn([shell("pwd")])}, set())
    inapplicable = measure({1: Turn([read("a", "one")])}, set(), {"a"})
    stats = summarize([observed, inapplicable])
    assert stats["cwd_scratch"] == dict(observable_sessions=1, observable_turns=1,
                                         hit_sessions=0, hit_turns=0)
    assert stats["delayed_edit_test"]["hit_turns"] is None


def test_localization_parser_binds_results_by_call_id_and_validates_terminal(tmp_path):
    raw = [
        {"event": "provider_reply", "step": 1, "body": {"choices": [{"message": {"tool_calls": [
            {"id": "a", "function": {"name": "read_file", "arguments": '{"path": "a"}'}},
            {"id": "b", "function": {"name": "read_file", "arguments": '{"path": "b"}'}}]}}]}},
        {"event": "response", "step": 1},
        {"event": "tool_result", "step": 1, "message": {"tool_call_id": "b", "content": '{"text": "two"}'}},
        {"event": "tool_result", "step": 1, "message": {"tool_call_id": "a", "content": '{"text": "one"}'}},
        {"event": "result", "steps": 1},
    ]
    path = tmp_path / "session.jsonl"

    def write(rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    write(raw)
    turns, _, _, _ = parse_log(path, True)
    assert [(c.args["path"], c.result["text"]) for c in turns[1].calls] == [("a", "one"), ("b", "two")]
    write([r for i, r in enumerate(raw) if i != 3])
    with pytest.raises(ValueError, match="Incomplete session"):
        parse_log(path, True)
