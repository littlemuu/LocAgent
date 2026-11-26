import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import bindings
from context_budget import Budget, ContextLimit, Counter, packed
from session_store import path_for, records, writer
import session


class Count:
    source = "fixture"
    def __call__(self, body):
        return len(packed(body))


def messages():
    return [
        {"role": "system", "content": "rules"}, {"role": "user", "content": "task"},
        {"role": "assistant", "tool_calls": [{"id": "old", "function": {
            "name": "bash", "arguments": "x" * 2000}}]},
        {"role": "tool", "tool_call_id": "old", "content":
         "HEAD" + "x" * 1200 + "\nAssertionError: sentinel\n" + "y" * 1200 + "TAIL"},
        {"role": "assistant", "tool_calls": [{"id": "new", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "new", "content": "newest"},
    ]


@pytest.mark.parametrize("strategy", ["truncate", "summarize"])
def test_priorities_and_protection(strategy):
    original = messages()
    body = dict(messages=original, tools=[])
    events = []
    def event(kind, **fields):
        events.append((kind, fields))
    compact, count = Budget(Count(), strategy, 3800, 1).prepare(body, event)
    clipped = compact["messages"][3]["content"]
    assert all(word in clipped for word in ("HEAD", "TAIL", "AssertionError", "[truncated]"))
    assert count <= 3800
    assert events[0][1]["message_types"] == ["tool"]
    assert len(original[3]["content"]) > 2400
    events.clear()
    compact, count = Budget(Count(), strategy, 1000, 1).prepare(body, event)
    assert count <= 1000
    assert compact["messages"][:2] == original[:2] and compact["messages"][-2:] == original[-2:]
    assert [e["message_types"] for k, e in events if k == "compression"] == [["tool"], ["assistant", "tool"]]
    assert all(e["before_tokens"] > e["after_tokens"] for k, e in events if k == "compression")
    with pytest.raises(ContextLimit):
        Budget(Count(), strategy, 10, 1).prepare(body, event)
    assert Budget(Count(), "none", 10, 1).prepare(body, event)[0] == body


def test_fallback_counts_tools_offline(monkeypatch):
    import tiktoken
    class Encoding:
        name = "fixture"
        encode_ordinary = list
    monkeypatch.setattr(tiktoken, "get_encoding", lambda _: Encoding())
    counter = Counter("unknown-offline-fixture")
    assert counter.source.startswith("approx:tiktoken:")
    assert counter(dict(messages=[], tools=["schema"])) > counter(dict(messages=[], tools=[]))


def test_journal_recovers_torn_and_corrupt_lines(tmp_path):
    path = path_for(tmp_path, "test-1")
    with writer(path, new=True, secrets=("dummy-sensitive-value",)) as log:
        log.append(dict(event="session", text="dummy-sensitive-value"))
        with pytest.raises(BlockingIOError), writer(path, new=False):
            pass
    with path.open("ab") as f:
        f.write(b'\xff\n{"bad"')
    before = path.read_bytes()
    assert list(records(path)) == [{"event": "session", "text": "[redacted]"}]
    assert path.read_bytes() == before
    with writer(path, new=False) as log:
        log.append({"event": "checkpoint", "step": 2})
    assert session.restore_point(records(path))[1]["step"] == 2
    with pytest.raises(ValueError):
        path_for(tmp_path, "../bad")


def test_interrupted_append_preserves_json(tmp_path, monkeypatch):
    import os
    path = path_for(tmp_path, "partial")
    with writer(path, new=True) as log:
        log.append(dict(event="first"))
        write = os.write
        def interrupt(fd, data):
            write(fd, data[:2])
            raise KeyboardInterrupt
        monkeypatch.setattr(os, "write", interrupt)
        with pytest.raises(KeyboardInterrupt):
            log.append(dict(event="second"))
    assert json.loads(path.read_text()) == {"event": "first"}


def test_scripted_resume_through_normal_loop(tmp_path, monkeypatch):
    # Snapshot/restore the simulated filesystem just as the Docker backend does.
    snapshots = {}
    class Box:
        def __init__(self, image, base):
            self.name, self.base, self.text = "fixture", base, ""
        def start(self):
            pass
        def close(self):
            pass
        def execute(self, command):
            self.text = "before"
            return {}
        def file(self, op, path, **kwargs):
            if op == "replace":
                assert self.text == kwargs["old"]
                self.text = kwargs["new"]
            return dict(stdout=self.text, exit_code=0)
        def patch(self):
            return self.text
        def cli(self, args, **kwargs):
            if args[0] == "commit":
                snapshots[args[-1]] = self.text
            if args[0] == "run":
                self.text = snapshots[args[-3]]
            return SimpleNamespace(check_returncode=lambda: None)
        def exec_raw(self, args):
            return SimpleNamespace(check_returncode=lambda: None, stdout=b"")
    monkeypatch.setattr(session, "DockerSandbox", Box)
    monkeypatch.setattr(session, "Counter", lambda *a: Count())
    path = path_for(tmp_path, "sample")
    config = dict(session_id="sample", image="fixture", task=dict(instance_id="test",
                  problem_statement="edit", base_commit="base"), scripted=True, steps=4,
                  tokenizer=None, strategy="truncate", context_tokens=20000, keep_turns=1)
    save = session.Continuation.save
    def interrupt(self, step, messages):
        save(self, step, messages)
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(session.Continuation, "save", interrupt)
        with pytest.raises(KeyboardInterrupt):
            session.execute(path, config)
    assert session.execute(path) == dict(event="result", status="finish_tool", patch="after")
    before = path.read_bytes()
    assert session.execute(path)["status"] == "finish_tool"
    assert before == path.read_bytes()
    events = list(records(path))
    assert [r["step"] for r in events if r["event"] == "request"] == [1, 2, 3, 4]
    assert [r["settled_nanocny"] for r in events if r["event"] == "response"] == [0]*4


def test_resume_received_reply_without_http(tmp_path):
    from phase6_ledger import Phase6Ledger
    path = path_for(tmp_path, "paid")
    ledger = Phase6Ledger(tmp_path / "ledger.json", 10)
    prior = ledger.reserve(100, 32, "paid:1")
    usage = dict(prompt_tokens=20, completion_tokens=4, total_tokens=24,
                 prompt_cache_hit_tokens=10, prompt_cache_miss_tokens=10)
    pending = dict(sequence=prior["sequence"], body=dict(model="fixture", usage=usage), elapsed=0)
    with writer(path, new=True) as log:
        for _ in range(2):
            transport = session.Transport(log, dict(session_id="paid", scripted=False), None, ledger, 0, pending)
            assert transport.exchange({})["usage"] == usage
        assert len(ledger.read()["calls"]) == 1
        with pytest.raises(RuntimeError, match="Reconcile"):
            session.Transport(log, dict(session_id="paid", scripted=False), None, ledger, 0, None).exchange({})


def test_native_counts_template_with_tools(monkeypatch):
    import sys
    class Native:
        chat_template = "{{ tools }}"
        def get_chat_template(self, tools):
            return self.chat_template
        def apply_chat_template(self, messages, tools, **kwargs):
            assert tools == ["fixture"]
            assert messages[-2]["tool_calls"][0]["function"]["arguments"] == {}
            return [1, 2, 3]
    fake = SimpleNamespace(from_pretrained=lambda *a, **kw: Native())
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoTokenizer=fake))
    counter = Counter("fixture")
    assert counter(dict(messages=messages()[-2:], tools=["fixture"])) == 3
    assert counter.source == "model_chat_template:fixture"


def test_tool_content_secret_redaction(tmp_path):
    path = path_for(tmp_path, "privacy")
    with writer(path, new=True, secrets=("synthetic-sensitive",)) as log:
        log.append(dict(event="tool", raw="Bearer demo-fixture-000", nested={
            "API_KEY": "nested-fixture", "stdout": "API_KEY=example-fixture",
            "message": "contains synthetic-sensitive"}))
    assert "fixture" not in path.read_text() and "synthetic-sensitive" not in path.read_text()


def test_localization_metrics_keep_unscorable_costs():
    from eval_context_memory import MATRIX, summarize
    assert set(MATRIX) == {(n, s) for n in (16384, 32768) for s in ("none", "truncate", "summarize")}
    rows = [
        dict(acc_at_5=1, steps=4, tokens=400, settled_nanocny=200, compressions=1, status="completed"),
        dict(acc_at_5=0, steps=2, tokens=100, settled_nanocny=100, compressions=0, status="context_limit"),
        dict(acc_at_5=None, steps=3, tokens=100, settled_nanocny=300, compressions=0, status="completed"),
    ]
    assert summarize(rows) == dict(cases=3, scored=2, file_acc_at_5=.5, mean_steps=3, mean_tokens=200,
                                   total_cny=600/1e9, mean_cny=(600/1e9)/3,
                                   statuses={"completed": 2, "context_limit": 1}, compressed_cases=1)


def test_uncompressed_locator_stops_before_dispatch(tmp_path):
    from eval_context_memory import LocatorTransport
    with writer(path_for(tmp_path, "limit"), new=True) as log:
        wire = SimpleNamespace(records=[], log=log)
        transport = LocatorTransport(wire, Budget(Count(), "none", 10, 1))
        with pytest.raises(ContextLimit):
            transport.exchange(dict(messages=messages(), tools=[]))
        assert transport.context_stop and not transport.records


def test_localization_resume_uses_recorded_reply_once(tmp_path):
    from copy import deepcopy
    from eval_context_memory import LocatorTransport
    from phase6_ledger import Phase6Ledger

    ledger = Phase6Ledger(tmp_path / "ledger.json", 15)
    body = dict(messages=messages(), tools=[])
    call = ledger.reserve(100, 32, "case:1")
    usage = dict(prompt_tokens=20, completion_tokens=4, total_tokens=24,
                 prompt_cache_hit_tokens=10, prompt_cache_miss_tokens=10)
    raw = dict(model="fixture", usage=usage)
    original = ledger.settle(call["sequence"], raw, 1)
    reply = dict(sequence=call["sequence"], body=raw, elapsed=1)
    with writer(path_for(tmp_path, "replay"), new=True) as log:
        def replay():
            wire = session.Transport(log, dict(session_id="case", scripted=False), None, ledger, 0, None)
            return LocatorTransport(wire, Budget(Count(), "none", 16384, 1), {1: reply}, {1: body})

        transport = replay()
        assert transport.exchange(body) == raw
        assert transport.records == [original]
        changed = deepcopy(body)
        changed["messages"][1]["content"] = "changed task"
        with pytest.raises(RuntimeError, match="different model request"):
            replay().exchange(changed)
        assert len(ledger.read()["calls"]) == 1
