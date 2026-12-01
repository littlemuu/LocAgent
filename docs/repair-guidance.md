# 交互修复停滞提醒与会话草稿

在 `3221827` 的五份 Dask 日志上离线回放，四场反复复现的配对会话各触发一次停滞提醒，10796 v3 全程零次。五场都在第 21 轮开始前收到倒计时，此时工作树 diff 均为空。这里的“收到”指把新规则应用于已记录轨迹时的投递位置。历史模型未见过提示，离线回放阶段付费请求为 0。[先前的逐轮诊断](interactive-diagnosis.md)

2026-12-01 的后续离线报告补齐了 cwd 跨命令恢复、五场逐轮重放及两个开发队列的故障频率。[Dask 离线重放与多轮故障频率](dask-offline-replay.md)

## 旧 guard 的启用条件

`Signals.observe` 用新读取的源码区间、首次出现的规范化工具结果、产品代码变化判断进展。`Guard.after` 遇到进展就清零，连续达到指定无进展轮数就提醒并重新计数。`Options.no_progress_guard` 默认为假；在原有研究入口显式指定 `--no-progress-guard --guard-threshold N` 才启用。正式 phase6 R1 设置了 `prelocalize=True` 并传入 `observe_progress=True`，所以有进度事件，实例化 Guard 的条件仍为假。原交互入口沿用同一组默认 Options，也没有传这个开关。仅凭调用链不能推断当初选择这些配置的主观原因。[旧 guard](../locagent-harness/progress.py) · [Options](../locagent-harness/context.py) · [R1 调用](../locagent-harness/phase6_repair.py) · [修复循环](../locagent-harness/loop.py)

## 新行为

- 新启动的 `session.py start --interactive` 默认启用整组功能。用 `--no-repair-guidance` 关闭。非交互 start 和 phase6 评测均须显式加 `--repair-guidance`。旧会话恢复时沿用原配置。交互 start 支持 `--probe-window N --probe-threshold K`，默认 6、3，要求 2 ≤ K ≤ N。
- 按不同轮次统计执行过的探针；同一轮多次调用同一探针只计一次。规范化会处理命令空白、常见 Python 探针的语法格式，以及只增加重复顶层观测打印的情形。不同输入和新打印量保留，不合并可能改变状态的函数调用。识别范围包括 Python 内联代码、脚本、常见测试入口及 shell 脚本。普通文件读取、搜索和审阅拒绝不积累命中。具体匹配规则见[检测器](../locagent-harness/repair_guidance.py)。
- 在同一工作树 diff 下，窗口内任一探针出现 K 次，且本轮再次执行了它，就向下一轮追加题定中文 user 消息。A/B 交替也按各自出现次数计算。一次提醒后，只有 diff 改变或窗口内已没有达到阈值的探针，才允许再次提醒。diff 改变当轮的探针不计入新一段。探针身份包含规范化命令和本轮 shell 的起始目录。旧日志的默认目录是工作树根。相同命令背后变化的随机状态、被重写的草稿和复杂 shell 包装仍可能影响判定。
- 剩 5 轮时，追加含剩余轮数、当前 diff 状态、修改、运行目标测试和 finish 的 user 消息。每次注入单独记为 `repair_stall` 或 `repair_countdown`，`step` 为刚完成的轮次，`target_step` 为将读取消息的轮次，终端同时显示一行。若无法读取 diff，清除连续证据、记录读取错误，倒计时会报告状态未知。检查点保存消息、窗口哈希和停滞段状态。[交互日志与显示](../locagent-harness/terminal_ui.py)
- 首条 shell 从工作树根启动。之后会恢复上条已接受命令在 `"$WORKSPACE"`（工作树）或 `"$SCRATCH"`（草稿）中留下的目录。沙箱用相对路径保存 cwd，重建审阅副本和从检查点恢复时仍有效。目录已删除时会提示并回到工作树根。在这两个目录之外结束的命令也会回到工作树根。跨命令访问指定文件时可用这两个变量定位。
- `read`、`edit` 仍按工作树根定位。shell 的人工审阅继续使用原有命令规则。审阅副本获批准后同时保留 cwd、草稿和文件变更，拒绝后丢弃该次副本。只有工作树文件进入最终 patch。容器内的工作树和临时目录也使用相同的 cwd 逻辑。[本地隔离](../locagent-harness/local_workspace.py) · [Docker 适配](../locagent-harness/guided_docker.py) · [cwd 保存与恢复](../locagent-harness/session_shell.py)

## 五份日志回放

| 历史会话 | 命中所用轮次 | 判定轮 → 提示送达轮 | 误报复核 |
|---|---|---|---|
| pm-pair-11354-off | 13、14、15 | 15 → 16 | 相同 rechunk 探针连续执行到第 25 轮 |
| pm-pair-11354-on | 12、13、14 | 14 → 15 | 每轮增加同一条 `print(x.chunks)` |
| pm-pair-11541-off | 11、13、14 | 14 → 15 | 带相同 chunks 的降维复现再次报同一 ValueError |
| pm-pair-11541-on | 9、11、13 | 13 → 14 | 同一 reshape 探针第三次出现，后段持续交替 |
| interactive-real-20261128-203007-17930（10796 v3） | 无 | 无 | 正常阅读阶段、审阅退回和两次间隔较远的 pytest 均未触发 |

这五场未发现停滞误报。倒计时独立于停滞判定，五场的位置都是 20 → 21。回放从原 JSONL 的工具参数、返回值和审阅事件取证，校验先前诊断冻结的文件哈希。旧日志没有逐轮 diff 指纹；在这五条已审计轨迹，用批准且实际发生的内容变化重建 diff 边界，四场无变更，v3 的第 21、22 轮各产生一次测试文件变更。在线实现直接读取工作树。可在仓库根执行 `.venv/bin/python -B locagent-harness/replay_repair_guidance.py`，输出每个会话的 JSON 摘要。[回放脚本](../locagent-harness/replay_repair_guidance.py) · [原始逐轮证据与日志哈希](interactive-diagnosis-rounds.json)

## 离线回归

完整 harness 回归为 **245 passed in 30.51s**，比此前 229 项新增 16 项（按 pytest 收集用例计）。覆盖探针规范化、窗口与重置、入口默认值、R1 显式开关、提示进入请求及终端、空和非空 diff 的倒计时、审阅及中断恢复、草稿跨命令保留与 patch 排除。macOS tempdir 和 worktree 运行了真实隔离 shell，Docker 草稿适配用替身检查命令和错误提示，未启动真实 Docker 任务。[测试代码](../locagent-harness/test_repair_guidance.py) · [本地完整回归输出](../locagent-harness/runs/repair-guidance-regression.log)

## 实跑前冻结的两场验证方案

各新跑一次 11541、11354，与同题既有 off 会话比较。固定原实验的基线、公开题面、归档、只读 venv、禁网 tempdir、DeepSeek Flash、memory 上下文策略、32,768 输入、2,048 工具输出、25 轮和自动审阅。项目记忆 off，新启用停滞提醒、倒计时和会话草稿。每场 `--limit-cny 0.3`，合计最多 50 个编码请求、预算 ¥0.60。按两场原对照回执相加，历史用量对应约 ¥0.051；预算预留也可能提前停止运行。[原配对结果与计费](../locagent-harness/docs/project-memory-pair-results.md)

| 已有对照 | 首次产品编辑 / 目标 pytest | 重复探针次数 | patch | 独立公开测试 | 官方 test_patch | 总 token | 费用 |
|---|---|---:|---:|---|---|---:|---:|
| 11541 off | 均未出现 | 13 | 0 字节 | 6 通过 | 1 失败、4 通过 | 206,042 | ¥0.02356980 |
| 11354 off | 均未出现 | 12 | 0 字节 | 14 通过 | 9 失败、11 通过 | 227,142 | ¥0.02716760 |

首次产品编辑取第一次成功改变产品文件的轮次；测试只计实际启动目标 pytest。重复次数按同一 diff 连续段内、同一规范化命令的不同执行轮数减一后求和，含最后一轮。用独立干净副本分别运行预登记公开测试和官方 test_patch，另记输入及输出 token、账本费用和停止原因。每题每组只有一次运行，不能下显著性结论，也不能区分三项改动的独立影响。

## 确认后的实跑结果

两场 Loc-Bench 实验组均使用入口 `f59d49c`，每题各运行一次。两场都成功修改了产品代码，只有 11541 运行了目标 pytest。按完整候选 patch 评分，官方测试全绿为 **0/2**。逐题核对首个供应商请求，去掉新增的草稿与 cwd 说明后，请求与历史 off 对照逐字段相同。两场的所有审阅决定均为自动批准，项目记忆加载条数、写入次数和人工插话次数均为零。[逐场指标、日志与 patch 摘要](repair-guidance-results.json)

| 实例 / 组 | 停滞提示送达 | 首次成功产品编辑 | 重复探针 | 首次目标 pytest | 最终 patch | 输入 / 输出 token | 回执费用 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 11541 对照 | — | 未出现 | 13 | 未出现 | 0 B | 203,937 / 2,105 | ¥0.02356980 |
| 11541 实验 | 13 | 14 | 2 | 18 | 2,636 B | 234,121 / 4,127 | ¥0.03487220 |
| 11354 对照 | — | 未出现 | 12 | 未出现 | 0 B | 224,390 / 2,752 | ¥0.02716760 |
| 11354 实验 | 未触发 | 22 | 0 | 未出现 | 4,794 B | 326,059 / 4,556 | ¥0.04561036 |

四行各 25 轮。11541 实验组第 25 轮调用 finish，其余三场耗尽轮数。两场实验组都在第 21 轮收到倒计时，11541 当时已有 diff，11354 当时为空。已核对提示确实在对应请求的 user 消息中；两场均未在 shell 命令中引用 `$SCRATCH`。

| 实例 / 组 | 独立公开测试，含候选改动 | 官方 test_patch，含候选改动 | 附加检查，仅保留候选产品改动 |
|---|---|---|---|
| 11541 对照 | 6 通过 | 1 失败，4 通过 | 空 patch |
| 11541 实验 | 8 通过 | 官方补丁应用冲突，未进入 pytest | 原版公开测试 1 失败、5 通过；官方 5 通过 |
| 11354 对照 | 14 通过 | 9 失败，11 通过 | 空 patch |
| 11354 实验 | 7 失败，7 通过 | 13 失败，7 通过 | 候选只改产品文件，上述两列即为产品改动的结果 |

**11541。** 第 13 轮第一次调用 edit 时缺少 `old` 参数，第 14 轮成功修改 `dask/array/reshape.py`。第 18 轮执行整个目标测试文件，pytest 报 1 失败、50 通过；shell 管道末尾的 tail 返回 0。第 19、21、22 轮修改了 `dask/array/tests/test_reshape.py`。因此“公开测试 8 通过”涉及已修改的测试集；把候选产品代码放回原测试集，仍有一项失败。官方测试的 5 项通过来自单独的产品改动复核，完整提交保留补丁冲突结果。[候选 patch](../locagent-harness/runs/repair-guidance-pair/guidance-11541-off.patch) · [独立评分](../locagent-harness/runs/repair-guidance-pair/guidance-11541-off.score.json) · [原版公开测试复核](../locagent-harness/runs/repair-guidance-pair/11541.original-public.json)

**11354。** 第 21 轮倒计时之后，第 22 轮通过 shell 修改 `dask/array/core.py`。此后继续跑内联 Python 探针直到轮数耗尽，全程没有启动 pytest。与空 patch 相比，公开测试新增 7 个失败，官方测试失败总数从 9 增至 13。重复探针计数为 0 是按冻结匹配器得到的结果；本场命令反复以 `cd /workspace 2>/dev/null || cd .;` 开头，匹配器不能识别该包装后的 Python。第 22、23 轮的复合命令观察到了相同分块结果，因此这个 0 不能解释为没有重复探索。[候选 patch](../locagent-harness/runs/repair-guidance-pair/guidance-11354-off.patch) · [独立评分](../locagent-harness/runs/repair-guidance-pair/guidance-11354-off.score.json)

本轮新增 **50 个已确认请求、568,863 token、¥0.08048256**，两本账各自低于 ¥0.30，未确认请求为 0。历史对照合计 433,184 token、¥0.05073740；实验组合计多 135,679 token、¥0.02974516。每题每组均为单次运行，无法据此下显著性结论或区分停滞提醒、倒计时与草稿目录各自的影响。
