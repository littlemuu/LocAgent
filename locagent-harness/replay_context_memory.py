"""Offline, teacher-forced replay of the phase6 R1 repair trajectories."""
import argparse
from collections import Counter as Counts
from concurrent.futures import ProcessPoolExecutor
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import sys

from context_budget import Budget, Counter, STRATEGIES, packed
from diagnostics import DIAGNOSTIC, strings
from working_memory import NAME, extract

HOME = Path(__file__).resolve().parent
BATCH = HOME / "runs/phase6/formal-cloud-20261124/locagent-harness/runs/phase6/formal"
LABELS = HOME.parent / "docs/phase7-failure-table.csv"
BUDGETS = (4096, 8192, 16384)
ARMS = ("none", *STRATEGIES)
KEEP = 3


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system"}:
        raise RuntimeError("Offline replay forbids network and external commands")


class RoundCount:
    """All candidates within this round share the same tool schema."""
    def __init__(self, counter):
        self.counter, self.cache = counter, {}
        self.keys = {}

    @property
    def source(self):
        return self.counter.source

    def __call__(self, body):
        parts = []
        for message in body["messages"]:
            key = id(message)
            if key not in self.keys:
                self.keys[key] = (message, packed(message))
            parts.append(self.keys[key][1])
        key = (packed(body["tools"]), *parts)
        if key not in self.cache:
            self.cache[key] = self.counter(body)
        return self.cache[key]


def visible(message):
    chunks = list(strings(message.get("content")))
    for call in message.get("tool_calls", []):
        chunks.extend(strings(call["function"]))
    return message["role"], "\n".join(chunks)


def replay_case(directory):
    sys.addaudithook(offline)
    meta = json.loads((directory / "metrics.json").read_bytes())
    ids, pool, rounds = {}, [], []
    def view(body):
        indices = []
        for msg in body["messages"]:
            key = packed(msg)
            if key not in ids:
                ids[key] = len(pool)
                pool.append(visible(msg))
            indices.append(ids[key])
        return tuple(indices)

    counter = None
    audit = sha256()
    responses = 0
    with (directory / "session.jsonl").open("rb") as log:
        for line in log:
            audit.update(line)
            row = json.loads(line)
            responses += row["event"] == "response"
            if row["event"] != "request":
                continue
            if row["instance_id"] != directory.name or row["step"] != len(rounds) + 1:
                raise ValueError("Missing or unordered request")
            body = row["body"]
            if counter is None:
                counter = Counter(body["model"])
            count = RoundCount(counter)
            turn = dict(before=count(body), original=view(body), candidates={}, midpoint={}, memory_budgets=set())
            for tokens in BUDGETS:
                for arm in ARMS:
                    changes = []
                    def event(kind, **fields):
                        if kind == "compression":
                            changes.append(fields["after_tokens"])
                    key = tokens, arm
                    def after_tools(intermediate):
                        turn["midpoint"][key] = view(intermediate)
                    result, after = Budget(count, arm, tokens, KEEP).preview(body, event, after_tools)
                    if arm == "memory" and any(m.get("name") == NAME for m in result["messages"]):
                        turn["memory_budgets"].add(tokens)
                    turn["candidates"][tokens, arm] = (after, bool(changes), view(result))
            rounds.append(turn)
    if (meta["arm"] != "R1" or meta["instance_id"] != directory.name or
            len(rounds) != meta["steps"] or responses != meta["confirmed_requests"]):
        raise ValueError("Incomplete R1 trajectory")
    return directory.name, pool, rounds, responses, audit.hexdigest(), counter.source


def patch_paths(patch):
    paths = set()
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            old, new = shlex.split(line)[2:]
            if not old.startswith("a/") or not new.startswith("b/"):
                raise ValueError("Unexpected patch header")
            paths.update((old[2:], new[2:]))
    if patch.strip() and not paths:
        raise ValueError("Missing patch paths")
    return paths


def path_pattern(names, basename=False):
    if not names:
        return None
    prefix = r"(?<![\w.-])" if basename else r"(?<![\w./-])(?:/testbed/|\./|[ab]/)?"
    alternatives = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(prefix + "(" + alternatives + r")(?![\w/-]|\.[\w.-])")


def facts(pool, gold, files):
    paths = path_pattern(gold)
    names = path_pattern({Path(f).name for f in files}, basename=True)
    result = []
    for role, text in pool:
        lines = {line.strip() for line in text.splitlines() if DIAGNOSTIC.search(line.strip())}
        result.append((set(paths.findall(text)) if paths else set(),
                       set(names.findall(text)) if names else set(), lines,
                       lines if role == "tool" else set()))
    return result


KINDS = ("gold_path", "patch_filename", "error_line")


def evidence(indices, features, *, original):
    groups = [set(), set(), set()]
    for i in indices:
        for group, col in zip(groups, (0, 1, 3 if original else 2)):
            group.update(features[i][col])
    return groups


def retention(before, after):
    return {k: (len(b), len(b & a)) for k, b, a in zip(KINDS, before, after)}


def stage_losses(before, intermediate, final):
    counts = {}
    for i, k in ((0, "gold_path"), (2, "error_line")):
        removed = before[i] - intermediate[i]
        counts[k + "_tool_lost"] = len(removed)
        counts[k + "_history_lost"] = len((before[i] & intermediate[i]) - final[i])
        counts[k + "_restored"] = len(removed & final[i])
        counts[k + "_net_lost"] = len(before[i] - final[i])
    return counts


def add_round(stats, pre, post, limit, triggered, retained):
    stats.update(rounds=1, triggered_rounds=int(triggered), tokens_before=pre, tokens_after=post,
                 over_before=int(pre > limit), over_after=int(post > limit),
                 triggered_over_after=int(triggered and post > limit))
    for k, (seen, kept) in retained.items():
        stats[k+"_seen"] += seen
        stats[k+"_kept"] += kept
        if triggered:
            stats[k+"_triggered_seen"] += seen
            stats[k+"_triggered_kept"] += kept


def derived(stats):
    row = dict(stats, compression_rate=1-stats["tokens_after"]/stats["tokens_before"])
    for k in KINDS:
        for suffix in ("", "_triggered"):
            base = k+suffix
            seen = stats[base+"_seen"]
            row[base+"_seen"] = seen
            row[base+"_kept"] = stats[base+"_kept"]
            row[base+"_retention"] = stats[base+"_kept"]/seen if seen else None
    return row


def score(replayed, arm_dir, label_file, viewer_details=None):
    # Labels and final patches are opened only after ALL candidate contexts have been fixed.
    with label_file.open() as f:
        labels = {r["instance_id"]: r for r in csv.DictReader(f) if r["arm"] == "R1"}
    if set(labels) != {r[0] for r in replayed} or sum(r["resolved"] == "True" for r in labels.values()) != 25:
        raise ValueError("Expected the official R1 25/50 cohort")
    totals, cases = {}, []
    for ident, pool, rounds, responses, digest, source in replayed:
        label = labels[ident]
        prediction = json.loads((arm_dir / ident / "prediction.json").read_bytes())
        files = patch_paths(prediction["model_patch"])
        if (prediction["instance_id"] != ident or files != set(json.loads(label["predicted_files"])) or
                int(label["api_requests"]) != responses or int(label["steps"]) != len(rounds)):
            raise ValueError("Scoring and replay inputs differ for " + ident)
        gold = json.loads(label["gold_files"])
        features = facts(pool, gold, files)
        statistics = {}
        if viewer_details is not None:
            from viewer_redact import clean
            anchors, display_rounds = {}, []
            def references(groups):
                return [[anchors.setdefault(item, len(anchors)) for item in sorted(group)] for group in groups]
        for turn in rounds:
            before = evidence(turn["original"], features, original=True)
            if viewer_details is not None:
                display = dict(before=turn["before"], seen=references(before), budgets={})
                display_rounds.append(display)
            # Multiple arms share tool-stage contexts; score identical views once.
            cache = {}
            def scored(indices):
                if indices not in cache:
                    cache[indices] = evidence(indices, features, original=False)
                return cache[indices]
            for key, (after, changed, indices) in turn["candidates"].items():
                stats = statistics.setdefault(key, Counts())
                final = scored(indices)
                middle = scored(turn["midpoint"].get(key, turn["original"]))
                stats.update(stage_losses(before, middle, final))
                stats["working_memory_rounds"] += int(key[1] == "memory" and key[0] in turn["memory_budgets"])
                if viewer_details is not None and key[1] in ("truncate", "memory"):
                    kept_items = [b & a for b, a in zip(before, final)]
                    display["budgets"].setdefault(key[0], {})[key[1]] = dict(
                        after=after, compressed=changed, kept=references(kept_items))
                kept = retention(before, final)
                add_round(stats, turn["before"], after, key[0], changed, kept)
        if viewer_details is not None:
            viewer_details.append(dict(instance_id=ident, trajectory_sha256=digest, anchors=clean(list(anchors)),
                                       rounds=display_rounds))
        variants = []
        for (limit, arm), stats in statistics.items():
            stats.update(trajectories=1, triggered_trajectories=int(stats["triggered_rounds"] > 0))
            totals.setdefault((limit, arm), Counts()).update(stats)
            variants.append(dict(budget=limit, strategy=arm, **derived(stats)))
        cases.append(dict(instance_id=ident, trajectory_sha256=digest, tokenizer=source, rounds=len(rounds),
                          original_api_responses=responses, gold_files=len(gold), patch_files=len(files),
                          variants=variants))
    return cases, [dict(budget=k[0], strategy=k[1], **derived(v)) for k,v in totals.items()]


def appendix(replayed, arm_dir):
    from session_store import safe

    # Draw from all diagnostic-triggered rounds, independent of scores or labels.
    by_id = {record[0]: record for record in replayed}
    used_cases, samples = set(), []
    for limit, quota in zip(BUDGETS, (7, 7, 6)):
        candidates = []
        for ident, _, rounds, *_ in replayed:
            for step, turn in enumerate(rounds, 1):
                after, changed, _ = turn["candidates"][limit, "diagnostic"]
                if changed:
                    rank = sha256(f"diag-appendix-v1/{limit}/{ident}/{step}".encode()).digest()
                    candidates.append((rank, ident, step, after))
        selected = 0
        for _, ident, step, after in sorted(candidates):
            if ident not in used_cases:
                used_cases.add(ident)
                samples.append((limit, ident, step, after))
                selected += 1
                if selected == quota:
                    break
        if selected != quota:
            raise ValueError("Insufficient distinct triggered trajectories for appendix")

    sensitive = re.compile(r"(?i)credential|password|passwd|secret|api.?key|authorization|"
                           r"bearer|private.key|access.token|-----BEGIN|[A-Za-z0-9_+/=-]{32,}")
    metadata = {"stdout", "stderr", "exit_code", "elapsed_seconds", "[diagnostics]", "[truncated]"}
    def excerpt_lines(message, anchors):
        text = safe(visible(message)[1])
        lines = [line for line in text.splitlines() if line.strip() and line.strip() not in metadata
                 and not re.fullmatch(r"[\s\d.]+", line) and not sensitive.search(line)]
        matching = [line for line in lines if line.strip() in anchors]
        diagnostic = [line for line in lines if DIAGNOSTIC.search(line.strip())]
        chosen = (matching or diagnostic or lines)[:3]
        return "\n".join("    " + (line[:160] + "…" if len(line) > 160 else line) for line in chosen
                         ) or "    （无可展示摘行）"

    lines = ["## 附录 · 20 个实际触发轮", "",
             "在 diagnostic 实际触发的轮次中，按预算分层，以固定哈希排序抽取 7 / 7 / 6 轮，每条轨迹最多入选一次。"
             "轮内选一个发生变化的旧工具结果，优先展示带诊断行的结果。每侧最多摘三行，优先选同一诊断锚点；长行与敏感片段经过省略。"
             "若工具消息已并入早期对话摘要，压缩后栏展示实际摘要中的可见内容。token 数为整轮输入。"]
    for number, (limit, ident, step, expected) in enumerate(samples, 1):
        with (arm_dir / ident / "session.jsonl").open("rb") as stream:
            body = next(r["body"] for r in map(json.loads, stream) if r["event"] == "request" and r["step"] == step)
        count = RoundCount(Counter(body["model"]))
        candidate, after = Budget(count, "diagnostic", limit, KEEP).preview(body, lambda *_a, **_kw: None)
        if after != expected:
            raise ValueError("Appendix replay differs from scored round")
        tools = {m["tool_call_id"]: m for m in candidate["messages"] if m["role"] == "tool"}
        history = next((m for m in candidate["messages"] if m["role"] == "user"
                        and m["content"].startswith("[Earlier turns truncated]")), None)
        pairs = []
        for msg in body["messages"]:
            if msg["role"] == "tool":
                post = tools.get(msg["tool_call_id"], history)
                if post is not None and post != msg:
                    anchors = {l.strip() for l in visible(msg)[1].splitlines() if DIAGNOSTIC.search(l.strip())}
                    pairs.append((msg, post, anchors))
        if pairs:
            old, new, anchors = next((p for p in pairs if p[2]), pairs[0])
        else:
            # A whole-turn replacement may remove only earlier non-tool messages.
            old = body["messages"][2]
            new, anchors = history, set()
        _, pool, turns, *_ = by_id[ident]
        turn = turns[step-1]
        features = facts(pool, (), ())
        original_errors = evidence(turn["original"], features, original=True)[2]
        counts = {}
        for arm in ("truncate", "diagnostic"):
            indices = turn["candidates"][limit, arm][2]
            counts[arm] = len(original_errors & evidence(indices, features, original=False)[2])
        comparison = (f"整轮可见的 {len(original_errors)} 条不同诊断行中，truncate 留下 {counts['truncate']} 条，"
                      f"diagnostic 留下 {counts['diagnostic']} 条。") if original_errors else "整轮原始工具输出无规则命中的诊断行。"
        lines += ["", f"### {number}. {ident} · 第 {step} 轮 · 预算 {limit:,}", "",
                  f"整轮 {count(body):,} → {after:,} token。{comparison}", "", "压缩前摘行", "",
                  excerpt_lines(old, anchors), "",
                  "压缩后摘行" + ("（早期对话摘要）" if new is history else "（工具结果）"), "",
                  excerpt_lines(new, anchors)]
    return "\n".join(lines)+"\n"


def memory_appendix(replayed, arm_dir):
    from session_store import safe

    sensitive = re.compile(r"(?i)credential|password|passwd|secret|api.?key|authorization|bearer|"
                           r"private.key|access.token|-----BEGIN|\[redacted\]|[A-Za-z0-9_+/=-]{32,}")
    lines = ["## 附录 · 10 个 working_memory 前后样例", "",
             "按 4k / 8k / 16k 分层抽取 4 / 3 / 3 轮，按固定哈希排序，每题最多一轮。"
             "每组摘录来自同一条被替换的历史消息和实际送入候选上下文的记忆条目。"
             "优先轮换展示不同类型；仅使用可安全展示的摘行，长行以省略号结尾。测试条目的 shell exit 是整条 shell 命令的退出码，管道中的测试结果以可见输出为依据。"]
    used, displayed = set(), set()
    for limit, quota in zip(BUDGETS, (4, 3, 3)):
        choices = [(ident, step, turn) for ident, _, turns, *_ in replayed
                   for step, turn in enumerate(turns, 1) if limit in turn["memory_budgets"]]
        choices.sort(key=lambda row: sha256(f"memory-v1/{limit}/{row[0]}/{row[1]}".encode()).digest())
        taken = 0
        for ident, step, turn in choices:
            if ident in used:
                continue
            with (arm_dir / ident / "session.jsonl").open("rb") as stream:
                body = next(r["body"] for r in map(json.loads, stream) if r["event"] == "request" and r["step"] == step)
            count = RoundCount(Counter(body["model"]))
            candidate, after = Budget(count, "memory", limit, KEEP).preview(body, lambda *a, **kw: None)
            assert after == turn["candidates"][limit, "memory"][0]
            note = candidate["messages"][2]
            assert note.get("name") == NAME
            kept = {(e["kind"], e["value"]) for e in json.loads(note["content"])[NAME]}
            original = body["messages"]
            end = [i for i, m in enumerate(original) if m["role"] == "assistant"][-KEEP]
            old = original[2:end]
            pairs = [(i,k,v) for i,k,v in extract(old) if (k,v) in kept and not sensitive.search(v)]
            pairs.sort(key=lambda p: p[1] in displayed)
            for i, kind, value in pairs:
                message = old[i]
                source = visible(message)[1]
                if message["role"] == "tool":
                    call = next((c for m in old[:i] for c in m.get("tool_calls", [])
                                 if c["id"] == message.get("tool_call_id")), None)
                    if call:
                        source = visible({"role": "assistant", "tool_calls": [call]})[1] + "\n" + source
                needle = value.split(" → shell exit ", 1)[0].splitlines()[0].strip()
                source = safe(source)
                source_lines = source.splitlines()
                position = next((n for n, line in enumerate(source_lines)
                                 if needle in line and not sensitive.search(line)), None)
                if position is not None:
                    matches = [line for line in source_lines[max(0, position-1):position+3]
                               if line.strip() and not sensitive.search(line)]
                    break
            else:
                continue
            used.add(ident)
            displayed.add(kind)
            taken += 1
            def shorten(line):
                return line[:200] + ("…" if len(line) > 200 else "")
            lines += ["", f"### {len(used)}. {ident} · 第 {step} 轮 · {limit:,} token", "",
                      f"整轮 {turn['before']:,} → {after:,} token，原始第 {i+3} 条消息及关联调用摘行", "",
                      *("    " + shorten(line) for line in matches), "", f"working_memory 中的 {kind} 条目", ""]
            lines.extend("    " + shorten(line) for line in value.splitlines()[:8])
            if len(value.splitlines()) > 8:
                lines.append("    …")
            if taken == quota:
                break
        if taken != quota:
            raise ValueError("Insufficient safe working-memory examples")
    return "\n".join(lines) + "\n"


def report(cases, summary):
    steps = sum(r["rounds"] for r in cases)
    responses = sum(r["original_api_responses"] for r in cases)
    lines = [
        "# holdout50 修复轨迹的离线上下文回放",
        "",
        f"对象为 phase6 正式 R1 的全部 {len(cases)} 条轨迹，历史官方成绩为 25/50。"
        f"共回放 {steps:,} 个请求轮，含原实验已发送的 {responses:,} 轮和被发送前预算检查拦下的 {steps-responses} 轮。"
        "本次模型 API 调用、Docker 启动和 API 花费均为零。",
        "",
        "上一批 768 场定位评测的单次输入最高为 10,119 token，低于最低预算 16,384。"
        "**未触发压缩，组间差异属于模型波动**。原结果表保留在[定位评测报告](../context-memory.md)，不能作为压缩效果证据。",
        "",
        "## 全体轮次",
        "",
        "| 预算 | 策略 | 触发轨迹 / 50 | 触发轮 / 1,247 | 压缩前 token | 压缩后 token | 压缩率 | 处理后仍超预算轮 | 金标路径保留 | 报错行保留 | 补丁文件名保留 |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in summary:
        lines.append(f"| {r['budget']:,} | {r['strategy']} | {r['triggered_trajectories']} | {r['triggered_rounds']} "
                     f"| {r['tokens_before']:,} | {r['tokens_after']:,} | {r['compression_rate']:.2%} | {r['over_after']} "
                     f"| {r['gold_path_retention']:.2%} | {r['error_line_retention']:.2%} | {r['patch_filename_retention']:.2%} |")
    lines += [
        "",
        "处理后仍超预算的轮次只代表离线候选。全体轮次的保留率也包含无需缩短的输入；下表单独列出实际触发轮次。",
        "",
        "## 仅看发生实际压缩的轮次",
        "",
        "每格为保留率（保留项数 / 压缩前可见项数）。不同策略的触发轮集合可以不同。none 无触发轮，三项均不适用。",
        "",
        "| 预算 | 策略 | 触发轮数 | 处理后仍超预算轮 | 金标路径 | 报错 / Traceback 行 | 最终补丁文件名 |",
        "|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in summary:
        cells = []
        for k in ("gold_path", "error_line", "patch_filename"):
            n, d = (r[f"{k}_triggered_{field}"] for field in ("kept", "seen"))
            cells.append(f"{n/d:.2%}（{n:,}/{d:,}）" if d else "不适用")
        lines.append(f"| {r['budget']:,} | {r['strategy']} | {r['triggered_rounds']} | {r['triggered_over_after']} | "
                     + " | ".join(cells) + " |")
    lines += ["", "## diagnostic 相对 truncate 的变化", "",
              "以下为全体轮次的百分点差（diagnostic 减 truncate）。正数表示该指标较高。", "",
              "| 预算 | 压缩率 | 金标路径保留 | 报错行保留 | 补丁文件名保留 |",
              "|---:|---:|---:|---:|---:|"]
    by_key = {(r["budget"], r["strategy"]): r for r in summary}
    for budget in BUDGETS:
        diag, trunc = by_key[budget, "diagnostic"], by_key[budget, "truncate"]
        changes = [f"{100*(diag[k]-trunc[k]):+.2f}" for k in
                   ("compression_rate", "gold_path_retention", "error_line_retention", "patch_filename_retention")]
        lines.append(f"| {budget:,} | " + " | ".join(changes) + " |")
    lines += ["", "**保护与评分共用同一条 DIAGNOSTIC 规则。** 报错行保留率衡量规则所识别文本的逐行保真度，"
              "其改善具有指标与策略同源的优势；泛化能力与真实定位收益【待确认】。"
              "每条旧工具结果默认最多选取 32 行，超限时最后一个 Traceback 的完整栈和所有识别出的异常头优先保留，"
              "必要时可突破 32 行；剩余名额给较新的诊断行。其他内容沿用 truncate 的首尾与关键行摘取。"
              "若输入仍过长，早期轮沿用 truncate 的历史摘要，已经保护的行也可能在这一步丢失。"]
    lines += ["", "## 按丢失位置分解", "",
              "单位为每轮去重的锚点数，在全部轨迹上累加。工具层丢失指原始可见、工具层后在整个上下文消失。"
              "早期对话层丢失指经过工具层仍可见、最终消失。找回指工具层后消失、最终再次可见。"
              "最终丢失 = 工具层丢失 + 对话层丢失 − 找回。", "",
              "| 预算 | 策略 | 诊断·工具层丢失 | 诊断·对话层丢失 | 诊断·找回 | 诊断·最终丢失 |"
              " 金标·工具层丢失 | 金标·对话层丢失 | 金标·找回 | 金标·最终丢失 |",
              "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in summary:
        values = [r[k + suffix] for k in ("error_line", "gold_path")
                  for suffix in ("_tool_lost", "_history_lost", "_restored", "_net_lost")]
        lines.append(f"| {r['budget']:,} | {r['strategy']} | " + " | ".join(f"{v:,}" for v in values) + " |")
    lines += ["", "## 工作记忆相对 diagnostic 的变化", "",
              "下表为全体轮次的百分点差（memory 减 diagnostic）。写入轮数仅统计实际保留 working_memory 消息的轮次。", "",
              "| 预算 | 写入轮数 | 压缩率 | 金标路径保留 | 报错行保留 | 补丁文件名保留 |",
              "|---:|---:|---:|---:|---:|---:|"]
    for limit in BUDGETS:
        mem, diag = by_key[limit, "memory"], by_key[limit, "diagnostic"]
        deltas = [f"{100*(mem[k]-diag[k]):+.2f}" for k in
                  ("compression_rate", "gold_path_retention", "error_line_retention", "patch_filename_retention")]
        lines.append(f"| {limit:,} | {mem['working_memory_rounds']} | " + " | ".join(deltas) + " |")
    diag8, mem8 = by_key[8192, "diagnostic"], by_key[8192, "memory"]
    lines += ["", f"在 8,192 预算下，两种策略的工具层都丢失了 {diag8['error_line_tool_lost']:,} 个诊断锚点。"
              f"早期对话层丢失从 {diag8['error_line_history_lost']:,} 降到 {mem8['error_line_history_lost']:,}，"
              f"贡献了这档全部诊断保留收益。memory 还找回了工具层丢失的 {mem8['gold_path_restored']} 个金标路径锚点。"
              f"在 16,384 预算下，仅 {by_key[16384, 'memory']['working_memory_rounds']} 轮写入记忆，两组金标路径保留率相同。"]
    lines += ["", "memory 复用 diagnostic 工具层。如果仍须压缩早期历史，就从被移除轮次的原始可见消息抽取证据，"
              "在任务描述后插入一条 working_memory。条目包括诊断行、最后一个可识别的完整 Traceback、"
              "读取或检索命中的路径、可辨认的编辑、测试命令与结果以及助手自述的失败。"
              "按最近观察合并去重，独立上限取 1,024 token 与预算 15% 中的较小值，"
              "完整栈作为一项保留或淘汰。可满足整轮预算时还会为受保护消息预留空间。", "",
              "工作记忆抽取和评分共享 DIAGNOSTIC 规则；抽取文件路径依据可见工具证据，评分才读取金标。"
              "规则可能遗漏不规范的栈、间接 shell 编辑或隐含的失败尝试。定位 Acc@5 的影响【待确认】。"]
    lines += [
        "",
        "## 回放与评分口径",
        "",
        "- 从仓库根目录可用 `e2e-preparation-v1/.venv/bin/python -B locagent-harness/replay_context_memory.py --output locagent-harness/docs/offline-replay-r1` 复现。需要原始本地轨迹、评分表与已缓存的 tokenizer。",
        "- 每一轮独立取历史 session.jsonl 中原始 request.body。固定历史模型回复和后续工具结果，继续回放后面的所有轮次。"
        "这测量输入大小和文本保留，无法据此推算重新运行时的修复率、下一步行动或实际账单。",
        "- 共用 harness 的 Budget 和 STRATEGIES；保留系统提示、任务和最近 3 个完整工具轮。"
        "每次实际缩短计入压缩事件，同一轮有多次缩短仍只计一个触发轮。none 原样计数。"
        "处理后仍超过预算的候选也纳入离线统计，在同一硬预算实跑时这些轮会被拦截。",
        "- token 含消息及工具 schema，使用日志标注的 tiktoken cl100k_base 近似计数。"
        "同一历史消息出现在多个请求中时按各轮分别计数。压缩率为 1 − 全部压缩后 token 之和 / 全部压缩前 token 之和。",
        "- 在所有候选上下文固定后，评分阶段才打开 phase7 文件覆盖表中的 R1 金标和各轨迹的最终 prediction 补丁。"
        "文件级金标覆盖 50 题，包括历史上函数标签提取不完整的 3 题。补丁文件取 diff 的旧、新文件名去重；空补丁没有目标名。",
        "- 金标按区分大小写的仓库相对路径完整匹配，兼容 /testbed/、./、a/、b/ 前缀。补丁文件名只匹配 basename，"
        "所以其他目录的同名文件也会命中。报错锚点来自原始工具输出的异常头、Traceback 头和栈帧、pytest 失败行及常见命令错误；"
        "规则见 DIAGNOSTIC。逐行去除首尾空白，保留必须能在处理后的任一消息中匹配完整诊断行。该规则衡量字面可见性，无法判断摘要是否传达了等价语义。",
        "- 每轮、每类锚点先去重，以压缩前实际可见的锚点为分母。跨轮和轨迹累加分子、分母后再相除；"
        "同一锚点在不同轮次可重复计入。未出现的目标不进分母，分母为零在 JSON 记 null。",
        "",
        "## 第二步实跑方案（待确认总上限）",
        "",
        "1. 在 Loc-Bench 独立 78 题中，按 SHA-256(UTF-8 编码的 context-replay-v1/ 加 instance_id) 的字节序排序，固定前 20 题。"
        "不参考题目成绩或金标。按此顺序、每个 ID 后一个换行，名单 SHA-256 为 ee86d3b3c66bc03ed0439dfdc035cf01c6fb11738c5a3010c0b5183619eddaa8。",
        "2. 每题以自写 harness 的多步只读定位模式配对运行 none、truncate、memory，合计 60 场。"
        "沿用相同模型、题面、快照和 BM25 工具；8,192 输入 token 硬上限，保留最近 3 轮。计划每场最多 12 个模型请求（包含 finish），"
        "单次输出最多 2,048 token，单页工具证据最多 4 KiB、每场累计最多 96 KiB。需要在多步入口实现这组参数，替换旧定位器的 4 请求和 14 KiB 限制。"
        "允许自然提前提交，不填充无关文本。超预算且无法压缩的请求在发送前停止。每题轮换三种策略的先后顺序。",
        "3. 预测封存后解封金标，按组报告文件 Acc@5、平均步数、平均 token、结算金额、压缩触发轨迹和轮数、超预算停机数。"
        "同时给出同题配对命中变化及触发范围。若某档没有触发，单列这一事实。",
        "4. 这 20 题在上一批六组共 120 场、471 个已结算请求，实测缓存命中 1,245,308 / 1,950,215 个输入 token，输出 113,251 token。"
        "按每场平均 8 请求、每请求平均输入 6,000 token、沿用历史缓存命中率和输出长度作规划，"
        "冻结峰价按百万 token 计为缓存命中 ¥0.04、未命中 ¥2、输出 ¥8，非高峰乘以 0.5。60 场预计 ¥1.54（非高峰）至 ¥3.08（高峰）【待确认】。若每场均用满 12 次、输入均为 8,192 token，"
        "保持相同缓存命中率和输出长度，按峰价约 ¥5.80【待确认】。这些金额随长度、缓存和时段变化。"
        "沿用全矩阵共享账本，发送前需要预留空间。尚未启动这 60 场，等待单独确认 --limit-cny。",
        "",
        "[汇总 JSON](summary.json) · [逐轨迹 JSON](per-case.json)",
    ]
    return "\n".join(lines)+"\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--viewer-details", action="store_true", help="Also save the scored per-round anchor sets")
    args = p.parse_args()
    sys.addaudithook(offline)
    ids = json.loads((BATCH / "plan.json").read_bytes())["instances"]
    if len(ids) != len(set(ids)) or len(ids) != 50:
        raise ValueError("Expected holdout50")
    arm_dir = BATCH / "R1"
    with ProcessPoolExecutor(args.workers) as workers:
        replayed = list(workers.map(replay_case, (arm_dir / i for i in ids)))
    details = [] if args.viewer_details else None
    cases, summary = score(replayed, arm_dir, LABELS, details)
    args.output.mkdir(exist_ok=True, parents=True)
    for name, data in (("per-case", cases), ("summary", dict(arm="R1", keep_turns=KEEP,
                         tokenizer=sorted({r["tokenizer"] for r in cases}), results=summary))):
        path = args.output / (name+".json")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n")
        tmp.replace(path)
    (args.output / "report.md").write_text(report(cases, summary)+"\n"+memory_appendix(replayed, arm_dir)+"\n"+appendix(replayed, arm_dir))
    if details is not None:
        temp = args.output / "round-evidence.tmp"
        temp.write_text(json.dumps(dict(kinds=KINDS, cases=details), separators=(",", ":"), ensure_ascii=False))
        temp.replace(args.output / "round-evidence.json")
    print(f"Scored {len(cases)} trajectories, {sum(r['rounds'] for r in cases)} rounds.")


if __name__ == "__main__":
    main()
