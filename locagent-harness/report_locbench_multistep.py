"""Render a local Chinese report from a sealed Loc-Bench multistep run."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from locbench_multistep import ARMS
from phase6_ledger import NANO, confirmed_cost


def render(root):
    result = json.loads((root/"summary.json").read_bytes())
    rows = json.loads((root/"per-case.json").read_bytes())
    raw = (root/"predictions.json").read_bytes()
    checksum = sha256(raw).hexdigest()
    if checksum != result["predictions_sha256"] or checksum != (root/"predictions.sha256").read_text().strip():
        raise ValueError("prediction_digest_mismatch")
    if [{k:v for k,v in r.items() if k!="acc_at_5"} for r in rows] != json.loads(raw):
        raise ValueError("scored_predictions_differ")
    state = json.loads((root/"ledger.json").read_bytes())
    paid = [c for c in state["calls"] if c["status"]=="received"]
    groups = result["groups"]
    by_session = {}
    for c in paid:
        case, arm, _ = c["context"].rsplit(":",2)
        by_session.setdefault((case,arm),[]).append(c)
    for r in rows:
        calls = by_session.get((r["instance_id"],r["strategy"]),[])
        if (len(calls)!=r["steps"] or sum(c["usage"]["total_tokens"] for c in calls)!=r["tokens"]
                or sum(c["settled_nanocny"] for c in calls)!=r["settled_nanocny"]):
            raise ValueError("case_ledger_mismatch")
    stop = result["stop"]
    n, cost = result["cases"], confirmed_cost(state)
    lines = ["# Loc-Bench 20 题多步文件定位实跑", "",
             f"共封存 {n}/60 场预测，{len(paid)} 次请求已结算，共 ¥{cost/NANO:.9f}，三组共用 ¥6 上限。"]
    if stop:
        lines += ["", f"调度在 {stop['instance_id']} 的 {stop['strategy']} 组停止，账本原因为 `{stop['reason']}`。"
                  f"未结算预留 {result['pending_requests']} 笔。表内仅统计已封存场次，未完成场次已结算的费用为 "
                  f"¥{(cost-sum(r['settled_nanocny'] for r in rows))/NANO:.9f}。未确认账单【待确认】。"]
    lines += ["", "| 策略 | 封存场数 | 文件 Acc@5（命中/可评分） | 平均步数 | 平均 token | 结算金额（元） | 触发轨迹 | 触发轮 | 超预算停机 | working_memory 写入轮 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for arm in ARMS:
        g = groups[arm]
        acc = f"{g['acc_at_5']:.1%}（{g['hits']}/{g['scored']}）" if g["scored"] else "【待确认】（0/0）"
        steps = f"{g['mean_steps']:.2f}" if g["cases"] else "—"
        tokens = f"{g['mean_tokens']:,.1f}" if g["cases"] else "—"
        lines.append(f"| {arm} | {g['cases']} | {acc} | {steps} | {tokens} | {g['settled_nanocny']/NANO:.9f} "
                     f"| {g['compressed_cases']} | {g['compressed_rounds']} | {g['context_stops']} | {g['memory_rounds']} |")
    lines += ["", "## 同题配对的文件命中变化", "",
              "| 比较 | 配对可评分题 | 变好（未命中→命中） | 变差（命中→未命中） | 不变 |",
              "|---|---:|---:|---:|---:|"]
    for arm,g in result["paired"].items():
        lines.append(f"| memory vs {arm} | {g['paired']} | {g['better']} | {g['worse']} | {g['unchanged']} |")
    lines += ["", "每个方向仅比较两组均已封存且可评分的同题预测。20 题样本小，单个命中就占完整组的 5 个百分点，"
              "组间差异可能在模型波动范围内。"]
    indexed = {(r["instance_id"], r["strategy"]): r for r in rows}
    for arm in ("none", "truncate"):
        wins_on_limit = losses_on_limit = 0
        for row in rows:
            other = indexed.get((row["instance_id"], arm))
            if row["strategy"] != "memory" or not other:
                continue
            wins_on_limit += row["acc_at_5"] == 1 and other["acc_at_5"] == 0 and other["status"] == "context_limit"
            losses_on_limit += other["acc_at_5"] == 1 and row["acc_at_5"] == 0 and row["status"] == "context_limit"
        pair = result["paired"][arm]
        if pair["better"]:
            lines.append(f"memory 对 {arm} 改善的 {pair['better']} 题中，{wins_on_limit} 题的 {arm} 在提交前超预算。")
        if pair["worse"]:
            lines.append(f"memory 对 {arm} 变差的 {pair['worse']} 题中，{losses_on_limit} 题的 memory 在提交前超预算。")
    memory = groups["memory"]
    if not memory["memory_rounds"]:
        lines += ["", "已封存的 memory 场次中 working_memory 写入为 0 轮，本批无法检验工作记忆写入对实际定位的影响。"]
    else:
        lines += ["", f"memory 写入覆盖 {sum(r['working_memory_rounds']>0 for r in rows if r['strategy']=='memory')} 题、"
                  f"{memory['memory_rounds']} 轮，三组的后续行动与工具结果可随模型回复变化。"]
    peak = max((c["usage"]["prompt_tokens"] for c in paid),default=None)
    completion = max((c["usage"]["completion_tokens"] for c in paid),default=None)
    max_pages, max_evidence, local_max = 0,0,0
    by_case = {(row["instance_id"], row["strategy"]): row for row in rows}
    for path in root.glob("*/*/session.jsonl"):
        compressed_steps = set()
        written = sent = evidence = 0
        local_count = None
        with path.open() as stream:
            for line in stream:
                row = json.loads(line)
                if row["event"]=="compression":
                    compressed_steps.add(row["step"])
                if row["event"]=="tool_result":
                    evidence += row["bytes"]
                    if row["bytes"] > result["limits"]["page_bytes"] or row["cumulative_bytes"] != evidence:
                        raise ValueError("tool_page_accounting_mismatch")
                    max_pages=max(max_pages,row["bytes"])
                    max_evidence=max(max_evidence,row["cumulative_bytes"])
                if row["event"]=="request":
                    if local_count is None or local_count > result["input_ceiling"]:
                        raise ValueError("outgoing_request_missing_or_exceeds_preflight")
                    sent += 1
                    written += any(m.get("name") == "working_memory" for m in row["body"]["messages"])
                    if row["body"]["max_tokens"] != result["limits"]["max_output_tokens"]:
                        raise ValueError("output_ceiling_mismatch")
                    local_max=max(local_max,local_count)
                    local_count = None
                if row["event"]=="token_count":
                    local_count=row["input_tokens"]
        if sent > result["limits"]["max_requests"] or evidence > result["limits"]["source_bytes"]:
            raise ValueError("session_limits_exceeded")
        scored = by_case.get((path.parents[1].name, path.parent.name))
        if scored and (sent, written, len(compressed_steps), evidence) != (
                scored["steps"], scored["working_memory_rounds"], scored["compression_rounds"], scored["evidence_bytes"]):
            raise ValueError("journal_result_mismatch")
    lines += ["", "## 运行与评分口径", "",
              f"- 名单在独立集 78 题中按事先约定的哈希取前 20 题，SHA-256 为 `{result['cohort_sha256']}`。三组按题轮换顺序，使用相同公开题面、按文件哈希验证的基础快照、BM25 检索器和只读工具。",
              "- 各场最多 12 次请求（含 finish），允许提前提交，每次最多输出 2,048 token。每页证据最多 4 KiB，每场累计最多 96 KiB，最多调用 64 次只读工具。保留最近 3 轮，超过 8,192 输入预算且无法压缩时在发送前停机。",
              "- 发送前在本机用与 deepseek-flash 对应的 Flash-1017 官方词表和非思考模式模板，连同工具定义计数，并为服务端封装预留 64 + 2 × 消息数个 token。"
              "使用上一批 Loc-Bench 309 次请求做本地比对时，未加余量的模板计数与回执相差 −9 至 +9 token。"
              "费率沿用报告冻结的高峰、非高峰和缓存费率，金额按每笔实际 usage 回执逐笔结算。[官方模型版本](https://api-docs.deepseek.com/quick_start/pricing/) · [固定版词表与模板](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017/tree/08c8657f02291e11b6f6b63e0e16014f8e748518)",
              f"- 实测已发送请求的本地计数（含余量）最高 {local_max:,}；回执输入最高 {peak if peak is not None else '【待确认】'}，"
              f"输出最高 {completion if completion is not None else '【待确认】'}。单页实际最大 {max_pages:,} B，单场累计实际最大 {max_evidence:,} B。",
              "- 平均步数为每场已结算请求数，平均 token 为每场输入与输出 token 之和，均含超预算停机场次。"
              "触发轮按发生过实际缩短的请求轮去重，含发送前拦下的轮次。工作记忆按实际发送的请求中含该消息的轮数计。",
              "- 全部可用预测合并封存、写入 SHA-256 后才读取评分专用金标。文件排名去重后前五至少命中一个金标即计 1；"
              "超预算且没有提交预测的场次计未命中。仅在原评分器无金标时排除该题。",
              f"- 预测封存 SHA-256 为 `{checksum}`。",
              "", "[逐场结果](per-case.json) · [汇总与配对统计](summary.json) · [封存预测](predictions.json) · [共享账本](ledger.json)"]
    lines += ["", "## 复现入口", "",
              "从仓库根目录用下列命令启动新批次。凭证参数只传本机 0600 文件的路径。"
              "tokenizer 目录需包含上文固定版本的 tokenizer.json 与 chat_template.jinja，程序会核验两份文件的 SHA-256。", "",
              "```sh", "e2e-preparation-v1/.venv/bin/python -B locagent-harness/eval_locbench_multistep.py "
              "--credentials \"$CREDENTIALS\" --limit-cny 6 --tokenizer \"$TOKENIZER_DIR\" --output \"$NEW_RUN_DIR\"",
              "```"]
    if not stop and (len(paid)!=sum(r["steps"] for r in rows) or result["pending_requests"] or
                     cost!=sum(r["settled_nanocny"] for r in rows)):
        raise ValueError("batch_ledger_mismatch")
    return "\n".join(lines)+"\n"


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    root=parser.parse_args().root
    (root/"report.md").write_text(render(root))
