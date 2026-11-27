# 上下文预算、会话恢复与本地文件定位评测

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

`--strategy truncate` 保留旧工具输出首尾和诊断行。`summarize` 用本地抽取式摘要提取调用、异常和结果，两种策略都先处理旧工具输出，再缩短早期对话。系统提示、任务和最近轮受保护。如果这些内容本身超过预算，会话保存已有补丁，以 `context_limit` 结束。每次实际缩短都会记录轮次、前后 token 数和消息类型。`diagnostic` 在截断旧工具输出时原样保留规则识别的诊断行，默认上限 32 行；最后一个 Traceback 的完整栈和异常头优先，早期对话沿用 truncate。新策略可在 `context_budget.STRATEGIES` 注册。`none` 用作无压缩对照，也记录 token 数。

使用 `--strategy memory` 时，工具层复用 `diagnostic`。如果仍要移除早期轮次，harness 从这些轮次的原始消息中按规则抽取诊断、最近一个完整栈、读取或检索命中的文件、编辑、已执行的测试与失败尝试。任务描述后的一条命名用户消息 `working_memory` 保存这些证据，占用最多 `min(1024, floor(预算 × 15%))` token（含消息封装）。同类、同值条目按最后出现的位置去重，完整栈按一项计。压缩只改变当轮的请求副本，完整会话仍可用于下一轮重新抽取。三档预算下的分层丢失统计与十个实例见[离线回放报告](offline-replay-r1/report.md)。

日志逐条追加、刷盘，写入者持独占锁。每个可继续的已完成步骤保存消息和 Docker 文件系统快照。恢复需要同一 Docker daemon 上的快照；容器内后台进程的内存状态不在快照内。若中断发生在一轮的工具组中，恢复会从上一检查点重新执行这一组，使用已经持久化的模型回复。工具在无网络的任务容器内运行。逐步 JSONL 会保留中断前的尝试。同一轮的计费按账本序列归并。只有 API 中途断连或进程被强杀且回复未落盘时，账本可能保留未确认请求；此时恢复会提示核对，防止二次扣费。正常 Ctrl-C 在在途付费调用记录回复和结算后生效。

## 本地文件定位评测

两个数据集各跑六个配对条件，共计划 **768 场**。每题复用 Verified 实验 D 和 Loc-Bench 实验 B 共用的原生只读定位器、基础提交的源码快照、BM25 检索、提示和 finish 文件排名。检索与评分在本机 CPU 上完成，只有定位模型请求访问 API。输入只含题面和按文件哈希校验的源码。全部预测落盘并封存后才加载标签。

| 数据集 | 固定题数 | 条件 | 历史文件评分分母 |
|---|---:|---|---:|
| SWE-bench Verified holdout50 | 50 | 16,384 / 32,768 输入 token × none / truncate / summarize | 47 |
| Loc-Bench 题目级独立集 | 78 | 同上 | 78 |

预算在发送前按消息和工具定义计数。三种策略共用硬上限，none 超限时停止。原定位器每题最多 4 次模型请求，默认保留最近 1 个完整工具轮，让后续请求可以压缩较早证据。每题轮换六组的执行顺序，分散缓存预热的影响。定位器原有的 14,336 字节累计工具证据和 65,536 字节序列化请求限制仍生效，后者在进入压缩适配器前检查。实测各组触发压缩的题数均为 0，汇总中的 `compressed_cases` 与逐题状态可用来判断两档预算是否真的改变了请求。

**评分口径。** 每题的文件排名先去重，前五个路径至少命中一个金标文件即计 1。使用与两套历史评测相同的 `methods.metrics`。Verified 沿用严格补丁标签提取，历史上有 3 题出现 `patch_context_mismatch`，其 Acc@5 记为空。Loc-Bench 读取固定的 scorer-only 金标。有标签但未提交有效排名的题计 0。各条件分别报告命中率和实际分母。平均步数是收到且已结算的模型回复数，平均 token 是每题累计输入加输出。平均步数、平均 token、平均及总费用都覆盖该组所有题目，包括缺标签和超限题。

**预计 API 费用为 ¥11.29【待确认】。** holdout50 原生 D 的 196 次历史用量按冻结缓存费率和原请求时段重算为 ¥0.944668，Loc-Bench 原生 B 的 302 次历史用量计价为 ¥0.936568。按每组重复一次相同工作量外推，Verified 六组约 ¥5.67【待确认】，Loc-Bench 六组约 ¥5.62【待确认】。缓存命中、请求时段、实际轮数和触发压缩的比例都会影响费用。两集、两档预算和三种策略共用一个人民币账本，每次发送前需有最坏情形预留空间。金额依据为 [Verified 历史账本](../runs/phase5/holdout50/locator-ledger.json) 和 [Loc-Bench 正式报告](../../locbench-task-independent-20261118/delivery/FINAL_REPORT_ZH.md)。

**2026-11-27 实测结果。** 两集 768 场已完成调度及评分，2,997 个已结算请求，共 12,983,071 token，按 API usage 结算 ¥7.16551338。767 场提交有效排名，1 场返回格式错误并计作未命中。单次输入最高计数 10,119，所有组触发压缩的题数均为零。启动前 26 项 pytest 通过，TLS 中断后新增账本回放用例，复测 27 项通过。详见 [十二组实测结果与费用](../runs/localization-768-20261127/report.md)。

**未触发压缩，组间差异属于模型波动。此表不能作为压缩效果证据。**

| 数据集 | 输入预算 | 策略 | 文件 Acc@5（命中/可评分） | 平均步数 | 平均 token | 组内结算（元） | 触发压缩题数/总题数 |
|---|---:|---|---:|---:|---:|---:|---:|
| Verified | 16,384 | none | 45/47（95.74%） | 3.92 | 17,004.2 | 0.442632 | 0/50 |
| Verified | 16,384 | truncate | 46/47（97.87%） | 3.88 | 16,626.0 | 0.429064 | 0/50 |
| Verified | 16,384 | summarize | 46/47（97.87%） | 3.88 | 16,580.7 | 0.429290 | 0/50 |
| Verified | 32,768 | none | 46/47（97.87%） | 3.94 | 17,028.7 | 0.423109 | 0/50 |
| Verified | 32,768 | truncate | 45/47（95.74%） | 3.88 | 16,604.5 | 0.430791 | 0/50 |
| Verified | 32,768 | summarize | 45/47（95.74%） | 3.92 | 16,871.1 | 0.431758 | 0/50 |
| Loc-Bench | 16,384 | none | 66/78（84.62%） | 3.96 | 17,208.5 | 0.747771 | 0/78 |
| Loc-Bench | 16,384 | truncate | 69/78（88.46%） | 3.87 | 16,750.5 | 0.765411 | 0/78 |
| Loc-Bench | 16,384 | summarize | 67/78（85.90%） | 3.91 | 17,111.7 | 0.780409 | 0/78 |
| Loc-Bench | 32,768 | none | 66/78（84.62%） | 3.86 | 16,751.4 | 0.755165 | 0/78 |
| Loc-Bench | 32,768 | truncate | 67/78（85.90%） | 3.87 | 16,953.5 | 0.754202 | 0/78 |
| Loc-Bench | 32,768 | summarize | 65/78（83.33%） | 3.94 | 17,113.1 | 0.775911 | 0/78 |

另见 [holdout50 R1 多步轨迹离线回放](offline-replay-r1/report.md)，该批次在三档预算下实际触发了压缩。

本批执行命令格式如下，凭证参数为权限 0600 的文件路径。

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/eval_context_memory.py \
  --credentials "$CREDENTIALS" --limit-cny "$LIMIT_CNY" --output "$OUTPUT"
```

需要本地已准备的 `locagent-harness/runs/phase5/holdout50/` 公共题面及源码、Verified 封存 parquet、`locbench-task-independent-20261118/` 名单与公开快照索引、其中引用的源码目录，以及 `locbench-localization-preflight-20261118/` 评分代码。输出包括逐场 `session.jsonl` 与 `prediction.json`、共享 `ledger.json`、封存预测及哈希、逐题 `per-case.json` 和按两集六组列出的 `summary.json`。额度不足或付费请求出现异常会停止调度，已完成场次保存在各自目录。

## Loc-Bench 多步定位实跑

固定 20 题在 8,192 输入预算下完成三组共 60 场。文件 Acc@5 为 none 8/20、truncate 17/20、memory 16/20，工作记忆实际写入 7 题、21 轮。逐组用量、结算金额和同题变化见[多步定位报告](locbench-multistep20/report.md)。

## 既有会话验证

上一版提交 `e2bd051` 的 25 项本地 CPU 测试通过，脚本回复的 Docker 冒烟在第 1 步中断并成功恢复。该结果属于会话功能的历史验证。更新后的定位指标与预算回归已通过。
