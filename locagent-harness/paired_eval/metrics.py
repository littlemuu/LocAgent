"""Accumulate observation-only metrics. Score only after the predictions are sealed."""
from collections import Counter
from hashlib import sha256
import json
from statistics import mean

ARMS = ("baseline", "small_model")
HIT_TOOLS = {"locagent_retrieve", "search_text", "read_file"}


class CaseEvents:
    """The harness can emit full prompts. Only counters and public paths survive here."""
    def __init__(self, secrets=()):
        self.secrets = secrets
        self.calls = self.duplicates = self.invalid = 0
        self.signatures = set()
        self.evidence = {}
        self.reasons = Counter()
        self.decisions = Counter()
        self.routing = []
        self.small_usage = []
        self.reads = 0

    def append(self, event):
        if event["event"] == "tool_attempt":
            self.calls += 1
            signature = json.dumps([event["name"], event["arguments"]], sort_keys=True,
                                   ensure_ascii=False, separators=(",", ":"))
            digest = sha256(signature.encode()).digest()
            self.duplicates += digest in self.signatures
            self.signatures.add(digest)
            self.invalid += int(event["invalid"])
            if event["delivered"] and event["name"] in HIT_TOOLS:
                is_read = event["name"] == "read_file"
                if is_read and event["paths"]:
                    self.reads += 1
                for path in event["paths"]:
                    arrival = self.evidence.setdefault(path, {"first": event["step"], "read": None})
                    if is_read and arrival["read"] is None:
                        arrival["read"] = event["step"]
        elif event["event"] == "router_decision":
            self.decisions[event["decision"]] += 1
            self.routing.append({k: event[k] for k in (
                "step", "proposed_tool", "executed_tool", "arguments_changed",
                "decision", "fallback_reason", "invoked") if k in event})
            if event["fallback_reason"] is not None:
                self.reasons[event["fallback_reason"]] += 1
            self.invalid += int(event["invalid"])
            if event["invoked"]:
                self.small_usage.append(event)

    def prediction(self, result, receipts):
        main = model_usage([dict(**r["usage"], latency_ms=r["elapsed_seconds"] * 1000) for r in receipts],
                           sum(r["settled_nanocny"] for r in receipts) / 1e9)
        return dict(status=result["status"], files=result["files"], steps=result["steps"],
                    tool_call_count=self.calls, duplicate_call_count=self.duplicates,
                    duplicate_call_rate=self.duplicates / self.calls if self.calls else 0.0,
                    invalid_call_count=self.invalid, fallback_count=self.reasons.total(),
                    fallback_reason=dict(self.reasons), router_decisions=dict(self.decisions),
                    routing=self.routing,
                    verified_read_count=self.reads, evidence_rounds=self.evidence,
                    main_model=main, small_model=model_usage(self.small_usage, 0.0))


def model_usage(calls, cost):
    def total(field):
        values = [c.get(field) for c in calls]
        return None if None in values else sum(values)
    return dict(calls=len(calls), prompt_tokens=total("prompt_tokens"),
                completion_tokens=total("completion_tokens"),
                missing_usage_calls=sum(c.get("prompt_tokens") is None or c.get("completion_tokens") is None
                                        for c in calls),
                latency_ms=round(sum(c["latency_ms"] for c in calls), 3), estimated_api_cny=round(cost, 9))


def score(row, gold, metrics):
    evidence = row["evidence_rounds"]
    ranks = metrics(row["files"], gold, (5,))
    return dict(row, acc_at_5=ranks[5]["acc"] if ranks else None,
                first_hit_round=min((evidence[p]["first"] for p in gold if p in evidence), default=None),
                first_gold_read_round=min((evidence[p]["read"] for p in gold if p in evidence
                                           and evidence[p]["read"] is not None), default=None))


def report(rows, execution):
    lines = ["# Loc-Bench 文件定位配对对照", "",
             ("离线演练使用脚本模型。命中数和延迟仅用于核查链路，API 实付 0 元。" if execution == "dry-run"
              else "正式运行使用冻结的逐请求费率估算主模型费用。自托管 GPU 租金另计。"), "",
             "| 组别 | 题数 | Acc@5 命中/可评分 | 首次命中平均轮次（命中题数） | 工具调用 | 重复率 | 非法 | 回退 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    groups = {arm: [r for r in rows if r["retriever_router"] == arm] for arm in ARMS}
    model_rows = []
    reasons = []
    for arm, group in groups.items():
        if not group:
            continue
        hits = [r["acc_at_5"] for r in group if r["acc_at_5"] is not None]
        rounds = [r["first_hit_round"] for r in group if r["first_hit_round"] is not None]
        first = f"{mean(rounds):.2f}（{len(rounds)}）" if rounds else "—（0）"
        calls = sum(r["tool_call_count"] for r in group)
        rate = sum(r["duplicate_call_count"] for r in group) / calls if calls else 0
        invalid = sum(r["invalid_call_count"] for r in group)
        counts = sum((Counter(r["fallback_reason"]) for r in group), Counter())
        reasons.append(f"- {arm} 回退分布 " + (", ".join(f"{k} × {v}" for k, v in sorted(counts.items())) or "无"))
        lines.append(f"| {arm} | {len(group)} | {sum(hits)}/{len(hits)} | {first} | {calls} | "
                     f"{rate:.1%} | {invalid} | {counts.total()} |")
        for model in ("main_model", "small_model"):
            usage = [r[model] for r in group]
            def tokens(field):
                return "未知" if any(u[field] is None for u in usage) else str(sum(u[field] for u in usage))
            model_rows.append(f"| {arm} | {model} | {sum(u['calls'] for u in usage)} | {tokens('prompt_tokens')} | "
                              f"{tokens('completion_tokens')} | {sum(u['latency_ms'] for u in usage):.1f} | "
                              f"{sum(u['estimated_api_cny'] for u in usage):.6f} |")
    lines += ["", "| 组别 | 模型 | 请求 | 输入 token | 输出 token | 累计延迟 ms | API 费用估计（元） |",
              "|---|---|---:|---:|---:|---:|---:|", *model_rows, "", *reasons]
    if groups["small_model"]:
        decisions = sum((Counter(r["router_decisions"]) for r in groups["small_model"]), Counter())
        lines.append(f"- 小模型组共有 {decisions.total()} 次路由机会，采用 {decisions['call']} 次检索，"
                     f"主动跳过 {decisions['no_call']} 次，回退 {decisions['fallback']} 次。")
    if all(groups.values()):
        scores = {arm: {r["instance_id"]: r["acc_at_5"] for r in group if r["acc_at_5"] is not None}
                  for arm, group in groups.items()}
        delta = Counter(scores["small_model"][i] - scores["baseline"][i]
                        for i in scores["baseline"].keys() & scores["small_model"].keys())
        lines += ["", f"两组均可评分的同题共 {delta.total()} 对。加入小模型后，"
                      f"{delta[1]} 题从未命中变为命中，{delta[-1]} 题从命中变为未命中，{delta[0]} 题持平。"]
    return "\n".join(lines) + "\n"
