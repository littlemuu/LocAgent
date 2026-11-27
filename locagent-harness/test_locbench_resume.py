import json

import pytest

from context_budget import Budget
from locbench_continuation import LocatorCheckpoint, memory_digest
from locbench_multistep import run_case
from phase6_ledger import Phase6Ledger
from readonly_agent.core import Snapshot
from session import Transport
from session_store import records, writer
from session_viewer import parse_session


def test_reuse_validates_id_and_never_posts_unconfirmed_charge(tmp_path):
    ledger = Phase6Ledger(tmp_path/"ledger.json", 0.5, bound_by_request_bytes=True)
    call = ledger.reserve(100, 2048, "demo:1")
    with writer(tmp_path/"journal", new=True) as log:
        def wire(reply):
            return Transport(log, dict(mode="locbench", session_id="demo", scripted=False), None, ledger, 0, reply)
        with pytest.raises(RuntimeError, match="Missing confirmed reply"):
            wire(None).exchange({})
        usage = dict(prompt_tokens=2, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=2,
                     completion_tokens=1, total_tokens=3)
        raw = dict(id="provider-id", usage=usage, model="fixture")
        ledger.settle(call["sequence"], raw, 1)
        pending = dict(body=raw, sequence=1, elapsed=1)
        with pytest.raises(ValueError, match="ledger_reply_id_mismatch"):
            wire(dict(pending, body=dict(raw, id="different"))).exchange({})
        assert wire(pending).exchange({}) == raw
    assert [r["event"] for r in records(tmp_path/"journal")]==["provider_reuse"]
    assert len(ledger.read()["calls"])==1


def test_prepared_request_and_issued_cursor_survive_restart(tmp_path):
    (tmp_path/"main.py").write_text("line of source\n"*2000)
    snapshot = Snapshot(tmp_path, ["main.py"])
    first = {"name":"read_file","arguments":json.dumps({"path":"main.py"})}
    class Count:
        source = "fixture"
        def __call__(self, body):
            return 400
    budget = Budget(Count(),"memory",8192,3)
    class Boundary(LocatorCheckpoint):
        def after_response(self, step, trigger, receipt):
            if step == 2:
                raise KeyboardInterrupt
    class Wire:
        def __init__(self, log, step):
            self.log, self.pending, self.step = log, None, step
            self.records = [dict(usage=dict(prompt_tokens=10,total_tokens=11),settled_nanocny=1)]*step
        def exchange(self, request):
            self.step += 1
            if self.step == 1:
                fn = first
            elif self.step == 2:
                cursor = json.loads(request["messages"][-2]["content"])["next_cursor"]
                assert cursor
                if self.pending:
                    assert request == stored["prepared_request"]
                fn = dict(name="read_file", arguments=json.dumps({"path":"main.py","cursor":cursor}))
            else:
                packet = json.loads(request["messages"][-2]["content"])
                assert packet["start_line"] > 1 and "error" not in packet
                fn = dict(name="finish", arguments=json.dumps({"message": dict(files=["main.py"],entities=[],answer="ok")}))
            self.records.append(dict(usage=dict(prompt_tokens=10,total_tokens=11),settled_nanocny=1))
            return {"choices":[dict(finish_reason="tool_calls", message=dict(role="assistant", tool_calls=[
                dict(type="function",id=f"call-{self.step}",function=fn)]))]}
    path = tmp_path/"cursor.jsonl"
    with writer(path, new=True) as log:
        with pytest.raises(KeyboardInterrupt):
            run_case("locate",snapshot,None,Wire(log,0),budget,continuation=Boundary(log,None,False))
    stored = [r for r in records(path) if r["event"]=="checkpoint"][-1]
    assert stored["step"] == 2 and stored["issued"]
    with writer(path, new=False) as log:
        wire = Wire(log,1)
        wire.pending = True
        outcome = run_case("locate",snapshot,None,wire,budget,continuation=LocatorCheckpoint(log,stored,False))
    assert outcome["status"]=="completed" and outcome["steps"]==3


def test_viewer_preserves_compression_when_resuming_prepared_round(tmp_path):
    path = tmp_path/"example.jsonl"
    request = {"messages":[{"role":"user","name":"working_memory","content":
                           json.dumps({"working_memory":[{"kind":"candidate_file","value":"main.py"}]})}]}
    with writer(path,new=True) as log:
        for row in [dict(event="session",mode="locbench",example=True), dict(event="compression",step=1,
                    before_tokens=9500,after_tokens=6000,original_messages=["old"],replacement_messages=["short"]),
                    dict(event="request",step=1,body=request),dict(event="interrupted",step=1,signal="SIGINT"),
                    dict(event="resume",prepared_step=1,memory_sha256=memory_digest(request)),
                    dict(event="provider_reuse",step=1,response_id="test-receipt")]:
            log.append(row)
    turn = parse_session(path)["rounds"][0]
    assert turn["resumed"] and turn["interruption"]=="SIGINT" and turn["reused_receipt"]=="test-receipt"
    assert turn["changes"][0]["original"]==["old"] and turn["memory"][0]["value"]=="main.py"
