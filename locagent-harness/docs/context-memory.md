# 上下文预算、会话恢复与 holdout50 评测

## 会话命令

从仓库根目录执行。下面的 dev24 冒烟使用本机已缓存的官方 amd64 镜像、Docker 和脚本回复，费用为 ¥0。每次新建会话需要唯一的 ID。

```sh
.venv/bin/python -B locagent-harness/session.py start --scripted \
  --id astropy__astropy-14182 --session-id probe-01 --steps 4
.venv/bin/python -B locagent-harness/session.py resume probe-01
.venv/bin/python -B locagent-harness/session.py replay probe-01
```

真实会话在 start 时使用 `--credentials "$CREDENTIALS" --limit-cny "$LIMIT_CNY"`，resume 时再提供凭证文件路径。凭证文件权限为 0600。会话记录位于 `locagent-harness/runs/<session_id>.jsonl`。可在子命令前传 `--runs-dir PATH` 选择其他目录。replay 逐行输出事件，不启动容器、不读取凭证。恢复已完成的会话会直接返回终态。

每次调用前对消息及工具定义计数。默认预算取冻结模型窗口 1,048,576 的 75%，即 786,432 token，默认保留最近 3 个完整工具调用轮。可用 `--context-tokens`、`--keep-turns` 调整。优先使用本机与模型匹配的 Hugging Face tokenizer 和支持工具的聊天模板，可用 `--tokenizer PATH` 提供目录，需要安装 transformers。缺少模板或无法渲染时使用 tiktoken，事件标注 `approx:tiktoken:<encoding>`。离线主机需预先缓存 tiktoken 词表，或配置 `TIKTOKEN_CACHE_DIR`。API 的实际 usage 与调用前计数分别记录。

`--strategy truncate` 保留旧工具输出首尾和诊断行。`summarize` 用本地抽取式摘要提取调用、异常和结果，两种策略都先处理旧工具输出，再缩短早期对话。系统提示、任务和最近轮受保护。如果这些内容本身超过预算，会话保存已有补丁，以 `context_limit` 结束。每次实际缩短都会记录轮次、前后 token 数和消息类型。新策略可在 `context_budget.STRATEGIES` 注册，实现 `tool(content)` 与 `history(messages)`。`none` 用作无压缩对照，也记录 token 数。

日志逐条追加、刷盘，写入者持独占锁。每个可继续的已完成步骤保存消息和 Docker 文件系统快照。恢复需要同一 Docker daemon 上的快照；容器内后台进程的内存状态不在快照内。若中断发生在一轮的工具组中，恢复会从上一检查点重新执行这一组，使用已经持久化的模型回复。工具在无网络的任务容器内运行。逐步 JSONL 会保留中断前的尝试。同一轮的计费按账本序列归并。只有 API 中途断连或进程被强杀且回复未落盘时，账本可能保留未确认请求；此时恢复会提示核对，防止二次扣费。正常 Ctrl-C 在在途付费调用记录回复和结算后生效。

## holdout50 费用与执行

历史 phase6 在相同 50 题上，R0 完成 1,340 次请求，冻结账本结算 ¥1.78629556。按三组工作量与历史 R0 相近外推，预计 **¥5.36【待确认】**（3 × ¥1.78629556）。上下文长度、缓存命中和执行时段会影响结算。每次请求还需要账本预留额度，因此预计结算值与完成整批所需的上限可能不同。依据为仓库的 `docs/phase6-formal-report.md`。

本次仅编写脚本。三组的 resolve 率、平均步数、平均 token、平均费用与实际总费均为【待确认】。确认总上限后，在具备冻结 SWE-bench 3.0.0 评测环境、50 个匹配镜像与封存数据的 Linux x86_64 主机执行。输出目录需为新目录。示例显式选取 16,384 token 作为实验预算，便于在现有传输层 512 KiB 请求上限内观察压缩；实际触发次数【待确认】。

```sh
"$EVAL_PYTHON" -B locagent-harness/eval_context_memory.py \
  --credentials "$CREDENTIALS" --limit-cny "$LIMIT_CNY" \
  --context-tokens 16384 --keep-turns 3 --output "$OUTPUT"
```

按冻结题序逐题运行 none、truncate、summarize，共享同一上限。评分子进程从封存数据读测试字段。各组完成全部 50 个官方评分后写入 `summary.json`。resolve 率取 50 个官方布尔结果的均值；平均步数取每题模型响应轮数；平均 token 取每题累计 prompt 与 completion token 之和；平均费用为每题按 API usage 和冻结费率结算的人民币金额。若额度耗尽，已落盘的逐题结果可供检查。

## 验证

本地 10 项新 pytest 用例、15 项 phase6/phase7 回归通过。新用例不需要 Docker、GPU、API 或下载 tokenizer。回归复用仓库已有 SWE-bench 环境的测试依赖。

```sh
.venv/bin/python -B -m pytest -q locagent-harness/test_context_memory.py
PYTHONPATH=e2e-preparation-v1/.venv/lib/python3.12/site-packages \
  .venv/bin/python -B -m pytest -q locagent-harness/test_context_memory.py \
  locagent-harness/test_phase6_repair.py locagent-harness/test_phase7_dev24.py
```

另用本机真实 Docker 镜像在第 1 步检查点模拟 Ctrl-C，恢复后顺序完成第 2～4 步并提交含 `+after` 的补丁。回放读到 4 次请求、4 个响应和 4 个工具结果。该验证使用脚本回复，API 花费 ¥0。
