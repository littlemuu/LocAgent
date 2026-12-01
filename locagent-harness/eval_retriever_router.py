"""Paired Loc-Bench routing experiment. By default both model transports are offline stubs."""
import argparse
from dataclasses import asdict
from hashlib import sha256
import importlib.util
import json
import math
import os
import re
from pathlib import Path

from bindings import CONFIG, HOME
from context_budget import Budget
from eval_context_memory import LOC_PUBLIC, LOC_GOLD
from locagent_e2e.baseline import CurrentRetriever
from locagent_e2e.common import write_json
from locbench_multistep import FlashCounter, INPUT, LIMITS, run_case
from paired_eval.metrics import ARMS, CaseEvents, report, score
from paired_eval.stubs import ScriptedMain, scripted_small
from paired_eval.subset import COHORT_FILE, COHORT_SHA256, SCORER_SHA256, verify_cohort
from phase6_ledger import Phase6Ledger
from phase6_repair import verified_bytes
from readonly_agent.core import Snapshot
from retriever_router import LocalChatEndpoint, RetrieverRouter
from scope import check_credentials
from session import Transport
from session_store import safe

DATASET = Path("locbench-task-independent-20261118")
SCORER = Path("locbench-localization-preflight-20261118/methods.py")
GRPO_ADAPTER_SHA256 = "ecbd2c83f9e72fe5abb041bcf8c7750b78a65712e864c7ed2f1ee5eab930fd62"


def write_row(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def score_sealed(output, asset_root, expected):
    path = output / "predictions.jsonl"
    checksum = (output / "predictions.sha256").read_text().strip()
    rows = [json.loads(s) for s in verified_bytes(path, checksum).splitlines()]
    actual = [(r["instance_id"], r["retriever_router"]) for r in rows]
    if len(rows) != len(expected) or set(actual) != expected:
        raise ValueError("incomplete_pair_matrix")
    # Neither model sees labels. Only the post-seal scorer opens them.
    gold = json.loads(verified_bytes(asset_root / DATASET / "scoring-only/gold.json", LOC_GOLD))
    scorer_path = asset_root / SCORER
    verified_bytes(scorer_path, SCORER_SHA256)
    spec = importlib.util.spec_from_file_location("locbench_paired_scorer", scorer_path)
    scorer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scorer)
    scored = [score(row, gold[row["instance_id"]]["files"], scorer.metrics) for row in rows]
    with (output / "per-case.jsonl").open("x", encoding="utf-8") as stream:
        for row in scored:
            write_row(stream, row)
    comparison = report(scored, rows[0]["execution"])
    if all("output_samples" in r for r in scored):
        from paired_eval.smoke_report import smoke_report
        comparison += smoke_report(scored)
    (output / "comparison.md").write_text(comparison, encoding="utf-8")


SMOKE_IDS = ["DS4SD__docling-472", "dask__dask-11609", "ultralytics__ultralytics-17728"]


def frozen_ids():
    ids = json.loads(COHORT_FILE.read_bytes())["instance_ids"]
    digest = sha256("".join(i + "\n" for i in ids).encode()).hexdigest()
    if digest != COHORT_SHA256 or ids[:3] != SMOKE_IDS:
        raise ValueError("smoke_cohort_mismatch")
    return ids


def smoke_ids():
    return frozen_ids()[:3]


def sampled_backend(backend, samples, secrets):
    def invoke(body):
        try:
            response = backend(body)
        except Exception:
            if len(samples) < 3:
                samples.append(None)
            raise
        if len(samples) < 3:
            # This records only public proposals and model output, never headers or API credentials.
            choices = response.get("choices") if isinstance(response, dict) else None
            sample = dict(proposed=json.loads(body["messages"][-1]["content"])["proposed"],
                          choices=choices)
            clean = safe(sample, secrets)
            samples.append(json.loads(re.sub(r"hf_[A-Za-z0-9]+", "[redacted]", json.dumps(clean))))
        return response
    return invoke


def evaluate(args):
    root, out = args.asset_root.resolve(), args.output
    dry = args.execution == "dry-run"
    blind_pair = args.retriever_router == "blind_first_turn"
    if args.smoke:
        ids = smoke_ids()
    elif blind_pair:
        ids = frozen_ids()
    else:
        ids = verify_cohort(root)
    if dry:
        ids = ids[:3]
    arms = ARMS if args.retriever_router == "paired" else (args.retriever_router,)
    if blind_pair:
        arms = ("baseline", "blind_first_turn")
    public = {r["instance_id"]: r for r in json.loads(verified_bytes(root / DATASET / "public/tasks.json", LOC_PUBLIC))}
    counter = FlashCounter(args.tokenizer or root / "locagent-harness/runs/tokenizer-flash-1017")
    backend = None
    if not dry and ("small_model" in arms or blind_pair):
        backend = LocalChatEndpoint(args.small_model_endpoint, timeout=args.small_model_timeout)
    key = None
    if not dry:
        from dotenv import dotenv_values
        check_credentials(args.credentials)
        key = dotenv_values(args.credentials, interpolate=False).get("DEEPSEEK_API_KEY")
        if not key or any(c.isspace() for c in key):
            raise ValueError("invalid_credential_configuration")
    out.mkdir(parents=True, exist_ok=False)
    ledger = None if dry else Phase6Ledger(out / "ledger.json", args.limit_cny, bound_by_request_bytes=True)
    write_json(out / "run.json", dict(smoke=args.smoke, execution=args.execution, main_model=CONFIG["model"], main_transport=(
        "scripted" if dry else "paid"), small_model=args.small_model_id, small_transport=(
        "scripted" if dry else "self_hosted"), cohort_sha256=COHORT_SHA256, instance_ids=ids, arms=arms,
        scorer_sha256=SCORER_SHA256, temperature=CONFIG["temperature"], thinking=CONFIG["thinking"],
        limits=asdict(LIMITS), input_ceiling=INPUT, context_strategy="memory", keep_turns=3,
        main_limit_cny=0 if dry else args.limit_cny, small_timeout_seconds=args.small_model_timeout,
        expected_adapter_sha256=GRPO_ADAPTER_SHA256,
        usage_source="fixture estimates" if dry else "provider receipts",
        order="rotate first arm by zero-based case index"))
    pred = out / "predictions.jsonl"
    with pred.open("x", encoding="utf-8") as stream:
        for index, ident in enumerate(ids):
            task = public[ident]
            source = root / task["source_root"]
            snapshot = Snapshot(source, list(task["files"]))
            if dict(snapshot.hashes) != task["files"]:
                raise ValueError("snapshot_hash_mismatch")
            snapshot.e2e_source_root = source
            # A fresh retriever and fresh router state for each arm. Only snapshot bytes are shared.
            for arm in (arms[::-1] if index % 2 else arms):
                events = CaseEvents((key,) if key else ())
                wire = ScriptedMain(events, counter) if dry else Transport(
                    events, dict(scripted=False, session_id=f"{ident}:{arm}"), key, ledger, 0, None)
                samples = []
                router = None
                if arm != "baseline":
                    infer = scripted_small(index) if dry else backend
                    if args.smoke and not blind_pair:
                        infer = sampled_backend(infer, samples, events.secrets)
                    router = RetrieverRouter(infer, model=args.small_model_id)
                try:
                    result = run_case(task["problem_statement"], snapshot, CurrentRetriever(snapshot), wire,
                                      Budget(counter, "memory", INPUT, 3), observe_retrieval=True,
                                      router=router if arm == "small_model" else None,
                                      blind_router=router if arm == "blind_first_turn" else None)
                except (Exception, KeyboardInterrupt) as exc:
                    reason = type(exc).__name__
                    if ledger is not None:
                        ledger.stop(reason)
                        reason = ledger.read()["stopped"]
                    write_json(out / "stop.json", dict(instance_id=ident, retriever_router=arm, reason=reason))
                    if dry:
                        raise
                    raise SystemExit(f"Run stopped ({reason}). See stop.json and ledger.json.") from None
                row = events.prediction(result, wire.records)
                if args.smoke and not blind_pair:
                    row["output_samples"] = samples
                row.update(instance_id=ident, retriever_router=arm, execution=args.execution,
                           source_sha256=snapshot.identity, base_commit=task["base_commit"])
                write_row(stream, row)
    (out / "predictions.sha256").write_text(sha256(pred.read_bytes()).hexdigest() + "\n")
    score_sealed(out, root, {(i, a) for i in ids for a in arms})
    print(f"{args.execution}: {len(ids)} cases × {len(arms)} arm(s); {out / 'comparison.md'}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--smoke", action="store_true", help="Fixed three-case live gate with one shared CNY")
    p.add_argument("--execution", choices=["dry-run", "live"], default="dry-run")
    p.add_argument("--retriever-router", choices=[*ARMS, "paired", "blind_first_turn"], default="baseline",
                   help="blind_first_turn pairs baseline with one independent retrieval before round 1")
    p.add_argument("--asset-root", type=Path, default=HOME.parent)
    p.add_argument("--tokenizer", type=Path)
    p.add_argument("--output", type=Path, required=True, help="New directory")
    p.add_argument("--small-model-endpoint", help="Loopback OpenAI-compatible API root")
    p.add_argument("--small-model-id", default="qwen3-4b-grpo")
    p.add_argument("--small-model-timeout", type=float, default=10.0)
    p.add_argument("--credentials", type=Path)
    p.add_argument("--limit-cny", type=float, help="Shared cap for all live main-model requests")
    args = p.parse_args()
    if args.smoke and (args.execution != "live" or args.retriever_router not in ("paired", "blind_first_turn")
                       or args.limit_cny != 1):
        p.error("--smoke requires live paired or blind_first_turn and --limit-cny 1")
    if (args.retriever_router == "blind_first_turn" and args.execution == "live"
            and not args.smoke and args.limit_cny != 6):
        p.error("use --smoke --limit-cny 1 for three cases, or --limit-cny 6 for the full pair")
    if not math.isfinite(args.small_model_timeout) or args.small_model_timeout <= 0:
        p.error("small-model timeout must be positive and finite")
    if args.execution == "dry-run":
        if args.credentials or args.small_model_endpoint or args.limit_cny not in (None, 0):
            p.error("dry-run uses offline stubs and a zero spend limit")
    else:
        if not args.credentials or args.limit_cny is None or not math.isfinite(args.limit_cny) or args.limit_cny <= 0:
            p.error("live requires a credentials file and a positive finite --limit-cny")
        if args.retriever_router != "baseline" and not args.small_model_endpoint:
            p.error("live small_model requires --small-model-endpoint")
    evaluate(args)


if __name__ == "__main__":
    main()
