"""Durable prepared-request checkpoints for the read-only locator."""
import signal
from hashlib import sha256

from context_budget import Budget
from eval_locbench_multistep import selected
from locagent_e2e.baseline import CurrentRetriever
from locagent_e2e.common import encoded
from locbench_multistep import FlashCounter, run_case
from phase6_ledger import Phase6Ledger
from readonly_agent.core import Snapshot


def memory_digest(request):
    note = next((m for m in request["messages"] if m.get("name") == "working_memory"), None)
    return sha256(encoded(note)).hexdigest() if note else None


class LocatorCheckpoint:
    def __init__(self, log, state, interrupt):
        self.log, self.state, self.interrupt = log, state, interrupt

    def save(self, step, **fields):
        state = dict(event="checkpoint", step=step, **fields)
        state["memory_sha256"] = memory_digest(state["prepared_request"])
        self.log.append(state)
        self.state = state

    def after_response(self, step, trigger, receipt):
        if self.interrupt and trigger:
            print(f"Step {step}: compressed memory saved, receipt {receipt['sequence']} settled; sending SIGINT.", flush=True)
            signal.raise_signal(signal.SIGINT)


def execute_locator(path, config, log, state, pending, resuming, key, transport_type, *, section=""):
    task = next((t for t in selected() if t.ident == config["instance_id"]), None)
    if not task:
        raise ValueError("Task outside frozen Loc-Bench 20")
    snapshot = Snapshot(task.source, list(task.hashes))
    if dict(snapshot.hashes) != task.hashes:
        raise ValueError("Source snapshot changed")
    snapshot.e2e_source_root = task.source
    ledger_path = path.with_suffix(".ledger.json")
    if resuming and (state or pending) and not ledger_path.exists():
        raise ValueError("Original session ledger is missing")
    ledger = Phase6Ledger(ledger_path, config["limit_cny"], bound_by_request_bytes=True)
    account = ledger.read()
    if account["stopped"]:
        raise RuntimeError("Shared ledger stopped")
    step = state["step"] if state else 1
    wire = transport_type(log, config, key, ledger, step-1, pending)
    received = {r["context"]: r for r in account["calls"] if r["status"] == "received"}
    for previous in range(1, step):
        wire.records.append(received[f"{config['session_id']}:{previous}"])
    if state and state["memory_sha256"] != memory_digest(state["prepared_request"]):
        raise ValueError("Working-memory checkpoint digest mismatch")
    if resuming:
        log.append(dict(event="resume", checkpoint_step=step if state else 0,
                        prepared_step=step, memory_sha256=state["memory_sha256"] if state else None))
    continuation = LocatorCheckpoint(log, state, config.get("demo_sigint") and not resuming)
    try:
        row = run_case(task.issue, snapshot, CurrentRetriever(snapshot), wire,
                       Budget(FlashCounter(), config["strategy"], config["context_tokens"], config["keep_turns"]),
                       continuation=continuation, project_memory=section)
    except KeyboardInterrupt:
        saved = continuation.state or {}
        log.append(dict(event="interrupted", signal="SIGINT", step=saved.get("step"),
                        memory_sha256=saved.get("memory_sha256")))
        raise SystemExit(130)
    result = dict(event="result", instance_id=task.ident, strategy=config["strategy"], **row)
    log.append(result)
    return result
