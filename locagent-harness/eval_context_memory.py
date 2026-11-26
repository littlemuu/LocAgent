"""Local file localization on Verified holdout50 and the independent Loc-Bench 78."""
import argparse
from collections import Counter as StatusCounts
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from multiprocessing import get_context
from pathlib import Path
from statistics import mean
import sys

from bindings import CONFIG, HOME
from context_budget import Budget, ContextLimit, Counter
from locagent_e2e.common import write_json
from phase6_ledger import NANO, Phase6Ledger
from phase6_repair import HISTORY, HOLDOUT, IDS_SHA, PUBLIC_SHA, verified_bytes
from scope import check_credentials
from session import Transport
from session_store import records, safe, writer

ROOT = HOME.parent
LOCBENCH = ROOT / "locbench-task-independent-20261118"
SCORER = ROOT / "locbench-localization-preflight-20261118"
MATRIX = tuple((tokens, arm) for tokens in (16384, 32768) for arm in ("none", "truncate", "summarize"))
COHORTS = {"verified": 50, "locbench": 78}
LOC_IDS = "9322af34fc0416511b69428b5f01bf7fe08c0b915e7c94bb12ee95f3b256165c"
LOC_PUBLIC = "4b767358065ec9b385fb023c743bf8d18916ebded41c7bed4324b028adbd7018"
LOC_GOLD = "da852e402061cc027f6a612fe5a30c7a70bc2ed13deab4199660f49816167a2d"
SWE_PARQUET = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"


@dataclass
class Task:
    dataset: str
    ident: str
    issue: str
    source: Path
    hashes: dict


def public_tasks():
    tasks = []
    for dataset, ids_file, ids_hash, public, public_hash in (
        ("verified", HISTORY / "data/ids.txt", IDS_SHA, HOLDOUT / "public.json", PUBLIC_SHA),
        ("locbench", LOCBENCH / "selected-ids.txt", LOC_IDS, LOCBENCH / "public/tasks.json", LOC_PUBLIC),
    ):
        ids = verified_bytes(ids_file, ids_hash).decode().splitlines()
        rows = json.loads(verified_bytes(public, public_hash))
        if len(set(ids)) != COHORTS[dataset] or ids != [r["instance_id"] for r in rows]:
            raise ValueError(f"Unexpected {dataset} cohort")
        for ident, row in zip(ids, rows):
            if dataset == "verified":
                folder = HOLDOUT / "sources" / ident
                manifest = json.loads((folder / "source.json").read_bytes())
                if manifest["base_commit"] != row["base_commit"]:
                    raise ValueError(f"Source revision mismatch for {ident}")
                source, hashes = folder / "source", manifest["files"]
            else:
                source, hashes = ROOT / row["source_root"], row["files"]
            tasks.append(Task(dataset, ident, row["problem_statement"], source, hashes))
    return tasks


class LocatorTransport:
    """Apply the same input ceiling to every arm immediately before provider dispatch."""
    def __init__(self, wire, budget, replies=None, requests=None):
        self.wire, self.budget = wire, budget
        self.replies = replies or {}
        self.requests = requests or {}
        self.records = wire.records
        self.compressions = 0
        self.context_stop = False
        self.fatal = None

    def event(self, kind, **fields):
        self.compressions += kind == "compression"
        self.wire.log.append(dict(event=kind, step=len(self.records)+1, **fields))

    def exchange(self, body):
        try:
            body, size = self.budget.prepare(body, self.event)
            if size > self.budget.tokens:  # The no-compression arm must respect the same ceiling.
                raise ContextLimit("Uncompressed input exceeds budget")
            step = len(self.records) + 1
            if step in self.replies:
                if safe(body, self.wire.log.secrets) != self.requests[step]:
                    raise RuntimeError("Cannot replay a different model request")
                self.wire.pending = self.replies[step]
            self.event("request", body=body)
            reply = self.wire.exchange(body)
        except ContextLimit:
            self.context_stop = True
            raise
        except Exception as error:
            # The frozen SDK captures generate() errors. Surface transport/billing failures to the batch.
            self.fatal = type(error).__name__
            raise
        receipt = self.records[-1]
        self.wire.log.append(dict(event="response", step=len(self.records),
                                  usage=receipt["usage"], settled_nanocny=receipt["settled_nanocny"]))
        return reply


def run_task(job):
    from dotenv import dotenv_values
    from readonly_agent.core import Snapshot
    from locagent_e2e.agent import run
    from locagent_e2e.baseline import CurrentRetriever

    task, index, args = job
    key = dotenv_values(args.credentials, interpolate=False).get("DEEPSEEK_API_KEY")
    if not key or any(c.isspace() for c in key):
        raise ValueError("Invalid credential file")
    directory = args.output / task.dataset / task.ident
    def prediction(tokens, arm):
        return directory / str(tokens) / arm / "prediction.json"
    if all(prediction(n, a).is_file() for n, a in MATRIX):
        return [json.loads(prediction(n, a).read_bytes()) for n, a in MATRIX]
    snapshot = Snapshot(task.source, list(task.hashes))
    if dict(snapshot.hashes) != task.hashes:
        raise ValueError(f"Source hash mismatch for {task.ident}")
    snapshot.e2e_source_root = task.source
    retriever = CurrentRetriever(snapshot)
    ledger = Phase6Ledger(args.output / "ledger.json", args.limit_cny)
    counter = Counter(CONFIG["model"], args.tokenizer)
    results = []
    # Rotate the first condition across cases to spread cache warm-up across arms.
    shift = index % len(MATRIX)
    for tokens, arm in MATRIX[shift:] + MATRIX[:shift]:
        case = args.output / task.dataset / task.ident / str(tokens) / arm
        sid = f"{task.dataset}:{task.ident}:{tokens}:{arm}"
        dest = prediction(tokens, arm)
        if dest.is_file():
            results.append(json.loads(dest.read_bytes()))
            continue
        path = case / "session.jsonl"
        existing = list(records(path)) if path.exists() else []
        replies = {r["step"]: r for r in existing if r["event"] == "provider_reply"}
        requests = {r["step"]: r["body"] for r in existing if r["event"] == "request"}
        attempt = "locator" if not existing else f"locator-resume-{len(existing)}"
        with writer(path, new=not path.exists(), secrets=(key,)) as log:
            wire = Transport(log, dict(scripted=False, session_id=sid), key, ledger, 0, None)
            transport = LocatorTransport(wire, Budget(counter, arm, tokens, args.keep_turns), replies, requests)
            # Same read-only entry as the original Verified D and Loc-Bench B.
            outcome = run(issue=task.issue, output=case / attempt, transport=transport, locator=retriever)
            if transport.fatal or ledger.read()["stopped"]:
                raise RuntimeError(f"Stopped at {sid}: {transport.fatal or 'ledger stopped'}")
            status = "context_limit" if transport.context_stop else outcome["status"]
            if status == "failed" and not wire.records:
                raise RuntimeError(f"Locator failed before receiving a reply at {sid}; inspect the case output")
            row = dict(dataset=task.dataset, instance_id=task.ident, context_tokens=tokens, strategy=arm,
                       status=status, files=outcome["finished"]["files"] if status == "completed" else [],
                       steps=len(wire.records), tokens=sum(r["usage"]["total_tokens"] for r in wire.records),
                       settled_nanocny=sum(r["settled_nanocny"] for r in wire.records),
                       compressions=transport.compressions)
            write_json(case / "prediction.json", row)
            results.append(row)
    return results


def gold_files(tasks):
    import pyarrow.parquet as pq
    from labels import extract

    data = json.loads(verified_bytes(LOCBENCH / "scoring-only/gold.json", LOC_GOLD))
    targets = {("locbench", ident): row["files"] for ident, row in data.items()}
    sources = {t.ident: t.source for t in tasks if t.dataset == "verified"}
    parquet = HISTORY / "data/sealed-verified-test.parquet"
    verified_bytes(parquet, SWE_PARQUET)
    patches = pq.read_table(parquet, columns=["instance_id", "patch"],
                            filters=[("instance_id", "in", list(sources))])
    for row in patches.to_pylist():
        ident = row["instance_id"]
        try:
            files = extract(row["patch"], sources[ident])["files"]
        except ValueError as exc:
            if str(exc) != "patch_context_mismatch":
                raise
            files = []  # Same unavailable-label policy as holdout50/score_available.py.
        targets["verified", ident] = files
    if set(targets) != {(t.dataset, t.ident) for t in tasks}:
        raise ValueError("Scoring cohort mismatch")
    return targets


def summarize(rows):
    scores = [r["acc_at_5"] for r in rows if r["acc_at_5"] is not None]
    total = sum(r["settled_nanocny"] for r in rows) / NANO
    return dict(cases=len(rows), scored=len(scores), file_acc_at_5=mean(scores) if scores else None,
                mean_steps=mean(r["steps"] for r in rows), mean_tokens=mean(r["tokens"] for r in rows),
                total_cny=total, mean_cny=total / len(rows), statuses=dict(StatusCounts(r["status"] for r in rows)),
                compressed_cases=sum(r["compressions"] > 0 for r in rows))


def score(path, digest, tasks):
    sys.path.insert(0, str(SCORER))
    from methods import metrics
    rows = json.loads(verified_bytes(path, digest))
    expected = {(t.dataset, t.ident, tokens, arm) for t in tasks for tokens, arm in MATRIX}
    if (len(rows) != len(expected) or
            {(r["dataset"], r["instance_id"], r["context_tokens"], r["strategy"]) for r in rows} != expected):
        raise ValueError("Incomplete paired prediction matrix")
    gold = gold_files(tasks)
    for r in rows:
        values = metrics(r["files"], gold[r["dataset"], r["instance_id"]], (5,))
        r["acc_at_5"] = values[5]["acc"] if values else None
    write_json(path.parent / "per-case.json", rows)
    summary = []
    for dataset in COHORTS:
        for tokens, arm in MATRIX:
            group = [r for r in rows if (r["dataset"], r["context_tokens"], r["strategy"]) == (dataset, tokens, arm)]
            summary.append(dict(dataset=dataset, context_tokens=tokens, strategy=arm, **summarize(group)))
    write_json(path.parent / "summary.json", summary)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--credentials", type=Path, required=True, help="Regular 0600 dotenv file")
    p.add_argument("--limit-cny", type=float, required=True, help="Confirmed ceiling across both datasets")
    p.add_argument("--output", type=Path, required=True, help="New results directory")
    p.add_argument("--resume", action="store_true", help="Continue in the same directory and ledger")
    p.add_argument("--tokenizer", help="Local tokenizer directory for the frozen model")
    p.add_argument("--keep-turns", type=int, default=1)
    args = p.parse_args()
    if not math.isfinite(args.limit_cny) or args.limit_cny <= 0 or args.keep_turns < 1:
        p.error("Expected positive finite --limit-cny and positive --keep-turns")
    check_credentials(args.credentials)
    # Check scoring dependencies before spending, defer opening labels until predictions are sealed.
    import pyarrow.parquet
    if not all(path.is_file() for path in (SCORER / "labels.py", SCORER / "methods.py",
                                          LOCBENCH / "scoring-only/gold.json", HISTORY / "data/sealed-verified-test.parquet")):
        p.error("Missing frozen local scoring inputs")
    tasks = public_tasks()
    args.output = args.output.resolve()
    if args.resume and not (args.output / "ledger.json").is_file():
        p.error("--resume requires the original ledger")
    args.output.mkdir(parents=True, exist_ok=args.resume)
    Phase6Ledger(args.output / "ledger.json", args.limit_cny)
    rows = []
    # The SDK retains registered tools. Exit the worker after each six-way pair set.
    with get_context("spawn").Pool(1, maxtasksperchild=1) as workers:
        for i, task in enumerate(tasks):
            rows.extend(workers.apply(run_task, ((task, i, args),)))
    predictions = args.output / "predictions.json"
    write_json(predictions, rows)
    digest = sha256(predictions.read_bytes()).hexdigest()
    (args.output / "predictions.sha256").write_text(digest + "\n")
    score(predictions, digest, tasks)


if __name__ == "__main__":
    main()
