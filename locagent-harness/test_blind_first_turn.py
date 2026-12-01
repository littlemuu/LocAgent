import json
from unittest.mock import Mock

import pytest

from context_budget import Budget
from locbench_multistep import run_case
from readonly_agent.core import Limits, Snapshot
from retriever_router import MODEL, RetrieverRouter


def reply(text):
    return {"model": MODEL, "choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": text}}]}


class Log(list):
    secrets = ()


def execute(tmp_path, backend=None, **bounds):
    path = "sample.py"
    (tmp_path/path).write_text("needle\nmain1\nmain2\n")
    snapshot = Snapshot(tmp_path, [path])
    wire = Mock()
    wire.records, wire.log = [], Log()
    # An explicit log object, so no mock .interaction is inferred by the harness.
    bodies = []

    def exchange(body):
        bodies.append(body)
        step = len(bodies)
        if step == 1 and len(body["tools"]) > 1:
            actions = [("search_text", {"query": query, "offset": 0}) for query in ("main1", "main2")]
        else:
            actions = [("finish", {"message": {"files": [path], "entities": [], "answer": "located"}})]
        wire.records.append(dict(usage=dict(prompt_tokens=100, total_tokens=110), settled_nanocny=0))
        calls = [dict(type="function", id=f"main-{step}-{i}", function=dict(name=name, arguments=json.dumps(args)))
                 for i, (name, args) in enumerate(actions)]
        return {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "tool_calls": calls}}]}

    wire.exchange = exchange
    row = run_case("x"*4300, snapshot, None, wire, Budget(Mock(return_value=100, source="fixture"), "none", 8192),
                   limits=Limits(max_requests=2, **bounds),
                   blind_router=RetrieverRouter(backend) if backend else None, observe_retrieval=True)
    return row, bodies, wire.log


def test_independent_opening_executes_once_before_main_and_counts_budget(tmp_path):
    function = {"name": "search_text", "arguments": {"query": "needle", "offset": 0}}
    backend = Mock(return_value=reply("<tool_call>" + json.dumps(function) + "</tool_call>"))
    row, bodies, logs = execute(tmp_path, backend)
    assert backend.call_count == 1
    body = backend.call_args.args[0]
    assert json.loads(body["messages"][-1]["content"]) == {"issue": "x"*4096}
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert {t["function"]["name"] for t in body["tools"]} == {"locagent_retrieve", "search_text"}
    assert row["status"] == "completed" and row["steps"] == 2
    first = bodies[0]["messages"]
    assert [m["role"] for m in first] == ["system", "user", "assistant", "tool", "user"]
    call, evidence = first[2]["tool_calls"][0], first[3]
    assert evidence["tool_call_id"] == call["id"] and json.loads(call["function"]["arguments"]) == function["arguments"]
    assert json.loads(evidence["content"])["text"] == "sample.py:1: needle"
    assert "needle" in bodies[0]["messages"][2]["tool_calls"][0]["function"]["arguments"]
    opening, = [l for l in logs if l["event"] == "blind_opening"]
    assert (opening["step"], opening["decision"], opening["paths"], opening["query"]) == (0, "call", ["sample.py"], "needle")
    attempts = [l for l in logs if l["event"] == "tool_attempt"]
    assert [(l["step"], l["arguments"]["query"]) for l in attempts] == [(0,"needle"),(1,"main1"),(1,"main2")]
    assert row["evidence_bytes"] == len(evidence["content"].encode()) + sum(l["bytes"] for l in logs
                                                                         if l["event"] == "tool_result")
    assert [l["query"] for l in logs if l["event"] == "main_opening_search"] == ["main1", "main2"]
    assert [l["event"] for l in logs].index("blind_opening") < [l["event"] for l in logs].index("request")


@pytest.mark.parametrize("answer, error, decision, reason", [
    ("NO_CALL", None, "no_call", None),
    ('<tool_call>{"name":"read_file","arguments":{}}</tool_call>', None, "fallback", "unknown_tool"),
    ('<tool_call>{"name":"search_text","arguments":{"query":"x"}}</tool_call>', None, "fallback", "missing_required"),
    (None, TimeoutError(), "fallback", "timeout"),
])
def test_no_valid_opening_keeps_normal_main_first_request(tmp_path, answer, error, decision, reason):
    backend = Mock(return_value=reply(answer), side_effect=error)
    base, initial, _ = execute(tmp_path)
    row, actual, logs = execute(tmp_path, backend)
    assert row == base and actual == initial and backend.call_count == 1
    opening, = [l for l in logs if l["event"] == "blind_opening"]
    assert opening["decision"] == decision and opening["fallback_reason"] == reason and opening["paths"] == []
    assert not any(l["event"] == "tool_attempt" and l["step"] == 0 for l in logs)


def test_shared_tool_cap_includes_opening(tmp_path):
    backend = Mock(return_value=reply('<tool_call>{"name":"search_text","arguments":{"query":"needle","offset":0}}</tool_call>'))
    row, bodies, logs = execute(tmp_path, backend, max_tool_calls=1)
    assert row["steps"] == 1 and bodies[0]["tool_choice"]["function"]["name"] == "finish"
    assert [l["step"] for l in logs if l["event"] == "tool_attempt"] == [0]
