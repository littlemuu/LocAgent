import json
from types import SimpleNamespace

import pytest

from context_budget import Budget, ContextLimit, packed
from loop import run
from repair_budget import RepairBudget, session_budget
from run import ScriptedTransport
from session_store import records, writer


class Count:
    source = "fixture:characters"

    def __call__(self, body):
        return len(packed(body))


def turn(number, text, result):
    return [
        dict(role="assistant", content=text, tool_calls=[dict(id=str(number), type="function",
             function=dict(name="read", arguments=packed({"path": f"src/mod{number}.py"})))]),
        dict(role="tool", tool_call_id=str(number), content=packed(result)),
    ]


def body(*messages):
    return dict(tools=[], messages=[dict(role="system", content="rules"),
                                    dict(role="user", content="issue"), *messages])


class Events(list):
    capture_changes = True

    def __call__(self, kind, **fields):
        self.append(dict(event=kind, **fields))


def test_full_journal_bounded_next_request_and_checkpoint(tmp_path):
    huge = {"stdout": "HEAD\n" + "中文输出\n" * 500 + "RuntimeError: bad\nTAIL", "stderr": "", "exit_code": 1}
    tools = SimpleNamespace(functions={"bash": lambda **kw: huge})
    calls = [("bash", {"command": "test"}), ("finish", {"message": "done"})]
    responses = [dict(choices=[dict(finish_reason="tool_calls", message=dict(role="assistant", tool_calls=[
        dict(id=str(i), type="function", function=dict(name=name, arguments=packed(args))) ]))])
                 for i, (name, args) in enumerate(calls)]
    path = tmp_path/"session.jsonl"
    budget = RepairBudget(Count(), "memory", 4096, 3, tool_tokens=256)
    with writer(path, new=True) as log:
        continuation = SimpleNamespace(state=None, save=lambda step, messages: log.append(
            dict(event="checkpoint", step=step, messages=messages)))
        assert run(dict(instance_id="example", problem_statement="issue"), ScriptedTransport(responses),
                   tools, 2, log, context_budget=budget, continuation=continuation) == "finish_tool"
    events = list(records(path))
    assert next(r["result"] for r in events if r["event"] == "tool") == huge
    cap, = [r for r in events if r["event"] == "tool_admission"]
    sent = next(r["body"]["messages"][-1] for r in events if r["event"] == "request" and r["step"] == 2)
    assert cap["replacement_messages"] == [sent]
    assert next(r["messages"][-1] for r in events if r["event"] == "checkpoint") == sent
    assert cap["before_tokens"] > 256 >= cap["after_tokens"] == budget.tool_size(sent["content"])
    assert all(s in sent["content"] for s in ["HEAD", "TAIL", "RuntimeError: bad", "已截断，共 503 行，可用 sed/行号再读"])


def test_below_limits_leaves_input_unchanged():
    budget = RepairBudget(Count(), "memory", 8192, 3)
    original = body(*turn(1, "read file", {"stdout": "short"}))
    events = Events()
    assert budget.admit_tool(original["messages"][-1], events) is original["messages"][-1]
    assert budget.prepare(original, events)[0] == original
    assert [r["event"] for r in events] == ["token_count"]


def test_windows_shrink_to_one_without_losing_instruction_or_split_calls():
    latest = [dict(role="user", content="next instruction"), *turn(3, "latest", {"stderr": "ValueError: needle"})]
    original = body(*turn(1, "a"*1000, {"stdout": "src/mod1.py"}),
                    *turn(2, "b"*1800, {"stdout": "src/mod2.py"}), *latest)
    events = Events()
    candidate, size = RepairBudget(Count(), "memory", 1000, 3).prepare(original, events)
    assert size <= 1000 and [r["keep_turns"] for r in events if r["event"] == "budget_window"] == [2, 1]
    assert candidate["messages"][-len(latest):] == latest
    assert candidate["messages"][:2] == original["messages"][:2]
    assert len(original["messages"]) == 9


def test_last_turn_large_tool_clipped_keeps_middle_error_and_path():
    result = {"stdout": "head\n" + "before\n"*100 + "ValueError: bad\nsrc/evidence.py\n" + "after\n"*100 + "tail"}
    latest = turn(3, "check src/lib.py", result)
    original = body(*latest)
    events = Events()
    candidate, size = RepairBudget(Count(), "memory", 700, 3).prepare(original, events)
    assert size <= 700 and candidate["messages"][:-1] == original["messages"][:-1]
    tool = candidate["messages"][-1]
    assert tool["tool_call_id"] == "3"
    stdout = json.loads(tool["content"])["stdout"]
    assert "ValueError: bad" in stdout and "src/evidence.py" in stdout
    change, = [r for r in events if r["event"] == "compression"]
    assert change["action"] == "截断保护轮工具输出"
    assert change["original_messages"] == [latest[-1]] and change["before_tokens"] > change["after_tokens"]


def test_context_stop_identifies_irreducible_message():
    events = Events()
    original = body(*turn(1, "a"*600, {"stdout": "old"}), *turn(2, "z"*2000, {"stdout": "small"}))
    with pytest.raises(ContextLimit, match=r"assistant read"):
        RepairBudget(Count(), "memory", 800, 3).prepare(original, events)
    assert events[-1]["event"] == "budget_stop"
    assert events[-1]["before_tokens"] == events[-1]["after_tokens"] > 800


def test_legacy_budget_and_explicit_cap():
    config = dict(strategy="memory", context_tokens=8192, keep_turns=3)
    assert type(session_budget(Count(), config)) is Budget
    assert session_budget(Count(), dict(config, tool_result_tokens=512)).tool_tokens == 512
    with pytest.raises(ValueError):
        session_budget(Count(), dict(config, tool_result_tokens=0))


def test_discount_optional_memory_before_stopping():
    recent = turn(3, "z"*1400, {"stdout": "small"})
    old = turn(1, "x"*900, {"stderr": "ValueError: historical evidence"})
    minimum = Count()(body(*recent))
    events = Events()
    candidate, count = RepairBudget(Count(), "memory", minimum, 3).prepare(body(*old, *recent), events)
    assert candidate == body(*recent) and count == minimum
    assert any(r.get("action") == "淘汰剩余早期记忆" for r in events)


def test_one_line_tool_and_schema_only_limit():
    budget = RepairBudget(Count(), "memory", 150, 3, tool_tokens=96)
    original = dict(role="tool", tool_call_id="long", content="A" + "测"*10000 + "Z")
    new = budget.admit_tool(original, Events())
    assert new["content"].startswith("A") and new["content"].endswith("Z")
    assert "共 1 行" in new["content"] and budget.tool_size(new["content"]) <= 96
    events = Events()
    with pytest.raises(ContextLimit, match="工具定义和请求封装"):
        budget.prepare(dict(body(), tools=["x"*500]), events)


def test_last_turn_fits_with_minimal_reread_notice():
    latest = turn(1, "read", {"stdout": "x"*2000})
    budget = RepairBudget(Count(), "memory", 500, 1)
    minimal = budget.bounded_result(latest[-1]["content"], 0, edges_only=True)
    tight = Count()(body(latest[0], dict(latest[-1], content=minimal)))
    budget = RepairBudget(Count(), "memory", tight, 1)
    events = Events()
    result, count = budget.prepare(body(*latest), events)
    assert count == tight and "可用 sed/行号再读" in result["messages"][-1]["content"]
    assert events[-2]["action"] == "工具输出仅留首尾与重读提示"
