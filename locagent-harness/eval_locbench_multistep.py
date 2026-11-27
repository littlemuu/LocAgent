"""Run and seal the fixed, paired Loc-Bench 20 before opening scorer-only labels."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import mean
import sys

from bindings import CONFIG
from context_budget import Budget
from eval_context_memory import LOCBENCH, LOC_GOLD, LOC_IDS, LOC_PUBLIC, ROOT, SCORER, Task
from locagent_e2e.baseline import CurrentRetriever
from locagent_e2e.common import write_json
from locbench_multistep import ARMS, FlashCounter, INPUT, LIMITS, TOKENIZER, run_case
from phase6_ledger import NANO, Phase6Ledger, confirmed_cost
from phase6_repair import verified_bytes
from readonly_agent.core import Snapshot
from scope import check_credentials
from session import Transport
from session_store import writer

COHORT = "ee86d3b3c66bc03ed0439dfdc035cf01c6fb11738c5a3010c0b5183619eddaa8"


def selected():
    ids = verified_bytes(LOCBENCH / "selected-ids.txt", LOC_IDS).decode().splitlines()
    ids = sorted(ids, key=lambda ident: sha256(("context-replay-v1/"+ident).encode()).digest())[:20]
    if sha256(("".join(i+"\n" for i in ids)).encode()).hexdigest() != COHORT:
        raise ValueError("cohort_hash_mismatch")
    public = {r["instance_id"]: r for r in json.loads(verified_bytes(LOCBENCH / "public/tasks.json", LOC_PUBLIC))}
    return [Task("locbench", i, public[i]["problem_statement"], ROOT/public[i]["source_root"],
                 public[i]["files"]) for i in ids]


def paired(rows):
    by_arm = {arm: {r["instance_id"]: r["acc_at_5"] for r in rows if r["strategy"] == arm
                    and r["acc_at_5"] is not None} for arm in ARMS}
    pairs = {}
    for arm in ("none", "truncate"):
        delta = Counter(by_arm["memory"][i]-by_arm[arm][i] for i in by_arm["memory"].keys() & by_arm[arm].keys())
        pairs[arm] = dict(better=delta[1], worse=delta[-1], unchanged=delta[0], paired=sum(delta.values()))
    return pairs


def seal_and_score(output, tasks, rows, stop, ledger):
    from dataclasses import asdict
    pred = output/"predictions.json"
    write_json(pred, rows)
    digest = sha256(pred.read_bytes()).hexdigest()
    (output/"predictions.sha256").write_text(digest+"\n")
    rows = json.loads(verified_bytes(pred, digest))
    expected = {(t.ident, a) for t in tasks for a in ARMS}
    actual = {(r["instance_id"], r["strategy"]) for r in rows}
    if len(actual) != len(rows) or not actual <= expected or (not stop and actual != expected):
        raise ValueError("prediction_matrix_mismatch")
    sys.path.insert(0, str(SCORER))
    from methods import metrics
    gold = json.loads(verified_bytes(LOCBENCH/"scoring-only/gold.json", LOC_GOLD))
    for r in rows:
        scores = metrics(r["files"], gold[r["instance_id"]]["files"], (5,))
        r["acc_at_5"] = scores[5]["acc"] if scores else None
    groups = {}
    for arm in ARMS:
        group = [r for r in rows if r["strategy"] == arm]
        scores = [r["acc_at_5"] for r in group if r["acc_at_5"] is not None]
        groups[arm] = dict(cases=len(group), hits=sum(scores), scored=len(scores),
                           acc_at_5=mean(scores) if scores else None,
                           mean_steps=mean(r["steps"] for r in group) if group else None,
                           mean_tokens=mean(r["tokens"] for r in group) if group else None,
                           settled_nanocny=sum(r["settled_nanocny"] for r in group),
                           compressed_cases=sum(r["compression_rounds"]>0 for r in group),
                           compressed_rounds=sum(r["compression_rounds"] for r in group),
                           context_stops=sum(r["status"]=="context_limit" for r in group),
                           memory_rounds=sum(r["working_memory_rounds"] for r in group))
    calls = ledger["calls"]
    paid = [c for c in calls if c["status"]=="received"]
    result = dict(cohort_sha256=COHORT, predictions_sha256=digest, cases=len(rows), stop=stop,
                  limits=asdict(LIMITS), input_ceiling=INPUT, keep_turns=3,
                  settled_requests=len(paid), pending_requests=len(calls)-len(paid),
                  settled_nanocny=confirmed_cost(ledger), max_provider_input=max(
                      (c["usage"]["prompt_tokens"] for c in paid), default=None),
                  groups=groups, paired=paired(rows))
    write_json(output/"per-case.json", rows)
    write_json(output/"summary.json", result)
    return result


def main():
    from dotenv import dotenv_values
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--credentials", type=Path, required=True)
    p.add_argument("--limit-cny", type=float, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--tokenizer", type=Path, default=TOKENIZER)
    args = p.parse_args()
    if not math.isfinite(args.limit_cny) or not 0 < args.limit_cny <= 6:
        p.error("limit outside authorized interval")
    check_credentials(args.credentials)
    key = dotenv_values(args.credentials, interpolate=False).get("DEEPSEEK_API_KEY")
    if not key or any(c.isspace() for c in key):
        raise ValueError("invalid credential configuration")
    tasks, counter = selected(), FlashCounter(args.tokenizer)
    args.output.mkdir(exist_ok=False, parents=True)
    ledger = Phase6Ledger(args.output/"ledger.json", args.limit_cny, bound_by_request_bytes=True)
    rows, stop = [], None
    for index, task in enumerate(tasks):
        snapshot = Snapshot(task.source, list(task.hashes))
        if dict(snapshot.hashes) != task.hashes:
            raise ValueError("source_hash_mismatch")
        snapshot.e2e_source_root = task.source
        retriever = CurrentRetriever(snapshot)
        shift = index % len(ARMS)
        for arm in ARMS[shift:]+ARMS[:shift]:
            case = args.output/task.ident/arm
            with writer(case/"session.jsonl", new=True, secrets=(key,)) as log:
                wire = Transport(log, dict(scripted=False, session_id=f"{task.ident}:{arm}"), key, ledger, 0, None)
                try:
                    row = run_case(task.issue, snapshot, retriever, wire, Budget(counter, arm, INPUT, 3))
                except (Exception, KeyboardInterrupt) as exc:
                    reason = type(exc).__name__
                    # Persist an allowlisted category; never serialize provider text/credentials.
                    if str(exc).startswith("Provider returned HTTP ") and str(exc).rsplit(" ",1)[-1].isdigit():
                        reason = str(exc)
                    ledger.stop(reason)
                    stop = dict(instance_id=task.ident, strategy=arm, reason=ledger.read()["stopped"])
                    log.append(dict(event="batch_stop", **stop))
                    write_json(args.output/"stop.json", stop)
                    break
                row.update(instance_id=task.ident, strategy=arm)
                log.append(dict(event="result", **row))
                write_json(case/"prediction.json", row)
                rows.append(row)
                print(f"{len(rows)}/60 {task.ident} {arm} {row['status']} {confirmed_cost(ledger.read())/NANO:.6f} CNY",flush=True)
        if stop:
            break
    result = seal_and_score(args.output, tasks, rows, stop, ledger.read())
    from report_locbench_multistep import render
    (args.output/"report.md").write_text(render(args.output))
    print(f"Sealed {result['cases']} predictions; settled {result['settled_requests']} requests.")
    if stop:
        sys.exit(2)


if __name__ == "__main__":
    main()
