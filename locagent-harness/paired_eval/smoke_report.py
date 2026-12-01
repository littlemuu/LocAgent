"""Summarize sealed live smoke results without exposing source prompts or credentials."""
from collections import Counter
import json


def smoke_report(rows):
    ordered = {}
    counts = Counter()
    samples = []
    reasons = Counter()
    for row in rows:
        ordered.setdefault(row["instance_id"], {})[row["retriever_router"]] = row
        if row["retriever_router"] != "small_model":
            continue
        invoked = iter(row["output_samples"])
        for route in row["routing"]:
            label = route["decision"]
            if label == "call":
                label = ("rewrite" if route["proposed_tool"] != route["executed_tool"]
                         or route["arguments_changed"] else "keep")
            counts[label] += 1
            if route["fallback_reason"]:
                reasons[route["fallback_reason"]] += 1
            sample = next(invoked, None) if route["invoked"] else None
            if sample:
                samples.append((row["instance_id"], route["step"], label, sample))
    lines = ["", "## 三题真实权重 smoke", "",
             "| 题号 | 组别 | Acc@5 | 首次命中轮 | 首读金标轮 | 主模型轮数 |",
             "|---|---|---:|---:|---:|---:|"]
    for task, arms in ordered.items():
        for arm in ("baseline", "small_model"):
            r = arms[arm]
            def fmt(k):
                return "—" if r[k] is None else str(r[k])
            lines.append(f"| {task} | {arm} | {fmt('acc_at_5')} | {fmt('first_hit_round')} | "
                         f"{fmt('first_gold_read_round')} | {r['steps']} |")
    lines += ["", "路由分布 " + "，".join(f"{k} {counts[k]}" for k in ("keep","rewrite","no_call","fallback")),
              "", "回退原因 " + (json.dumps(reasons, ensure_ascii=False) if reasons else "无"), "",
              "真实输出抽样（每题收集最初三次返回，优先展示不同决策）", ""]
    chosen = []
    for s in samples:
        if s[2] not in [x[2] for x in chosen]:
            chosen.append(s)
    for s in samples:
        if s[0] not in [x[0] for x in chosen]:
            chosen.append(s)
    chosen += [s for s in samples if s not in chosen]
    for ident, step, label, sample in chosen[:3]:
        lines.extend([f"{ident} 第 {step} 轮，解析决策为 `{label}`。", "",
                      "```json", json.dumps(sample, ensure_ascii=False), "```", ""])
    return "\n".join(lines).rstrip() + "\n"
