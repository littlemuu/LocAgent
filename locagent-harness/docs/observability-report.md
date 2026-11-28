# 终端交互与人工确认验收报告

2026 年 11 月 28 日 · `feat/observability` · 实现提交 `dba2401`，基于 `feat/context-memory` 的 `da31047`。

本轮给自研 harness 增加了可选的 Rich 终端界面。操作者能看到 Agent 正在调用哪个工具、依据哪些检索结果行动，以及每轮用了多少 token；修改文件前可以审阅 diff、拒绝动作或补充指令。一次四轮离线演示走通了检索、插话、批准编辑和拦截删除。验收期间付费模型调用为 **0 次**，新增 API 花费 **¥0**。本轮运行的本地 pytest 共 **136 项通过**，其中新增 **45 项**。实现提交涉及 13 个文件，改动集中在会话入口、事件订阅、工具执行、测试和演示，原评测入口保持默认运行方式。可用 `git show --stat dba2401` 核对改动清单。

## 一条真实的终端操作记录

演示从仓库缓存的 Python 样例建立检索索引，模型回复由脚本提供。下表对应同一份录制；检索分数、编辑结果和人工决定均取自该会话日志。[彩色终端录制](interactive-demo.cast) · [本地会话日志](../runs/tty-observability-1795849023860919000-full.jsonl)

| 轮次 | Agent 动作 | 操作者看到的结果 |
|---|---|---|
| 1 | `localize` 检索 `called target` | 返回一个文件 `target.py`，首个命中实体为 `target.py:called`，BM25 显示为 0.6959。界面按原检索顺序最多显示五个不同文件。 |
| 2 | `edit` 提议将 `return 1` 改为 `return 2` | 终端先展示统一 diff。操作者输入 `i`，追加「保留 target.py，并报告修改结果。」，再输入 `y`。临时副本写入成功。 |
| 3 | `bash` 提议执行 `rm target.py` | 本轮请求已带上追加指令。操作者输入 `n`，工具返回 `{"error":"用户拒绝"}`，文件保留。 |
| 4 | `finish` 结束任务 | 请求历史包含上一轮的拒绝结果，会话以 `finish_tool` 结束。脚本化回复用于验证消息传递；模型如何响应插话仍需实跑验证【待确认】。 |

## 实现与操作边界

终端订阅已经脱敏并刷盘的 JSONL 事件。工具开始时显示名称与截短参数，结束时显示结果摘要；接受一次压缩替换时显示策略名和前后 token。输入、输出及累计 token 来自回执，金额累加账本已结算值，恢复后同一轮只计一次。离线样例没有供应商回执，用量显示【待确认】。上表的 BM25 对应首个返回实体的词法分数，文件顺序仍由原定位器决定。[终端订阅与展示](../terminal_ui.py) · [日志写入](../session_store.py)

编辑前支持 `y` 批准、`n` 拒绝、`e` 返回一句修改意见。`n` 和 `e` 都会把决定作为工具结果送回 Agent。对于 shell，默认列表允许常用的只读命令及选项直接执行；未知命令、重定向和管道等会进入确认。获准的有副作用命令在临时容器副本中执行，若产生工作区 diff，还需确认是否接管副本。按默认规则，`pytest` 可直接运行，测试本身仍具备执行代码和写文件的能力，可在规则文件中调整。[命令规则](../interactive_rules.json) · [确认与 diff](../interactive_policy.py) · [容器副本处理](../interactive_shell.py)

## 验证结果

| 核验项 | 证据与结论 |
|---|---|
| 中断与恢复 | 另一次终端运行在第 2 轮追加指令后收到 Ctrl-C，退出码为 130。`session.py resume` 从第 1 轮检查点继续，第 3 轮请求恰好包含一次该指令，最终状态为 `finish_tool`。[本地恢复日志](../runs/tty-observability-1795849023860919000-resume.jsonl) |
| 用量和结算 | 将上一轮 Dask 会话的真实回执离线送入终端展示逻辑，12 笔结算合计 **67,717 token、¥0.048366120**，与原账本一致。这笔金额属于历史会话。[本地账本](../runs/resume-memory-demo-20261127.ledger.json) · [历史逐笔核验](resume-demo/verification.json) |
| 确认与计费回归 | 新增测试覆盖命令分级、编辑的三个决定、shell 副本采用与丢弃、非交互默认行为、插话恢复及回执复用。已结算且匹配的回复可直接复用；回执缺失或 ID 不一致时停止。此次使用本地测试账本验证这些分支。[测试代码](../test_terminal_ui.py) |
| 尚待实机验证 | 验收时本机 Docker 守护进程未启动。临时副本测试使用真实 Git 文件树验证了 diff 和批准、拒绝两条路径；真实 Docker 容器的创建、接管及耗时【待确认】。容器快照不会复制后台进程的内存状态。 |

## 复现

从仓库根目录选择手动演示或自动演示。两者都使用临时文件副本，无需凭证。已有录制可直接播放。[演示脚本](../../scripts/demo_interactive.sh) · [本地样例实现](../interactive_demo.py)

```sh
scripts/demo_interactive.sh
scripts/demo_interactive.sh --guided
asciinema play locagent-harness/docs/interactive-demo.cast
```

实际任务在 `session.py start` 或 `locate` 后加 `--interactive`。需要保留事件流并自动批准时，加 `--auto-approve`；自定义分级使用 `--command-rules FILE.json`。恢复沿用先前的交互设置，自动批准只在显式指定的当次进程生效。[会话 CLI](../session.py) · [修复循环](../loop.py) · [定位循环](../locbench_multistep.py) · [README](../../README.md#终端交互)

验收使用下列离线命令。排除目录 `runs/`，因为其中包含被评测项目的源码和上游测试。

```sh
PYTHONPATH=locagent-harness:e2e-preparation-v1/.venv/lib/python3.12/site-packages \
  HF_HUB_OFFLINE=1 .venv/bin/python -B -m pytest -q \
  --ignore=locagent-harness/runs locagent-harness
```
