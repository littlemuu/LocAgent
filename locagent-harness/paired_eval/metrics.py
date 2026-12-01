"""Accumulate observation-only metrics. Score only after the predictions are sealed."""
from collections import Counter
from hashlib import sha256
from html import escape
import json
import re
from statistics import mean

from session_store import safe

ARMS = ("baseline", "small_model")
HIT_TOOLS = {"locagent_retrieve", "search_text", "read_file"}


class CaseEvents:
    """Keep counters, delivered paths and redacted first-turn search proposals."""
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
        self.small_opening = None
        self.main_searches = []

    def search_fields(self, event):
        query = event["query"]
        if isinstance(query, str):
            query = re.sub(r"hf_[A-Za-z0-9]+", "[redacted]", safe(query, self.secrets))
        else:
            query = None
        return {"name": event["name"], "query": query}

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
        elif event["event"] == "main_opening_search":
            self.main_searches.append(self.search_fields(event))
        elif event["event"] in ("router_decision", "blind_opening"):
            if event["event"] == "blind_opening":
                self.small_opening = dict(self.search_fields(event), paths=event["paths"],
                                          decision=event["decision"], fallback_reason=event["fallback_reason"])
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
                    routing=self.routing, small_model_first_turn=self.small_opening,
                    main_first_turn_searches=self.main_searches,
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
    opening_hit = None
    if gold and row.get("retriever_router") == "blind_first_turn":
        opening = row["small_model_first_turn"]
        if opening is None:
            raise ValueError("missing blind opening event")
        opening_hit = int(opening["decision"] == "call" and bool(set(opening["paths"]).intersection(gold)))
    return dict(row, acc_at_5=ranks[5]["acc"] if ranks else None, small_model_first_turn_hit=opening_hit,
                first_hit_round=min((evidence[p]["first"] for p in gold if p in evidence), default=None),
                first_gold_read_round=min((evidence[p]["read"] for p in gold if p in evidence
                                           and evidence[p]["read"] is not None), default=None))


def report(rows, execution):
    lines = ["# Loc-Bench 文件定位配对对照", "",
             ("离线演练使用脚本模型。命中数和延迟仅用于核查链路，API 实付 0 元。" if execution == "dry-run"
              else "正式运行使用冻结的逐请求费率估算主模型费用。自托管 GPU 租金另计。"), "",
             "| 组别 | 题数 | Acc@5 命中/可评分 | 首次命中平均轮次（命中题数） | 工具调用 | 重复率 | 非法 | 回退 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    treatment = "blind_first_turn" if any(r["retriever_router"] == "blind_first_turn" for r in rows) else "small_model"
    groups = {arm: [r for r in rows if r["retriever_router"] == arm] for arm in ("baseline", treatment)}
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
    if groups[treatment]:
        decisions = sum((Counter(r["router_decisions"]) for r in groups[treatment]), Counter())
        lines.append(f"- 小模型组共有 {decisions.total()} 次路由机会，采用 {decisions['call']} 次检索，"
                     f"主动跳过 {decisions['no_call']} 次，回退 {decisions['fallback']} 次。")
    if all(groups.values()):
        scores = {arm: {r["instance_id"]: r["acc_at_5"] for r in group if r["acc_at_5"] is not None}
                  for arm, group in groups.items()}
        delta = Counter(scores[treatment][i] - scores["baseline"][i]
                        for i in scores["baseline"].keys() & scores[treatment].keys())
        lines += ["", f"两组均可评分的同题共 {delta.total()} 对。加入小模型后，"
                      f"{delta[1]} 题从未命中变为命中，{delta[-1]} 题从命中变为未命中，{delta[0]} 题持平。"]
    if treatment == "blind_first_turn":
        lines.extend(blind_comparison(groups))
    return "\n".join(lines) + "\n"


def display_search(call):
    if not call.get("name"):
        return "—"
    query = json.dumps(call["query"], ensure_ascii=False)
    literal = escape(query, quote=False).replace("|", "&#124;").replace("`", "&#96;")
    return f"{call['name']} <code>{literal}</code>"


def blind_comparison(groups):
    base = {row["instance_id"]: row for row in groups["baseline"]}
    blind = groups["blind_first_turn"]
    hits = [r["small_model_first_turn_hit"] for r in blind if r["small_model_first_turn_hit"] is not None]
    lines = ["", "## 独立首轮检索", "", f"小模型返回的首轮证据直接命中金标 {sum(hits)}/{len(hits)} 题。"
             "第 0 轮为首轮注入，第 1 轮起为主模型请求。— 表示无数据或未命中。",
             "", "| 题号 | Baseline 第 1 轮检索提案（按顺序） | 小模型独立工具与 query | 决策 / 原因 | 首轮命中 |",
             "|---|---|---|---|---:|"]
    for r in blind:
        ident = r["instance_id"]
        opening = r["small_model_first_turn"]
        searches = base.get(ident, {}).get("main_first_turn_searches", [])
        proposed = "<br>".join(map(display_search, searches)) or "—"
        reason = opening["fallback_reason"]
        decision = opening["decision"] + (f" / {reason}" if reason else "")
        hit = r["small_model_first_turn_hit"]
        lines.append(f"| {ident} | {proposed} | {display_search(opening)} | {decision} | "
                     f"{hit if hit is not None else '—'} |")
    lines += ["", "| 题号 | 组别 | Acc@5 | 首次命中轮 | 首读金标轮 | 主模型轮数 | 非法 | 回退 | API 费（元） |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for treatment in blind:
        for r in (base.get(treatment["instance_id"]), treatment):
            if r is None:
                continue
            values = [r[k] if r[k] is not None else "—" for k in
                      ("acc_at_5", "first_hit_round", "first_gold_read_round", "steps",
                       "invalid_call_count", "fallback_count")]
            cost = sum(r[m]["estimated_api_cny"] for m in ("main_model", "small_model"))
            lines.append(f"| {r['instance_id']} | {r['retriever_router']} | " +
                         " | ".join(map(str, values)) + f" | {cost:.6f} |")
    return lines
