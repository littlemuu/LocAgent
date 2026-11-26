"""Paired holdout50 context-policy evaluation using a single CNY ledger."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from statistics import mean

from bindings import CONFIG
from context_budget import STRATEGIES
from evaluate import verify_install
from locagent_e2e.common import write_json
from phase6_repair import HISTORY, HOLDOUT, IDS_SHA, IMAGES_SHA, PUBLIC_SHA, check_images, verified_bytes
from phase6_ledger import NANO, Phase6Ledger
from scope import check_credentials, docker_socket, require_cloud
from session import budget_flags, configuration, execute
from session_store import path_for, records

ARMS = ("none", *STRATEGIES)


def holdout():
    ids = verified_bytes(HISTORY / "data/ids.txt", IDS_SHA).decode().splitlines()
    tasks = json.loads(verified_bytes(HOLDOUT / "public.json", PUBLIC_SHA))
    images = json.loads(verified_bytes(HISTORY / "delivery/image-digests-and-cleanup.json", IMAGES_SHA))
    expected = {row["instance_id"]: row for row in images}
    if (len(set(ids)) != 50 or ids != [task["instance_id"] for task in tasks]
            or set(ids) != expected.keys()
            or any(set(task) != {"instance_id", "repo", "base_commit", "problem_statement"} for task in tasks)):
        raise ValueError("Invalid public holdout50 inputs")
    return tasks, expected


def metrics(path, resolved):
    steps = {r["step"]: r for r in records(path) if r["event"] == "response"}.values()
    return dict(resolved=resolved, steps=len(steps),
                tokens=sum(s["usage"]["total_tokens"] for s in steps),
                cny=sum(s["settled_nanocny"] for s in steps) / NANO)


def summarize(results):
    if any(len(results[arm]) != 50 for arm in ARMS):
        raise ValueError("Incomplete paired evaluation")
    return {arm: dict(resolve_rate=mean(row["resolved"] for row in rows),
                      **{"mean_" + k: mean(row[k] for row in rows) for k in ("steps", "tokens", "cny")})
            for arm, rows in results.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--credentials", type=Path, required=True)
    p.add_argument("--limit-cny", type=float, required=True)
    p.add_argument("--output", type=Path, required=True, help="New evaluation directory")
    p.add_argument("--steps", type=int, default=CONFIG["coding"]["max_requests"])
    budget_flags(p)
    args = p.parse_args()
    if not math.isfinite(args.limit_cny) or args.limit_cny <= 0:
        p.error("Supply a positive finite shared --limit-cny")
    args.scripted = False
    require_cloud()
    verify_install()
    check_credentials(args.credentials)
    tasks, expected = holdout()
    images = check_images(expected)
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    ledger = Phase6Ledger(root / "ledger.json", args.limit_cny)
    results = {arm: [] for arm in ARMS}
    for task in tasks:
        ident = task["instance_id"]
        for arm in ARMS:
            sid = f"{ident}-{arm}"
            path = path_for(root / "runs", sid)
            config = configuration(args, sid, task, images[ident]["id"], arm)
            config["ledger_path"] = str(ledger.path)
            result = execute(path, config, credentials=args.credentials, ledger=ledger)
            if result["status"] == "ledger_stop" or ledger.read()["stopped"]:
                raise SystemExit("Shared ledger stopped. Partial sessions remain on disk.")
            case = root / arm / ident
            prediction = case / "prediction.json"
            write_json(prediction, dict(instance_id=ident, model_patch=result["patch"],
                                        model_name_or_path="locagent-harness-" + arm))
            subprocess.run([sys.executable, "-B", str(HISTORY / "control/evaluation_adapter.py"),
                            "--formal-development-scope", "--id", ident, "--prediction", str(prediction),
                            "--output", str(case), "--docker-host", docker_socket()], check=True,
                           env=dict(os.environ, LOCAGENT_EVAL_SCOPE="holdout50", HF_DATASETS_OFFLINE="1"))
            grade = json.loads((case / "evaluation.json").read_text())
            if grade["status"] != "completed" or type(grade["resolved"]) != bool:
                raise RuntimeError(f"Missing official score for {sid}")
            row = metrics(path, grade["resolved"])
            write_json(case / "metrics.json", row)
            results[arm].append(row)
    write_json(root / "summary.json", summarize(results))


if __name__ == "__main__":
    main()
