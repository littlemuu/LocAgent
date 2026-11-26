"""Run one exposed dev24 task (default), or an explicitly selected dev24 batch."""
import argparse
import fcntl
import hashlib
import json
import math
import sys
from pathlib import Path
from context import Options
from scope import PRIMARY, BACKUP, require_cloud, check_credentials, docker_socket
from tempfile import TemporaryDirectory
from uuid import uuid4

from bindings import BASE, CONFIG, HOME, DockerSandbox, image_name, inspect_image
from locagent_e2e.common import write_json
from locagent_e2e.ledger import Ledger
from locagent_e2e.transport import LiveTransport, ScriptedTransport
from loop import Tools, run
from retrieval import Locator


def development():
    data = BASE / "data/dev24"
    raw = (data / "ids.txt").read_bytes()
    if hashlib.sha256(raw).hexdigest() != "febb6210cee4be652d9b1e6dceb84aec9181bcb3540493e0ff9bd4545209d552":
        raise ValueError("Development membership changed")
    ids = raw.decode().splitlines()
    public = (data / "content/public.json").read_bytes()
    receipt = json.loads((data / "content/receipt.json").read_text())
    if hashlib.sha256(public).hexdigest() != receipt["files"]["public.json"]:
        raise ValueError("Public tasks changed")
    tasks = {row["instance_id"]: row for row in json.loads(public)}
    if set(ids) != tasks.keys():
        raise ValueError("Public tasks do not match dev24")
    return {key: tasks[key] for key in ids}


def scripted():
    # Exercise a disposable untracked file so git add -N and diff are both tested.
    actions = [("bash", {"command": "printf 'before\\n' > phase1_probe.txt"}),
               ("edit", {"path": "phase1_probe.txt", "old": "before", "new": "after"}),
               ("read", {"path": "phase1_probe.txt", "start": 1, "end": 1}),
               ("finish", {"message": "Container wiring probe complete."})]
    responses = []
    for i, (name, args) in enumerate(actions):
        call = {"id": f"probe{i}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        responses.append({"model": "scripted", "choices": [{"finish_reason": "tool_calls",
                          "message": {"role": "assistant", "content": None, "tool_calls": [call]}}]})
    return ScriptedTransport(responses)


def episode(task, out, args, ledger, options=Options()):
    identifier = task["instance_id"]
    account = f"{identifier}:{getattr(args, 'condition', options.arm)}"
    prior_calls = sum(call["context"].startswith(account + ":") for call in ledger.read()["calls"]) if ledger else 0
    remaining = args.budget - prior_calls
    if remaining <= 0:
        raise RuntimeError(f"No coding requests remain for interrupted task {identifier}; inspect its saved attempts")
    docker_socket()
    image = inspect_image("docker", image_name(identifier))
    attempt = out / identifier / uuid4().hex
    attempt.mkdir(parents=True)
    box = DockerSandbox(image["id"], task["base_commit"])
    model = "scripted-probe" if args.scripted else "locagent-harness-" + CONFIG["model"]
    transport = scripted() if args.scripted else LiveTransport(args.credentials, ledger, attempt / "wire", account)
    try:
        box.start()
        with TemporaryDirectory() as scratch, (attempt / "session.jsonl").open("x") as log:
            locator = (Locator(task, box, Path(scratch), phase1_smoke=options.phase1_smoke)
                       if options.arm == "locagent" else None)
            status = run(task, transport, Tools(box, locator), remaining, log, options,
                         observe_edits=getattr(args, "local_debug", False),
                         observe_progress=getattr(args, "phase3", False))
        patch = box.patch()
        prediction = {"instance_id": identifier, "model_patch": patch, "model_name_or_path": model}
        write_json(attempt / "prediction.json", prediction)
        write_json(attempt / "result.json", {"status": status, "image": image, "base_commit": task["base_commit"]})
        if status == "ledger_stop" and not getattr(args, "phase3", False):
            return status
        if status == "error" and not (getattr(args, "local_debug", False) or getattr(args, "phase3", False)):
            raise RuntimeError(f"Model session failed; partial prediction saved in {attempt}")
        if args.scripted and ("+after\n" not in patch or status != "finish_tool"):
            raise RuntimeError(f"Scripted probe failed; inspect {attempt}")
        write_json(attempt.parent / "completed.json", {"attempt": attempt.name, "terminal_status": status})
        return status
    finally:
        box.close()


def collect(out, tasks):
    completed = set()
    temp = out / "predictions.jsonl.tmp"
    with temp.open("w") as stream:
        for identifier in tasks:
            directory = out / identifier
            marker = directory / "completed.json"
            if marker.exists():
                attempt = json.loads(marker.read_text())["attempt"]
                row = json.loads((directory / attempt / "prediction.json").read_text())
                stream.write(json.dumps(row) + "\n")
                completed.add(identifier)
    temp.replace(out / "predictions.jsonl")
    return completed


def main():
    tasks = development()
    p = argparse.ArgumentParser(description=__doc__)
    scope = p.add_mutually_exclusive_group()
    scope.add_argument("--id", choices=tasks)
    scope.add_argument("--dev24", action="store_true")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scripted", action="store_true", help="offline single-case Docker plumbing check")
    mode.add_argument("--credentials", type=Path, help="0600 dotenv file with DEEPSEEK_API_KEY")
    p.add_argument("--budget", type=int, choices=range(1, 41), default=40)
    p.add_argument("--limit-cny", type=float, default=CONFIG["smoke_max_cny"])
    p.add_argument("--arm", choices=["locagent", "no-locagent"], default="locagent")
    p.add_argument("--clip-tool-results", action="store_true")
    p.add_argument("--compact", action="store_true")
    p.add_argument("--repo-instructions", action="store_true")
    p.add_argument("--no-progress-guard", action="store_true")
    p.add_argument("--guard-threshold", type=int)
    p.add_argument("--prelocalize", action="store_true")
    p.add_argument("--truncation-recovery", action="store_true")
    p.add_argument("--compact-threshold", type=int, default=Options.compact_threshold)
    p.add_argument("--keep-turns", type=int, default=Options.keep_turns)
    p.add_argument("--phase1-smoke", action="store_true", help="Reproduce step 1 with original retrieval settings")
    args = p.parse_args()
    options = Options(**{key: getattr(args, key) for key in Options.__dataclass_fields__})
    if args.dev24:
        require_cloud()
        if options.phase1_smoke:
            p.error("Phase 1 smoke is single-case only")
    elif args.id and args.id not in (PRIMARY, BACKUP):
        require_cloud()
    if args.credentials:
        check_credentials(args.credentials)
    if args.dev24 and args.scripted:
        p.error("The scripted probe is single-case only")
    if args.scripted and args.budget < 4:
        p.error("The scripted probe requires four steps")
    if not math.isfinite(args.limit_cny) or args.limit_cny <= 0:
        p.error("Expected a finite positive cost limit")
    selected = list(tasks) if args.dev24 else [args.id or PRIMARY]
    mode = "probe" if args.scripted else "live"
    site = "cloud" if args.dev24 or sys.platform == "linux" else "local-amd64"
    args.phase3 = any((options.no_progress_guard, options.prelocalize, options.truncation_recovery))
    config_id = hashlib.sha256(json.dumps(options.config(), sort_keys=True).encode()).hexdigest()[:12]
    out = HOME / ("runs/phase3" if args.phase3 else "runs/phase2") / site / mode / options.arm / config_id / ("dev24" if args.dev24 else selected[0]) / f"budget-{args.budget}"
    out.mkdir(exist_ok=True, parents=True)
    with (out / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        completed = collect(out, selected)
        ledger = None if args.scripted else Ledger(out / "ledger.json", args.limit_cny)
        for identifier in selected:
            if identifier not in completed:
                status = episode(tasks[identifier], out, args, ledger, options)
                collect(out, selected)
                if status == "ledger_stop":
                    raise SystemExit("Ledger stopped; see attempt prediction and session log")
    print(out / "predictions.jsonl")
    if not args.scripted:
        eval_site = "cloud" if site == "cloud" else "local"
        print(f"Official evaluation: $EVAL_PYTHON -B {HOME / 'evaluate.py'} --site {eval_site} {out / 'predictions.jsonl'}")


if __name__ == "__main__":
    main()
