#!/usr/bin/env python3
"""Cut an asciicast v2 by zero-based, half-open output-event ranges. No rendering or model calls."""
import argparse
import hashlib
import json
import math
from pathlib import Path


DOCS = Path(__file__).resolve().parents[1] / "locagent-harness/docs"
# Ranges include complete terminal writes (long commands may span several events).
# Captions supplement the cast with verified figures from the v3 session journal.
V3 = {
    "sha256": "0021ffd172cff319fa2a8f5b6bcf32650abbd1db4514adf6aa6bcd9aeb873916",
    "clips": [
        [0, 6, 1, "会话配置为 deepseek-flash、memory、32,768 输入 token，费用上限 ¥0.50"],
        [125, 134, 10, "修改前运行目标 pytest，会话日志记录 94 passed"],
        [174, 187, 14, "第一次退回写入，提案会改变 axis=1 的计算结果"],
        [187, 199, 15, "第二次退回写入，要求保留按列计算和 Series 错误分支"],
        [199, 213, 16, "第三次拦截写入，审阅者插话要求用相对路径编辑测试"],
        [213, 240, 17, "模型重读测试，第 18 轮用相对路径提交首份非空 diff 并获批"],
        [259, 277, 21, "跳过第 18 轮写入遇到 0400、第 19–20 轮排查和 chmod，模型重试第一处 edit"],
        [277, 297, 22, "第二处 edit 将表达式后端的跳过范围放在默认行为断言之后"],
        [315, 324, 25, "模型在两处改动落盘后再次运行同一组测试"],
        [324, 326, 25, "日志核对：94 passed，全场累计 296,473 token，25 笔共结算 ¥0.043578520"],
    ],
}
PROMPTS = ("y 执行 / n 拒绝 / e 修改意见 / i 插话", "给 Agent 的修改意见", "追加指令（回车提交）")


def cut(source, plan, seconds):
    if hashlib.sha256(source).hexdigest() != plan["sha256"]:
        raise ValueError("Source hash differs from the edit plan")
    header, *events = (json.loads(line) for line in source.splitlines())
    if header["version"] != 2 or any(kind != "o" for _, kind, _ in events):
        raise ValueError("Expected an output-only asciicast v2")
    if any(b[0] < a[0] for a, b in zip(events, events[1:])):
        raise ValueError("Source times must be nondecreasing")

    segments = []
    kept_seconds = 0
    last_end = 0
    for start, end, turn, caption in plan["clips"]:
        if not (last_end <= start < end <= len(events)) or not caption or len(caption.splitlines()) != 1:
            raise ValueError("Invalid event range or caption")
        segment = []
        for i in range(start, end):
            when, kind, payload = events[i]
            delta = when - events[i-1][0] if i > start else 0
            if i > start and events[i-1][2].strip().endswith(PROMPTS):
                delta = min(1, delta)
            segment.append((delta, kind, payload))
            kept_seconds += delta
        segments.append((turn, caption, segment))
        last_end = end

    # The operator elected to use part of the *omitted* intervals for reading the
    # editorial captions. Timing within each retained take only becomes shorter.
    omitted_seconds = events[-1][0] - sum(events[end-1][0] - events[start][0]
                                          for start, end, _, _ in plan["clips"])
    reading = seconds - kept_seconds
    if len(segments) < 2 or not math.isfinite(seconds) or not 0 <= reading <= omitted_seconds:
        raise ValueError("Requested duration cannot be made from these source intervals")

    output = [header]
    timeline = []
    now = 0.0
    for index, (turn, caption, segment) in enumerate(segments):
        start = now
        output.append([round(now, 6), "o", f"--- 跳到第 {turn} 轮：{caption} ---\r\n"])
        if index:
            now += reading / (len(segments) - 1)
        for delta, kind, payload in segment:
            now += delta
            output.append([round(now, 6), kind, payload])
        timeline.append((turn, start, now))
    return output, timeline


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, default=DOCS/"interactive-real-demo-v3.cast")
    parser.add_argument("output", nargs="?", type=Path, default=DOCS/"interactive-real-demo-v3-highlight.cast")
    parser.add_argument("--seconds", type=float, default=180)
    parser.add_argument("--plan", type=Path, help="JSON with source sha256 and clips [start, end, turn, caption]")
    args = parser.parse_args()
    if args.source.resolve() == args.output.resolve() or (args.output.exists() and args.output.samefile(args.source)):
        parser.error("Choose an output different from the source")
    plan = json.loads(args.plan.read_bytes()) if args.plan else V3
    output, timeline = cut(args.source.read_bytes(), plan, args.seconds)
    data = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"))+"\n" for row in output).encode()
    if not args.output.exists():
        with args.output.open("xb") as stream:
            stream.write(data)
    elif args.output.read_bytes() != data:
        parser.error("Destination already contains a different cut")
    for turn, start, end in timeline:
        print(f"第 {turn:2d} 轮  {start:6.2f}–{end:6.2f} s  ({end-start:.2f} s)")


if __name__ == "__main__":
    main()
