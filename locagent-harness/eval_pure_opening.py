"""Compare two self-hosted Qwen checkpoints on frozen Loc-Bench search openings."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic

from eval_retriever_router import (COHORT_SHA256, DATASET, GRPO_ADAPTER_SHA256, LOC_GOLD, LOC_PUBLIC,
                                  CurrentRetriever, Snapshot, frozen_ids, verified_bytes, write_json, write_row)
from locbench_multistep import LIMITS, blind_opening
from readonly_agent.core import FileTools
from retriever_router import LocalChatEndpoint, RetrieverRouter
from session_store import safe


MODELS = ("qwen3-4b-base", "qwen3-4b-grpo")


def redact(value):
    return json.loads(re.sub(r"hf_[A-Za-z0-9]{10,}", "[redacted]", json.dumps(safe(value))))


def one_opening(issue, tools, endpoint, alias):
    choices = None
    request_hash = None

    def invoke(body):
        nonlocal choices, request_hash
        request_hash = sha256(json.dumps({k: v for k, v in body.items() if k != "model"},
                                         ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        reply = endpoint(body)
        choices = reply.get("choices") if isinstance(reply, dict) else None
        return reply

    events = []
    start = monotonic()
    _, calls, _ = blind_opening(issue, RetrieverRouter(invoke, alias), tools, LIMITS, (),
                                lambda kind, **fields: events.append((kind, fields)))
    kind, result = events[-1]
    assert kind == "blind_opening"
    if result["fallback_reason"] in {"endpoint_error", "timeout", "model_mismatch"}:
        raise RuntimeError(result["fallback_reason"])
    return redact(dict(model=alias, decision=result["decision"], fallback_reason=result["fallback_reason"],
                       invalid=result["invalid"], tool=result["name"], query=result["query"], tool_attempts=calls,
                       returned_paths=result["paths"], raw_choices=choices, request_sha256=request_hash,
                       prompt_tokens=result["prompt_tokens"], completion_tokens=result["completion_tokens"],
                       model_seconds=result["latency_ms"] / 1000, elapsed_seconds=monotonic() - start))


def grade(row, gold):
    paths = list(dict.fromkeys(row["returned_paths"]))
    if not gold:
        raise ValueError("missing_file_gold")
    rank = next((n for n, p in enumerate(paths, 1) if p in gold), None)
    return dict(row, first_gold_rank=rank, hit_at_5=int(rank is not None and rank <= 5),
                hit_at_10=int(rank is not None and rank <= 10))


def decision_text(row):
    if row["decision"] == "no_call":
        return "NO_CALL"
    if row["decision"] == "fallback":
        return "非法或失败（" + row["fallback_reason"] + "）"
    return row["tool"] + " " + json.dumps(row["query"], ensure_ascii=False).replace("|", "\\|")


def representative(pairs):
    chosen = []
    def signature(pair):
        a, b = pair
        if a["invalid"] or b["invalid"]:
            return "非法输出"
        if b["hit_at_5"] > a["hit_at_5"]:
            return "首轮新增命中"
        if b["hit_at_5"] < a["hit_at_5"]:
            return "首轮丢失命中（" + b["decision"] + "）"
        if a["decision"] != b["decision"]:
            return a["decision"] + " → " + b["decision"]
        if a["tool"] != b["tool"]:
            return "检索工具变化"
        if a["query"] != b["query"]:
            return "同工具、查询变化"
        if a["decision"] == "no_call":
            return "两组均跳过"
        return "两组同一查询"
    seen = set()
    # Ensure the examples cover gains, losses, invalidity and abstention, even when later in the order.
    for pair in sorted(pairs, key=lambda p: (
        not any(r["invalid"] for r in p), p[0]["hit_at_5"] == p[1]["hit_at_5"],
        p[1]["decision"] == p[0]["decision"]
    )):
        key = signature(pair)
        if key not in seen:
            chosen.append(pair)
            seen.add(key)
    return (chosen + [p for p in pairs if p not in chosen])[:5]


def report(rows, wall):
    models = {m: [r for r in rows if r["model"] == m] for m in MODELS}
    pairs = [(r, next(s for s in models[MODELS[1]] if r["instance_id"] == s["instance_id"]))
             for r in models[MODELS[0]]]
    lines = ["# Loc-Bench 20 题单轮独立检索：基座与 Phase 3G 配对结果", "",
             "公开题面前 4,096 字符及两种工具定义作为唯一任务输入。两组使用相同 Qwen chat template、"
             "贪心解码、关闭 thinking、最多输出 128 token。每题各推理一次，每个合法调用执行一次；"
             "两组按题轮换先后。本实验全程未调用主模型，付费 API 支出 ¥0。", "",
             "| 模型 | 合法调用/20 | 主动 NO_CALL/20 | 非法/20 | BM25/调用 | 字面检索/调用 | Top-5 | Top-10 | 推理秒 | 推理+工具秒 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    def pct(n, d):
        return f"{n}/{d}（{100*n/d:.0f}%）" if d else "0/0（—）"
    for m, group in models.items():
        n = len(group)
        calls = sum(bool(r["tool_attempts"]) for r in group)
        tools = Counter(r["tool"] for r in group if r["tool_attempts"])
        vals = [m, pct(calls, n), pct(sum(r["decision"] == "no_call" for r in group), n),
                pct(sum(r["invalid"] for r in group), n), pct(tools["locagent_retrieve"], calls),
                pct(tools["search_text"], calls), pct(sum(r["hit_at_5"] for r in group), n),
                pct(sum(r["hit_at_10"] for r in group), n), f"{sum(r['model_seconds'] for r in group):.2f}",
                f"{sum(r['elapsed_seconds'] for r in group):.2f}"]
        lines.append("| " + " | ".join(vals) + " |")
    lines += ["", f"两组总墙钟用时 {wall:.2f} 秒，含源码快照核验、BM25 索引、推理、工具与落盘。每组累计秒数仅计各自的请求与工具。"
              "检索结果按首个 4 KiB 页中可见的真实文件首次出现顺序去重。未调用或无候选均计未命中。"
              "若首个返回页不足 10 个不同文件，Top-10 只评已有文件。", ""]
    for k in (5, 10):
        shifts = Counter(b[f"hit_at_{k}"] - a[f"hit_at_{k}"] for a, b in pairs)
        lines.append(f"- Top-{k} 配对：变好 {shifts[1]}，变坏 {shifts[-1]}，持平 {shifts[0]}。")
    lines += ["", "## 代表性题目", "",
              "优先覆盖非法输出和配对命中变化，再展示跳过、同工具换查询等其他差异。同类型取题单中的第一题。括号为返回页可见文件数。", "",
              "| 题号 | 基座工具与 query | GRPO 工具与 query | 基座 → GRPO Top-5 |", "|---|---|---|---|"]
    for a, b in representative(pairs):
        lines.append(f"| {a['instance_id']} | {decision_text(a)} ({len(a['returned_paths'])}) | "
                     f"{decision_text(b)} ({len(b['returned_paths'])}) | {a['hit_at_5']} → {b['hit_at_5']} |")
    lines += ["", "## 冻结题单逐题对照", "",
              "按冻结题单顺序排列。排名从 1 开始，按首轮返回页内不同文件的首次出现顺序计算。"
              "“—”表示返回页中没有金标文件，包括未执行检索的情况。", "",
              "| 题号 | 基座工具与 query | 基座首个金标排名 | GRPO 工具与 query | GRPO 首个金标排名 |",
              "|---|---|---:|---|---:|"]
    for a, b in pairs:
        lines.append(f"| {a['instance_id']} | {decision_text(a)} | {a['first_gold_rank'] or '—'} | "
                     f"{decision_text(b)} | {b['first_gold_rank'] or '—'} |")
    lines += ["", "[40 条逐题结果](per-case.jsonl) · [评分前预测](predictions.jsonl) · "
              "[封存摘要](predictions.sha256) · [运行配置](run.json)"]
    return "\n".join(lines) + "\n"


def run(asset_root, output, endpoint):
    start = monotonic()
    ids = frozen_ids()
    public = {r["instance_id"]: r for r in json.loads(verified_bytes(asset_root / DATASET / "public/tasks.json",
                                                                      LOC_PUBLIC))}
    transport = LocalChatEndpoint(endpoint, timeout=60)
    output.mkdir(exist_ok=False, parents=True)
    pred = output / "predictions.jsonl"
    with pred.open("x", encoding="utf-8") as stream:
        for i, ident in enumerate(ids):
            task = public[ident]
            source = asset_root / task["source_root"]
            snapshot = Snapshot(source, list(task["files"]))
            if dict(snapshot.hashes) != task["files"]:
                raise ValueError("snapshot_hash_mismatch")
            snapshot.e2e_source_root = source
            ranks = [CurrentRetriever(snapshot) for _ in MODELS]
            request_hashes = set()
            for j in (range(2) if i % 2 == 0 else (1, 0)):
                row = one_opening(task["problem_statement"], FileTools(snapshot, ranks[j]), transport, MODELS[j])
                row.update(instance_id=ident, base_commit=task["base_commit"], source_sha256=snapshot.identity)
                write_row(stream, row)
                request_hashes.add(row["request_sha256"])
            if len(request_hashes) != 1:
                raise ValueError("unpaired_request")
            print(f"{i + 1}/{len(ids)} pairs", flush=True)
    digest = sha256(pred.read_bytes()).hexdigest()
    (output / "predictions.sha256").write_text(digest + "\n")
    sealed = [json.loads(x) for x in verified_bytes(pred, digest).splitlines()]
    expected = {(i, m) for i in ids for m in MODELS}
    if len(sealed) != len(expected) or {(r["instance_id"], r["model"]) for r in sealed} != expected:
        raise ValueError("incomplete_cohort")
    gold = json.loads(verified_bytes(asset_root / DATASET / "scoring-only/gold.json", LOC_GOLD))
    scored = [grade(row, gold[row["instance_id"]]["files"]) for row in sealed]
    with (output / "per-case.jsonl").open("x", encoding="utf-8") as stream:
        for row in scored:
            write_row(stream, row)
    wall = monotonic() - start
    write_json(output / "run.json", dict(models=list(MODELS), cohort_sha256=COHORT_SHA256,
               expected_adapter_sha256=GRPO_ADAPTER_SHA256, wall_seconds=wall, api_cny=0,
               temperature=0, max_tokens=128, thinking=False, issue_chars=4096, page_bytes=LIMITS.page_bytes))
    (output / "report.md").write_text(report(scored, wall), encoding="utf-8")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--asset-root", type=Path, required=True)
    p.add_argument("--endpoint", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    run(args.asset_root, args.output, args.endpoint)
