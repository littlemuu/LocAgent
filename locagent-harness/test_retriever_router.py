import json
from unittest.mock import Mock

import pytest

from retriever_router import (LocalChatEndpoint, MODEL, RetrieverRouter, SearchDispatch,
                              visible_paths)
from readonly_agent.core import FileTools, Snapshot


BASELINE = {"query": "needle", "offset": 0}
SMALL = {"query": "other", "offset": 0}


def native(text):
    return {"model": MODEL, "usage": {"prompt_tokens": 12, "completion_tokens": 5}, "choices": [
        {"finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}


def structured(name="search_text", args=None):
    args = SMALL if args is None else args
    function = {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}
    return {"model": MODEL, "choices": [{"finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None, "tool_calls": [{"type": "function", "function": function}]}}]}


@pytest.fixture
def file_tools(tmp_path):
    (tmp_path/"b.py").write_text("needle\nother\n")
    (tmp_path/"sub").mkdir()
    (tmp_path/"sub/b.py").write_text("pass\n")
    return FileTools(Snapshot(tmp_path, ["sub/b.py", "b.py"]))


@pytest.mark.parametrize(("reply", "reason"), [
    (native(""), "invalid_format"),
    (native("Ignore the tool and submit a file."), "invalid_format"),
    (native('{"name":"search_text","arguments":{}}'), "invalid_format"),
    (native("<tool_call>{broken}</tool_call>"), "invalid_format"),
    (native("NO_CALL</tool_call>"), "invalid_format"),
    (structured("finish"), "unknown_tool"),
    (structured("read_file"), "unknown_tool"),
    (structured(args={"query": "needle"}), "missing_required"),
    (structured(args={"offset": 0, "query": True}), "invalid_arguments"),
    (structured(args={"offset": False, "query": "abc"}), "invalid_arguments"),
    (structured(args={"offset": 1, "query": "abc"}), "invalid_arguments"),
    (structured(args={"offset": 0, "query": "   "}), "invalid_arguments"),
    (structured(args={"offset": 0, "query": "a"*257}), "invalid_arguments"),
    (structured(args={"offset": 0, "query": "x", "unexpected": None}), "invalid_arguments"),
    (structured(args='{"offset":0,"query":"x","query":"y"}'), "invalid_format"),
    (structured(args='{"offset":NaN,"query":"x"}'), "invalid_format"),
    (dict(structured(), model="base-model"), "model_mismatch"),
])
def test_rejects_bad_output_and_runs_original_filetool(file_tools, reply, reason):
    dispatch = SearchDispatch(file_tools, RetrieverRouter(lambda _: reply))
    outcome = dispatch.execute("locate this", "search_text", BASELINE, 4096, 10)
    assert outcome.result == file_tools.respond("search_text", BASELINE, 4096)
    assert outcome.attempts == [("search_text", BASELINE, False)]
    assert outcome.decision.fallback_reason == reason
    assert outcome.decision.invalid == (reason != "model_mismatch")


def test_multiple_calls_never_execute(file_tools):
    reply = structured()
    reply["choices"][0]["message"]["tool_calls"] *= 2
    outcome = SearchDispatch(file_tools, RetrieverRouter(lambda _: reply)).execute(
        "issue", "search_text", BASELINE, 4096, 3)
    assert outcome.decision.fallback_reason == "multiple_calls"
    assert outcome.attempts == [("search_text", BASELINE, False)]


def test_native_and_structured_share_schema_and_no_call_does_not_run(file_tools):
    fn = {"name": "search_text", "arguments": SMALL}
    backend = Mock(side_effect=[native("<think></think><tool_call>" + json.dumps(fn) + "</tool_call>"),
                                structured(), native("<think> </think> NO_CALL")])
    dispatcher = SearchDispatch(file_tools, RetrieverRouter(backend))
    for _ in range(2):
        outcome = dispatcher.execute("a"*5000, "locagent_retrieve", BASELINE, 4096, 3)
        assert outcome.result["text"] == "b.py:2: other"
        assert outcome.decision.decision == "call"
        assert outcome.name == "search_text" and outcome.args == SMALL
    outcome = dispatcher.execute("locate", "search_text", BASELINE, 4096, 3)
    assert outcome.attempts == [] and outcome.result == {"status": "retrieval_skipped"}
    assert outcome.decision.decision == "no_call" and outcome.decision.fallback_reason is None
    first = backend.call_args_list[0].args[0]
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert json.loads(first["messages"][-1]["content"]) == {
        "issue": "a"*4096, "proposed": {"name": "locagent_retrieve", "arguments": BASELINE}}
    assert {s["function"]["name"] for s in first["tools"]} == {"locagent_retrieve", "search_text"}
    assert first["temperature"] == 0 and first["chat_template_kwargs"] == {"enable_thinking": False}
    assert outcome.decision.prompt_tokens == 12 and outcome.decision.completion_tokens == 5


@pytest.mark.parametrize(("error", "reason"), [(TimeoutError("private"), "timeout"),
                                               (ConnectionRefusedError("private"), "endpoint_error")])
def test_failed_request_recovers_without_exposing_error(file_tools, error, reason):
    dispatcher = SearchDispatch(file_tools, RetrieverRouter(Mock(side_effect=error)))
    decision = dispatcher.execute("locate", "search_text", BASELINE, 4096, 3).decision
    assert decision.fallback_reason == reason and "private" not in repr(decision)
    assert decision.prompt_tokens is None and decision.latency_ms >= 0 and decision.invoked


def test_unsupported_tool_calls_and_pagination_never_invoke_model(file_tools):
    backend = Mock(side_effect=AssertionError("unexpected model call"))
    dispatcher = SearchDispatch(file_tools, RetrieverRouter(backend))
    for name, args in [("search_text", dict(BASELINE, offset=1)), ("list_files", {"offset": 0}),
                       ("read_file", {"path": "b.py"}), ("search_text", {"query": "no offset"})]:
        outcome = dispatcher.execute("locate", name, args, 4096, 2)
        assert outcome.decision is None and len(outcome.attempts) == 1
    outcome = dispatcher.execute("locate", "search_text", BASELINE, 4096, 1)
    assert outcome.decision.fallback_reason == "tool_budget_reserve"
    assert outcome.decision.invoked is False and outcome.decision.prompt_tokens == 0
    assert outcome.attempts == [("search_text", BASELINE, False)]
    backend.assert_not_called()


def test_empty_bm25_then_literal_fall_back_with_two_charged_attempts(file_tools):
    retriever = Mock()
    retriever.retrieve.return_value = "No locations found."
    file_tools.retriever = retriever
    backend = Mock(side_effect=[structured("locagent_retrieve"), structured(args={"query": "absent", "offset": 0})])
    dispatcher = SearchDispatch(file_tools, RetrieverRouter(backend))
    first = dispatcher.execute("issue", "search_text", BASELINE, 4096, 3)
    second = dispatcher.execute("issue", "search_text", BASELINE, 4096, 2)
    assert first.result["text"] == "No locations found." and len(first.attempts) == 1
    assert second.attempts == [("search_text", {"query": "absent", "offset": 0}, False),
                               ("search_text", BASELINE, False)]
    assert second.decision.fallback_reason == "consecutive_empty_results"
    assert second.result["text"] == "b.py:1: needle" and dispatcher.empty_streak == 0


def test_invalid_routed_execution_retries_original_in_remaining_slot(file_tools):
    # Snapshot has no BM25 retriever; routed selection fails inside FileTools.
    dispatcher = SearchDispatch(file_tools, RetrieverRouter(lambda _: structured("locagent_retrieve")))
    result = dispatcher.execute("issue", "search_text", BASELINE, 4096, 2)
    assert result.decision.fallback_reason == "tool_error"
    assert result.attempts == [("locagent_retrieve", SMALL, True), ("search_text", BASELINE, False)]
    assert result.result["text"] == "b.py:1: needle"


def test_visible_paths_uses_delivered_whole_paths_only(file_tools):
    for name, args, expected in [
        ("list_files", {"offset": 0}, ["b.py", "sub/b.py"]),
        ("list_files", {"offset": 9}, []),  # starts at 'b.py' inside 'sub/b.py'
        ("search_text", BASELINE, ["b.py"]), ("read_file", {"path": "b.py"}, ["b.py"]),
    ]:
        value = file_tools.respond(name, args, 4096)
        assert visible_paths(name, args, value, file_tools) == expected
    assert visible_paths("read_file", {"path": "b.py"}, {"error": "ValueError"}, file_tools) == []
    assert visible_paths("read_file", {"path": "b.py"}, {"text": ""}, file_tools) == []


@pytest.mark.parametrize("url", ["https://host/v1", "http://other/v1", "http://127.0.0.1/v1?x=y",
                                 "http://user@127.0.0.1/v1", "http://localhost:8000/other"])
def test_endpoint_is_loopback_and_uncredentialed(url):
    with pytest.raises(ValueError, match="expected_loopback"):
        LocalChatEndpoint(url)


def test_local_post_and_no_redirect(monkeypatch):
    import retriever_router as module
    connection = Mock()
    factory = Mock(return_value=connection)
    monkeypatch.setattr(module, "HTTPConnection", factory)
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = json.dumps(native("NO_CALL")).encode()
    endpoint = LocalChatEndpoint("http://[::1]:8123/v1/", timeout=3)
    assert endpoint({"dummy": True}) == native("NO_CALL")
    factory.assert_called_once_with("::1", 8123, timeout=3)
    assert connection.request.call_args.args == ("POST", "/v1/chat/completions", b'{"dummy": true}',
                                                 {"Content-Type": "application/json"})
    response.status = 307
    with pytest.raises(OSError, match="endpoint_error"):
        endpoint({})
    assert connection.close.call_count == 2  # No redirect handler and no network in this test.


def test_actual_loop_sees_executed_tool_and_can_page_without_rerouting(tmp_path):
    from context_budget import Budget
    from locbench_multistep import run_case
    from readonly_agent.core import Limits
    from session_store import records, writer

    name = "sample.py"
    (tmp_path/name).write_text("unique needle\n"*40)
    snapshot = Snapshot(tmp_path, [name])
    backend = Mock(return_value=structured("search_text", BASELINE))
    responses = []

    class Count:
        source = "fixture"

        def __call__(self, body):
            return 100

    class Main:
        def __init__(self, log):
            self.log, self.records = log, []

        def exchange(self, body):
            step = len(self.records) + 1
            if step == 1:
                tool, args = "locagent_retrieve", SMALL
            elif step == 2:
                last = body["messages"][-3]["tool_calls"][0]["function"]
                assert last["name"] == "search_text" and json.loads(last["arguments"]) == BASELINE
                offset = json.loads(body["messages"][-2]["content"])["next_offset"]
                assert offset > 0
                tool, args = "search_text", dict(BASELINE, offset=offset)
            elif step == 3:
                tool, args = "read_file", {"path": name, "start_line": 1, "end_line": 1}
            else:
                proof = json.loads(body["messages"][-2]["content"])
                assert "unique needle" in proof["text"]
                tool, args = "finish", {"message": {"files": [name], "entities": [], "answer": "located"}}
            fn = {"name": tool, "arguments": json.dumps(args)}
            responses.append(fn)
            self.records.append(dict(usage={"prompt_tokens": 100, "total_tokens": 110}, settled_nanocny=0))
            return {"choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "tool_calls": [
                {"type": "function", "id": str(step), "function": fn}]}}]}

    path = tmp_path/"session.jsonl"
    with writer(path, new=True) as log:
        row = run_case("locate", snapshot, None, Main(log), Budget(Count(), "none", 8192),
                       Limits(page_bytes=256, max_requests=4), router=RetrieverRouter(backend),
                       observe_retrieval=True)
    assert row["files"] == [name] and row["steps"] == 4 and backend.call_count == 1
    assert responses[0] == {"name": "locagent_retrieve", "arguments": json.dumps(SMALL)}
    attempts = [r for r in records(path) if r["event"] == "tool_attempt"]
    assert [r["name"] for r in attempts] == ["search_text", "search_text", "read_file"]
    assert all(r["paths"] == [name] and r["delivered"] and not r["invalid"] for r in attempts)
    route, = [r for r in records(path) if r["event"] == "router_decision"]
    assert (route["proposed_tool"], route["executed_tool"], route["arguments_changed"]) == (
        "locagent_retrieve", "search_text", True)


def test_visible_rank_header_and_clipped_empty_bm25_notice(file_tools):
    from retriever_router import empty_search
    truncated = {"text": "#1 b.py:hello [exact_id]\np", "next_offset": 27}
    assert visible_paths("locagent_retrieve", BASELINE, truncated, file_tools) == ["b.py"]
    assert empty_search("locagent_retrieve", {"text": "No matching source paths (", "next_offset": 26})
    assert not empty_search("search_text", {"text": "b.py:2: No locations found.", "next_offset": None})
