"""Save the pre-resume billing evidence, verify replay, seal prediction, then score."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from eval_context_memory import LOCBENCH, LOC_GOLD, SCORER
from locagent_e2e.common import write_json
from locbench_continuation import memory_digest
from phase6_repair import verified_bytes
from session_store import records


def require(condition, message):
    if not condition:
        raise ValueError(message)


def interrupted_page(path, out, boundary):
    from session_viewer import generate
    prefix = path.read_bytes()[:boundary["journal_bytes"]]
    require(sha256(prefix).hexdigest() == boundary["prefix_sha256"], "Interrupted prefix mismatch")
    with TemporaryDirectory() as tmp:
        source = Path(tmp)
        (source/path.name).write_bytes(prefix)
        generate(source, source, out/"interrupted.html")


def verify(directory, sid, phase):
    path = directory / (sid+".jsonl")
    rows = list(records(path))
    out = directory / sid
    out.mkdir(exist_ok=True)
    account = json.loads(path.with_suffix(".ledger.json").read_bytes())
    calls = account["calls"]
    header = rows[0]
    require(header["session_id"] == sid and header["strategy"] == "memory" and header["context_tokens"] == 8192,
            "Unexpected session configuration")
    require(account["limit_microcny"] == 500000 and all(c["status"] == "received" for c in calls), "Ledger not reconciled")
    paid = sum(c["settled_nanocny"] for c in calls)
    require(paid <= 500000000 and not account["stopped"], "Ledger limit or stop")
    dispatches = [r for r in rows if r["event"] == "provider_dispatch"]
    replies = [r for r in rows if r["event"] == "provider_reply"]
    ids = [c["response_id"] for c in calls]
    require(all(ids) and len(set(ids)) == len(calls) == len(dispatches) == len(replies), "Paid request count mismatch")
    for step,(c,d,r) in enumerate(zip(calls,dispatches,replies),1):
        require(c["context"] == f"{sid}:{step}" and d["step"] == r["step"] == step and
                c["sequence"] == d["sequence"] == r["sequence"] and r["body"]["id"] == c["response_id"],
                "Sequence or provider receipt mismatch")
    stop = next(r for r in rows if r["event"] == "interrupted")
    step = stop["step"]
    cp = next(r for r in rows if r["event"]=="checkpoint" and r["step"]==step)
    digest = cp["memory_sha256"]
    require(digest and digest==memory_digest(cp["prepared_request"])==stop["memory_sha256"], "Lost memory snapshot")
    changes = [r for r in rows if r["event"]=="compression" and r["step"]==step]
    require(changes and all("original_messages" in r and "replacement_messages" in r for r in changes),
            "Missing per-event compression originals")
    if phase=="before":
        require(rows[-1]==stop and len(calls)==step, "Not at the interruption boundary")
        write_json(out/"before.json",dict(step=step, memory_sha256=digest, calls=calls, dispatches=dispatches,
                                         prefix_sha256=sha256(path.read_bytes()).hexdigest(),
                                         journal_bytes=path.stat().st_size))
        print(f"SIGINT confirmed at step {step}; {len(calls)} settled receipts saved.")
        return
    before = json.loads((out/"before.json").read_bytes())
    interrupted_page(path, out, before)
    require(calls[:step]==before["calls"] and dispatches[:step]==before["dispatches"] and
            sha256(path.read_bytes()[:before["journal_bytes"]]).hexdigest()==before["prefix_sha256"],
            "Pre-interruption evidence changed")
    post = rows[rows.index(stop)+1:]
    resume = next(r for r in post if r["event"]=="resume")
    reuse = next(r for r in post if r["event"]=="provider_reuse")
    require(resume["prepared_step"]==reuse["step"]==step and resume["memory_sha256"]==before["memory_sha256"] and
            reuse["response_id"]==ids[step-1] and reuse["sequence"]==calls[step-1]["sequence"],
            "Resume did not reuse the checkpoint and receipt")
    require(all(r["step"]>step for r in post if r["event"]=="provider_dispatch"), "Duplicate paid dispatch")
    replay = list(records(out/"replay.jsonl"))
    require(replay==rows, "Read-only replay differs from journal")
    result = rows[-1]
    require(result["event"]=="result" and result["status"]=="completed" and result["steps"]==len(calls)
            and result["settled_nanocny"]==paid, "No reconciled final prediction")
    prediction = dict(instance_id=header["instance_id"],files=result["files"])
    target = out/"prediction.json"
    write_json(target,prediction)
    seal = sha256(target.read_bytes()).hexdigest()
    (out/"prediction.sha256").write_text(seal+"\n")
    frozen = json.loads(verified_bytes(target,seal))
    gold = json.loads(verified_bytes(LOCBENCH/"scoring-only/gold.json",LOC_GOLD))[frozen["instance_id"]]["files"]
    sys.path.insert(0,str(SCORER))
    from methods import metrics
    score = metrics(frozen["files"], gold, (5,))
    require(score is not None, "Unscorable final prediction")
    note = next(m for m in cp["prepared_request"]["messages"] if m.get("name")=="working_memory")
    entries = json.loads(note["content"])["working_memory"]
    following = next((r for r in post if r["event"] == "checkpoint" and r["step"] == step+1), None)
    carried = None
    if following:
        next_note = next((m for m in following["prepared_request"]["messages"]
                          if m.get("name") == "working_memory"), None)
        next_entries = json.loads(next_note["content"])["working_memory"] if next_note else []
        carried = sum(entry in next_entries for entry in entries)
    report = dict(session_id=sid, instance_id=frozen["instance_id"], interrupted_step=step, signal=stop["signal"],
                  before_requests=step, new_requests_after_resume=len(calls)-step,
                  settled_requests=len(calls), duplicate_dispatches=0, reused_receipt_id=reuse["response_id"],
                  memory_sha256=digest, memory_items=len(entries), next_round_carried_items=carried,
                  compression_events_at_interrupt=len(changes), before_tokens=changes[0]["before_tokens"],
                  prepared_tokens=cp["input_tokens"], confirmed_nanocny=paid, replay_events=len(rows),
                  prediction_sha256=seal, predicted_files=frozen["files"], file_acc_at_5=score[5]["acc"],
                  receipt_ids=ids)
    write_json(out/"verification.json",report)
    print(f"Verified {len(calls)} unique paid requests, replay of {len(rows)} events, "
          f"Acc@5={score[5]['acc']}, CNY {paid/1e9:.9f}.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase",choices=["before","after"])
    parser.add_argument("runs",type=Path)
    parser.add_argument("sid")
    args=parser.parse_args()
    verify(args.runs,args.sid,args.phase)
