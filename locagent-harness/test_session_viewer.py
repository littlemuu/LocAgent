import json
from pathlib import Path

import pytest

from session_viewer import generate, load_replay, parse_session, memory_diff
from viewer_redact import clean


@pytest.fixture
def example(tmp_path):
    note = lambda values: json.dumps({"working_memory": values})
    item = lambda kind, value: {"kind": kind, "value": value}
    first = [item("candidate_file", "src/a.py"), item("diagnostic", "ValueError: first"),
             item("traceback", "old stack")]
    later = [first[0], item("candidate_file", "src/b.py"), item("traceback", "new stack")]
    secret = "synthetic" + "-credential"
    unsafe = '<img src=x onerror=alert(1)>'
    def request(step, entries):
        return dict(event="request",step=step,body={"messages":[{"role":"system","content":"s"},
                    {"role":"user","content":"demo"},{"role":"user","name":"working_memory","content":note(entries)}]})
    def response(step):
        return dict(event="response",step=step,usage={"total_tokens":120,"prompt_tokens":90},
                    settled_nanocny=12,body={"choices":[{"message":{"tool_calls":[
                       {"id":"old","function":{"name":"read","arguments":"{}"}}]}}]})
    rows = [dict(event="session",example=True,session_id="example",strategy="memory",context_tokens=128),
            dict(event="compression",step=1,before_tokens=290,after_tokens=100,message_types=["tool"],
                 original_messages=[{"role":"tool","content":unsafe+"\npassword="+secret}],
                 replacement_messages=[{"role":"tool","content":"[truncated]"}]),
            dict(event="token_count",step=1,input_tokens=100,budget=128), request(1,first),response(1),
            dict(event="tool",step=1,name="read",arguments="{}",result={"path":"src/a.py"}),
            dict(event="checkpoint",step=1,messages=[]),
            dict(event="token_count",step=2,input_tokens=110,budget=128),request(2,later),response(2)]
    path=tmp_path/"example.jsonl"
    def append(data):
        with path.open("a") as f:
            f.writelines(json.dumps(row)+"\n" for row in data)
    append(rows)
    return path,append,[dict(event="resume",checkpoint_step=1),dict(event="config",step=0),
                        dict(event="token_count",step=2,input_tokens=110,budget=128),
                        request(2,later),response(2),dict(event="result",status="finish_tool")]


def test_interrupted_then_resumed_same_round(example):
    path,append,rest=example
    assert parse_session(path)["status"]=="中断"
    with path.open("a") as f:
        f.write('{"torn":\n')
    append(rest)
    data=parse_session(path)
    assert data["example"] and data["status"]=="完成" and data["budget"]==128
    assert len(data["rounds"])==2 and data["tokens"]==240 and data["cost"]==24
    first, last = data["rounds"]
    assert (first["before"],first["input"],first["actual"])==(290,100,90)
    assert first["changes"][0]["original"][0]["content"].endswith("password=[redacted]")
    assert first["tools"][0]["name"]=="read" and "src/a.py" in first["tools"][0]["result"]
    assert last["attempts"]==2 and last["resumed"]
    assert [x["value"] for x in last["diff"]["added"]]==["src/b.py"]
    assert [x["value"] for x in last["diff"]["removed"]]==["ValueError: first"]
    assert last["diff"]["modified"][0]["old"]["value"]=="old stack"
    assert last["diff"]["modified"][0]["new"]["value"]=="new stack"
    assert "new stack" in last["memory_text"]


def test_static_html_masks_secrets_and_escapes_markup(example,tmp_path):
    path,_,_=example
    dest=tmp_path/"viewer.html"
    generate(path.parent,tmp_path/"no-replay",dest)
    page=dest.read_text()
    assert "synthetic-credential" not in page and '<img src=x onerror' not in page
    assert r'\u003cimg src=x' in page and "connect-src 'none'" in page
    assert clean('{"credential":"example value"}')=='{"credential": "[redacted]"}'


def test_missing_receipt_and_old_compression_do_not_invent_data(tmp_path):
    path=tmp_path/"old.jsonl"
    rows=[dict(event="session",strategy="memory",context_tokens=8192),
          dict(event="compression",step=1,before_tokens=10000,after_tokens=9000,message_types=["tool"]),
          dict(event="token_count",step=1,input_tokens=9000,budget=8192),
          dict(event="result",status="context_limit")]
    path.write_text("".join(json.dumps(r)+"\n" for r in rows))
    s=parse_session(path)
    assert s["status"]=="超预算停机" and s["tokens"] is None and s["cost"] is None
    assert s["rounds"][0]["memory"] is None and s["rounds"][0]["changes"][0]["original"] is None
    assert not memory_diff([dict(kind="candidate_file", value="a")],[dict(kind="candidate_file", value="b")])["modified"]


def test_replay_evidence_requires_same_trajectory_digest(tmp_path):
    case=dict(instance_id="demo",trajectory_sha256="a",rounds=1,variants=[])
    (tmp_path/"per-case.json").write_text(json.dumps([case]))
    detail=dict(instance_id="demo",trajectory_sha256="b",anchors=["old"],rounds=[{}])
    side=tmp_path/"round-evidence.json"
    def save():
        side.write_text(json.dumps(dict(kinds=["gold_path","patch_filename","error_line"],cases=[detail])))
    save()
    assert load_replay(tmp_path)[0]["rounds"]==[]
    detail["trajectory_sha256"]="a"
    save()
    assert load_replay(tmp_path)[0]["anchors"]==["old"]


def test_logging_originals_and_snapshot_does_not_change_candidate():
    from context_budget import Budget, packed
    class Count:
        source = "fixture"
        def __call__(self, body):
            return len(packed(body))
    payload = {"messages": [{"role":r, "content":c} for r,c in (
        ("system","rules"),("user","task"),("assistant","x"*6000),
        ("tool","y"*4000+"\nTypeError: observed"),("assistant","recent"),("tool","ok"))], "tools":[]}
    budget = Budget(Count(),"memory",4096,1)
    reference = budget.preview(payload, lambda *_a,**_kw: None)
    events = []
    def event(kind, **fields):
        events.append((kind,fields))
    event.capture_changes = True
    result = budget.preview(payload,event)
    assert result == reference
    assert events[0][1]["original_messages"] == [payload["messages"][3]]
    assert events[-1][1]["working_memory"] == result[0]["messages"][2]["content"]
    assert "TypeError: observed" in events[-1][1]["working_memory"]
