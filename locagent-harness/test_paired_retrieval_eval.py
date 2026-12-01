"""Regression tests for the paired router measurement and offline CLI."""
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import socket
import sys

import pytest

from paired_eval import subset
from paired_eval.metrics import ARMS, CaseEvents, model_usage, report, score


def tool_event(step, name, arguments, paths, *, delivered=True, invalid=False):
    return dict(event="tool_attempt", step=step, name=name, arguments=arguments,
                paths=paths, delivered=delivered, invalid=invalid)


def fake_metrics(files, gold, ks):
    return {k: {"acc": int(bool(set(files[:k]) & set(gold)))} for k in ks} if gold else None


def test_arrivals_reads_and_duplicate_signatures():
    events = CaseEvents()
    events.append(tool_event(1, "search_text", {"query": "x", "limit": 2}, ["a.py"], delivered=False))
    events.append(tool_event(2, "list_files", {}, ["a.py"]))
    events.append(tool_event(3, "search_text", {"limit": 2, "query": "x"}, ["a.py"]))
    events.append(tool_event(4, "read_file", {"path": "a.py"}, [], invalid=True))
    events.append(tool_event(5, "read_file", {"path": "a.py"}, ["a.py"]))
    events.append(tool_event(6, "read_file", {"path": "b.py"}, ["b.py"], delivered=False))
    result = dict(status="completed", files=["b.py", "a.py"], steps=6)
    receipt = dict(usage=dict(prompt_tokens=12, completion_tokens=3),
                   settled_nanocny=500_000, elapsed_seconds=.25)
    row = events.prediction(result, [receipt])
    assert row["tool_call_count"] == 6
    assert row["duplicate_call_count"] == 2 and row["duplicate_call_rate"] == 2 / 6
    assert row["invalid_call_count"] == row["verified_read_count"] == 1
    assert row["evidence_rounds"] == {"a.py": {"first": 3, "read": 5}}
    assert row["main_model"] == dict(calls=1, prompt_tokens=12, completion_tokens=3,
                                     missing_usage_calls=0, latency_ms=250, estimated_api_cny=.0005)
    assert row["small_model"] == model_usage([], 0)
    scored = score(row, ["a.py"], fake_metrics)
    assert (scored["acc_at_5"], scored["first_hit_round"], scored["first_gold_read_round"]) == (1, 3, 5)
    absent = score(row, ["c.py"], fake_metrics)
    assert (absent["acc_at_5"], absent["first_hit_round"], absent["first_gold_read_round"]) == (0, None, None)
    assert score(row, [], fake_metrics)["acc_at_5"] is None


def test_router_reason_counts_and_missing_usage():
    events = CaseEvents()
    for reason, invalid, usage in [("invalid_tool", True, (9, 2)), ("timeout", False, (None, None)),
                                   ("invalid_tool", True, (6, 1))]:
        events.append(dict(event="router_decision", decision="fallback", fallback_reason=reason,
                           invalid=invalid, invoked=True, prompt_tokens=usage[0],
                           completion_tokens=usage[1], latency_ms=20))
    events.append(dict(event="router_decision", decision="pass_through", fallback_reason=None,
                       invalid=False, invoked=False))
    row = events.prediction(dict(status="completed", files=[], steps=0), [])
    assert row["fallback_reason"] == {"invalid_tool": 2, "timeout": 1}
    assert row["fallback_count"] == 3 and row["invalid_call_count"] == 2
    assert row["router_decisions"] == {"fallback": 3, "pass_through": 1}
    usage = row["small_model"]
    assert usage["calls"] == 3 and usage["latency_ms"] == 60
    assert usage["missing_usage_calls"] == 1
    assert usage["prompt_tokens"] is None and usage["completion_tokens"] is None


def test_comparison_pairs_tasks_by_id_and_excludes_missing_gold():
    base = CaseEvents().prediction(dict(status="completed", files=[], steps=0), [])
    scores = [("b", "small_model", 0), ("a", "baseline", 0), ("d", "baseline", None),
              ("c", "small_model", 1), ("a", "small_model", 1), ("b", "baseline", 1),
              ("c", "baseline", 1), ("d", "small_model", 1)]
    rows = [dict(base, instance_id=ident, retriever_router=arm, acc_at_5=value,
                 first_hit_round=None) for ident, arm, value in scores]
    table = report(rows, "dry-run")
    assert "| baseline | 4 | 2/3 |" in table
    assert "| small_model | 4 | 3/4 |" in table
    assert "3 对" in table and "1 题从未命中变为命中" in table
    assert "1 题从命中变为未命中" in table and "1 题持平" in table


def test_cohort_is_reproducible_and_rejects_contaminated_ids(tmp_path, monkeypatch):
    selected = subset.verify_cohort()
    excluded = (subset.ROOT / subset.HOLDOUT_IDS).read_text().splitlines()
    assert len(selected) == len(set(selected)) == 20
    assert not {i.casefold() for i in selected} & {i.casefold() for i in excluded}
    manifest = json.loads(subset.COHORT_FILE.read_text())
    manifest["instance_ids"][0] = excluded[0]
    altered = tmp_path / "cohort.json"
    altered.write_text(json.dumps(manifest))
    monkeypatch.setattr(subset, "COHORT_FILE", altered)
    with pytest.raises(ValueError, match="cohort"):
        subset.verify_cohort()


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_offline_paired_cli_on_frozen_locbench_snapshots(tmp_path, monkeypatch):
    assets = Path(os.environ.get("PAIRED_EVAL_ASSET_ROOT", subset.ROOT)).resolve()
    public = assets / "locbench-task-independent-20261118/public/tasks.json"
    if not public.exists():
        pytest.skip("Set PAIRED_EVAL_ASSET_ROOT to a local checkout with frozen Loc-Bench assets")
    output = tmp_path / "results"
    def no_network(*_args, **_kwargs):
        pytest.fail("Offline rehearsal attempted network access")
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    from locbench_multistep import INPUT, LIMITS
    from paired_eval.stubs import ScriptedMain
    first_request_digests = Counter()
    original_exchange = ScriptedMain.exchange
    def record_first_request(wire, body):
        if not wire.records:
            raw = json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
            first_request_digests[sha256(raw).digest()] += 1
        return original_exchange(wire, body)
    monkeypatch.setattr(ScriptedMain, "exchange", record_first_request)

    gold = assets / "locbench-task-independent-20261118/scoring-only/gold.json"
    reads = []
    path_open = Path.open
    def check_seal(path, *args, **kwargs):
        if path == gold:
            sealed = (output / "predictions.jsonl").read_bytes()
            assert (output / "predictions.sha256").read_text().strip() == sha256(sealed).hexdigest()
            assert len(sealed.splitlines()) == 6
            reads.append(path)
        return path_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", check_seal)
    cli = Path(__file__).with_name("eval_retriever_router.py")
    monkeypatch.setattr(sys, "argv", [str(cli), "--asset-root", str(assets), "--output", str(output),
                                      "--retriever-router", "paired"])
    runpy.run_path(str(cli), run_name="__main__")
    assert reads, "Expected the frozen scorer labels to be read only after sealing"

    reports = read_jsonl(output / "per-case.jsonl")
    predictions = read_jsonl(output / "predictions.jsonl")
    ids = subset.verify_cohort(assets)[:3]
    run = json.loads((output / "run.json").read_bytes())
    assert run["limits"] == asdict(LIMITS) and run["input_ceiling"] == INPUT
    assert run["execution"] == "dry-run" and run["main_limit_cny"] == 0
    assert sorted(first_request_digests.values()) == [2, 2, 2]
    assert len(reports) == len(predictions) == 6
    assert Counter((r["instance_id"], r["retriever_router"]) for r in reports) == Counter(
        (ident, arm) for ident in ids for arm in ARMS)
    assert all("acc_at_5" not in r and "first_hit_round" not in r for r in predictions)
    assert len({frozenset(r) for r in reports}) == 1
    for row in reports:
        assert row["status"] == "completed" and row["verified_read_count"] >= 1
        assert row["main_model"]["estimated_api_cny"] == row["small_model"]["estimated_api_cny"] == 0
    assert all(r["small_model"]["calls"] == 0 for r in reports if r["retriever_router"] == "baseline")
    assert all(r["small_model"]["calls"] > 0 for r in reports if r["retriever_router"] == "small_model")
    small_rows = {r["instance_id"]: r for r in reports if r["retriever_router"] == "small_model"}
    assert small_rows[ids[0]]["router_decisions"].get("call", 0) >= 1
    assert small_rows[ids[1]]["fallback_reason"].get("unknown_tool", 0) >= 1
    assert small_rows[ids[2]]["router_decisions"].get("no_call", 0) >= 1
    for ident in ids:
        assert len({(r["source_sha256"], r["base_commit"]) for r in reports if r["instance_id"] == ident}) == 1
    assert "3 对" in (output / "comparison.md").read_text()
    raw = "\n".join(p.read_text() for p in output.rglob("*") if p.is_file())
    for row in json.loads(public.read_bytes()):
        if row["instance_id"] in ids:
            assert row["problem_statement"][:60] not in raw
    assert '"messages"' not in raw and '"problem_statement"' not in raw


def test_real_smoke_gate_uses_pinned_ids_and_one_shared_yuan(monkeypatch):
    import eval_retriever_router as runner
    assert runner.smoke_ids() == ["DS4SD__docling-472", "dask__dask-11609", "ultralytics__ultralytics-17728"]
    seen = []
    monkeypatch.setattr(runner, "evaluate", seen.append)
    args = ["entry", "--output", "unused", "--smoke", "--execution", "live",
            "--credentials", "unused", "--small-model-endpoint", "http://127.0.0.1:18060/v1",
            "--retriever-router", "paired", "--limit-cny"]
    for cap in ("0.5", "6"):
        monkeypatch.setattr(sys, "argv", [*args, cap])
        with pytest.raises(SystemExit):
            runner.main()
    monkeypatch.setattr(sys, "argv", [*args, "1"])
    runner.main()
    assert len(seen) == 1 and seen[0].limit_cny == 1


def test_blind_pair_smoke_gate(monkeypatch):
    import eval_retriever_router as runner
    seen = []
    monkeypatch.setattr(runner, "evaluate", seen.append)
    args = ["entry", "--output", "unused", "--execution", "live", "--credentials", "unused",
            "--retriever-router", "blind_first_turn", "--small-model-endpoint", "http://127.0.0.1:18060/v1"]
    for suffix in (["--smoke", "--limit-cny", "6"], ["--limit-cny", "1"]):
        monkeypatch.setattr(sys, "argv", args + suffix)
        with pytest.raises(SystemExit):
            runner.main()
    monkeypatch.setattr(sys, "argv", args + ["--smoke", "--limit-cny", "1"])
    runner.main()
    assert len(seen) == 1 and seen[0].smoke and seen[0].limit_cny == 1


def test_blind_pair_offline_scores_frozen_three(tmp_path, monkeypatch):
    import eval_retriever_router as runner
    from paired_eval.stubs import scripted_small

    root = Path(os.environ.get("PAIRED_EVAL_ASSET_ROOT", subset.ROOT))
    if not (root / runner.DATASET / "public/tasks.json").is_file():
        pytest.skip("Set PAIRED_EVAL_ASSET_ROOT to the frozen Loc-Bench assets")
    requests = []
    def backend(index):
        def exchange(body):
            context = json.loads(body["messages"][-1]["content"])
            assert set(context) == {"issue"} and 0 < len(context["issue"]) <= 4096
            requests.append(index)
            return scripted_small(index)(body)
        return exchange
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected network or split access during frozen smoke")
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(runner, "verify_cohort", unexpected)
    monkeypatch.setattr(runner, "scripted_small", backend)
    out = tmp_path / "blind"
    monkeypatch.setattr(sys, "argv", ["entry", "--retriever-router", "blind_first_turn",
                                      "--asset-root", str(root), "--output", str(out)])
    runner.main()
    assert requests == [0, 1, 2]
    rows = read_jsonl(out / "per-case.jsonl")
    assert len(rows) == 6 and {r["instance_id"] for r in rows} == set(runner.SMOKE_IDS)
    for r in rows:
        if r["retriever_router"] == "baseline":
            assert r["small_model"]["calls"] == 0 and r["small_model_first_turn_hit"] is None
            assert r["main_first_turn_searches"]
        else:
            assert r["small_model"]["calls"] == 1 and r["small_model_first_turn_hit"] in (0, 1)
    assert [r["small_model_first_turn"]["decision"] for r in rows
            if r["retriever_router"] == "blind_first_turn"] == ["call", "fallback", "no_call"]
