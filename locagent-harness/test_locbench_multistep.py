import json
from types import SimpleNamespace

import pytest

from context_budget import Budget
from eval_locbench_multistep import paired, selected
from locbench_multistep import INPUT, LIMITS, run_case
from phase6_ledger import Phase6Ledger
from readonly_agent.core import Snapshot
from session_store import records, writer
from working_memory import tool_items


class Count:
    source = "fixture"
    def __init__(self, value):
        self.value = value

    def __call__(self, body):
        return self.value


class Wire:
    def __init__(self, log, calls_per_step=1, early=False):
        self.log, self.calls_per_step, self.early = log, calls_per_step, early
        self.records, self.requests = [], []

    def exchange(self, body):
        self.requests.append(body)
        closing = self.early or len(body["tools"]) == 1
        step = len(self.requests)
        args = {"message": {"files": ["main.py"], "entities": [], "answer": "located"}} if closing else {"path":"main.py"}
        batch = [{"type":"function", "id":f"{step}-{i}", "function":{
            "name": "finish" if closing else "read_file", "arguments":json.dumps(args)}}
                 for i in range(1 if closing else self.calls_per_step)]
        self.records.append(dict(usage={"total_tokens":42,"prompt_tokens":40},settled_nanocny=2))
        return {"choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","tool_calls":batch}}]}


def simulate(tmp_path, *, n=INPUT, arm="none", batch=1, early=False):
    (tmp_path/"main.py").write_text("变量 = 123\n"*1200)
    snapshot = Snapshot(tmp_path, ["main.py"])
    path = tmp_path/"trajectory.jsonl"
    with writer(path, new=True) as log:
        wire = Wire(log, batch, early)
        result = run_case("locate", snapshot, None, wire, Budget(Count(n), arm, INPUT, 3))
    return result, wire.requests, list(records(path))


def test_multistep_entry_closes_twelfth_request_and_enforces_output(tmp_path):
    row, requests, log = simulate(tmp_path)
    assert len(requests) == row["steps"] == 12
    assert all(r["max_tokens"] == 2048 for r in requests)
    assert len(requests[-2]["tools"]) == 5 and requests[-1]["tool_choice"]["function"]["name"] == "finish"
    assert row["files"] == ["main.py"] and row["status"] == "completed"
    pages = [r["bytes"] for r in log if r["event"]=="tool_result"]
    assert max(pages) <= 4096 and sum(pages) == row["evidence_bytes"] > 14336


def test_multistep_batched_utf8_evidence_and_early_closure(tmp_path):
    row, requests, log = simulate(tmp_path, batch=8)
    pages = [r for r in log if r["event"]=="tool_result"]
    assert row["evidence_bytes"] == sum(len(r["message"]["content"].encode()) for r in pages)
    assert (96*1024)-64 <= row["evidence_bytes"] <= 96*1024
    assert all(r["bytes"] <= 4096 for r in pages)
    assert len(requests)<12 and requests[-1]["tool_choice"]["function"]["name"]=="finish"


@pytest.mark.parametrize("arm", ["none", "truncate", "memory"])
def test_hard_preflight_with_no_dispatch(tmp_path, arm):
    row, requests, _ = simulate(tmp_path, n=8193, arm=arm)
    assert row["status"] == "context_limit" and row["steps"] == 0 and requests == []


def test_natural_finish_at_exact_limit(tmp_path):
    row, requests, _ = simulate(tmp_path, early=True)
    assert len(requests) == 1 and row["steps"]==1 and row["tokens"]==42


def test_cohort_and_paired_common_denominator():
    assert len(selected())==20
    rows = [dict(instance_id=i,strategy=a,acc_at_5=x) for i, scores in
            enumerate([(1,0,1),(0,1,1),(1,1,0),(1,None,1)]) for a,x in zip(("none","truncate","memory"),scores)]
    assert paired(rows)=={"none":dict(better=1,worse=1,unchanged=2,paired=4),
                          "truncate":dict(better=1,worse=1,unchanged=1,paired=3)}


def test_paged_tool_paths_are_eligible_for_memory():
    for name, text in [("search_text","src/x.py:1: found"),("locagent_retrieve","path=src/x.py; lines=1-4; rest")]:
        items = tool_items({"name":name,"arguments":"{}"}, json.dumps({"text":text,"next_offset":None}))
        assert list(items)==[("candidate_file","src/x.py")]


def test_shared_ledger_refuses_unfunded_dispatch(tmp_path):
    from locagent_e2e.ledger import BudgetStop
    ledger = Phase6Ledger(tmp_path/"ledger.json", .001, bound_by_request_bytes=True)
    with pytest.raises(BudgetStop):
        ledger.reserve(1200,2048,"first")
    assert ledger.read()["stopped"]=="shared_cny_limit" and not ledger.read()["calls"]


def test_batch_stops_on_paid_failure_and_seals_before_scoring(tmp_path, monkeypatch):
    from hashlib import sha256
    from unittest.mock import Mock
    import dotenv
    import eval_locbench_multistep as batch

    credentials = tmp_path/"credential-file"
    credentials.touch(mode=0o600)
    (tmp_path/"main.py").write_text("pass\n")
    task = SimpleNamespace(ident="fixture", source=tmp_path, issue="locate", hashes={
        "main.py":sha256(b"pass\n").hexdigest()})
    out = tmp_path/"run"
    monkeypatch.setattr(batch,"selected",lambda:[task])
    monkeypatch.setattr(batch,"FlashCounter",lambda _:Count(20))
    monkeypatch.setattr(batch,"CurrentRetriever",lambda _:None)
    monkeypatch.setattr(dotenv,"dotenv_values",lambda *a,**kw:{"DEEPSEEK_API_KEY":"fixture"})
    monkeypatch.setattr(batch.sys,"argv",["entry","--output",str(out),"--credentials",str(credentials),"--limit-cny","6"])
    first = dict(status="context_limit", files=[], steps=0,tokens=0,settled_nanocny=0,
                 compression_rounds=0,working_memory_rounds=0,evidence_bytes=0)
    run = Mock(side_effect=[first, RuntimeError("Provider returned HTTP 503")])
    monkeypatch.setattr(batch,"run_case",run)
    verified = batch.verified_bytes
    def verify(path, checksum):
        if path.name == "gold.json":
            sealed = (out/"predictions.json").read_bytes()
            assert (out/"predictions.sha256").read_text().strip() == sha256(sealed).hexdigest()
            assert json.loads(sealed)[0]["strategy"]=="none"
            return b'{"fixture":{"files":["main.py"]}}'
        return verified(path,checksum)
    monkeypatch.setattr(batch,"verified_bytes",verify)
    with pytest.raises(SystemExit) as exc:
        batch.main()
    assert exc.value.code==2 and run.call_count==2
    assert (out/"fixture"/"none"/"prediction.json").is_file()
    assert not (out/"fixture"/"memory").exists()
    summary=json.loads((out/"summary.json").read_bytes())
    assert summary["cases"]==1 and summary["groups"]["none"]["context_stops"]==1
    assert summary["groups"]["truncate"]["acc_at_5"] is None and summary["paired"]["none"]["paired"]==0
    assert summary["stop"]["reason"]=="Provider returned HTTP 503"
