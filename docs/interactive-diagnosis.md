# Dask 交互修复为什么停在复现阶段

四场配对运行都找到了实现文件，也都实际启动过 Python 复现。共同的停滞点是**拿到复现结果之后，仍不断观察相同的值或异常，直至耗尽 25 轮**。四场都没有提出产品修改，也没有运行 pytest。10796 v3 有不同的轨迹：模型连续三轮提出写产品代码，审阅者逐次拦下，随后明确要求保留产品行为并修改测试。两种结果需要分别解释。

本次在 `feat/project-memory` 的 `6b99718` 上离线读取事件，配对实跑入口为 `d21f91e`。数据包括五份 JSONL 的 125 个已接收回复、138 个工具调用，以及 phase6 正式 R1 的 50 份日志。本次模型请求 0 次，费用 ¥0。[逐轮分类、原日志行号和摘要](interactive-diagnosis-rounds.json) · [配对实验记录](../locagent-harness/docs/project-memory-pair-results.md) · [v3 记录](../locagent-harness/docs/interactive-real-demo-v3.md)

## 五个会话

分母均为 25。百分数表示至少包含该类动作的轮次，一轮可计多类。分类覆盖提案，因此失败前的意图仍可见。search 包括目录列表、检索及 grep；输出连续上下文的 grep 同计 read。单纯导航前缀不计 env，显式探查目录、版本、Git 和权限计入。test 包括 Python 行为复现、核验及 pytest；首个实际复现另核实是否执行到了 Dask。edit 包括脚本、内容和权限修改提案。error 只标记有证据的工具边界或沙箱拒绝，普通产品异常、目录不存在、人工退回单独辨认。think 指没有工具调用的回复。

| 实例 / 记忆 | read | search | env | test | edit | think | error |
|---|---:|---:|---:|---:|---:|---:|---:|
| 11354 关 | 16% | 20% | 12% | 68% | 0% | 0% | 4% |
| 11354 开 | 16% | 24% | 16% | 72% | 4% | 0% | 8% |
| 11541 关 | 20% | 12% | 12% | 72% | 0% | 0% | 4% |
| 11541 开 | 12% | 8% | 12% | 84% | 0% | 0% | 0% |
| 10796 v3 | 48% | 44% | 16% | 12% | 28% | 0% | 8% |

| 会话 | 首次实际读目标实现 | 首次编辑提案 | 首次实际测试与 pytest |
|---|---|---|---|
| `pm-pair-11354-off` | 2，core.py 的 normalize_chunks 函数体 | 未出现 | 9，rechunk 复现；pytest 未出现 |
| `pm-pair-11354-on` | 2，同上 | 8，试写临时复现脚本 /tmp/t.py，被拒；产品提案未出现 | 8 拟运行脚本，文件未创建；9 启动内联探针，导入受阻；10 首次跑到 rechunk；pytest 未出现 |
| `pm-pair-11541-off` | 4，reshape.py；第 2 轮绝对路径读取失败 | 未出现 | 7 的 cd 失败；8 实际调用 reshape_blockwise 并复现异常；pytest 未出现 |
| `pm-pair-11541-on` | 2，reshape.py | 未出现 | 4 的 cd 失败；5 实际复现；pytest 未出现 |
| `interactive-real-20261128-203007-17930` | 4，groupby.py；2 只搜到定义行，3 被路径边界拒绝 | 14，Python 改写 groupby.py；首次专用 edit 在 18，首次成功写内容在 21 | 10，目标 pytest；25 再跑，同为 94 passed |

### 重复读、搜索与复现

以下次数均为首见之后的额外次数。同一文件须起止行均相同；部分重叠另述。搜索按同一目录/grep 条件及路径计，忽略末尾显示管道，同时区分被审阅退回的请求。Python 打印数据和标准异常单列为复现。[重复项的逐次日志锚点](interactive-diagnosis-rounds.json)

| 会话 | 同区间读和同搜索 | 反复执行的行为 |
|---|---|---|
| 11354 关 | 精确同区间 0，同搜索 0 | 13–25 的命令及参数完全相同，额外 12 次。输出开头持续是同一 chunks、670 和 36。 |
| 11354 开 | 同区间 0；根目录 ls 额外 1 次（1、10） | 12–25 每次多打印一次 `x.chunks`，由 1 条增至 14 条。字面命令不同，观测量相同。 |
| 11541 关 | reshape.py 380–560 请求两次（2、4），只成功一次；根目录 ls 额外 1 次（1、3） | 11、13–25 的同一降维探针额外 13 次，再次得到相同 ValueError。 |
| 11541 开 | 精确同区间 0，同搜索 0。第 3 轮读 455–510，完全落在第 2 轮的 380–570 内 | 第 8、9 轮的两个探针后来分别额外执行 7、8 次。 |
| v3 | groupby.py 1700–1900（3、4）只成功一次；1760–1815 随三次被拒脚本提交，实际读取 0 次。test_groupby.py 的累计函数 grep 额外提出 2 次（9、12），两次均被退回 | 15、16 的整条写入命令相同；18、21 的同一 edit 第一次因权限失败，第二次成功。 |

### 最后三轮模型留下了什么

逐条检查 response 的公开 `message.content`。15 轮中 13 轮为空；五个会话均关闭 thinking。下表有正文时引正文，空白时以代码体记录该轮**真实工具参数的原文片段**，不将其改写成模型自述。11354 开的摘录相同，完整参数中重复打印次数不同。

| 会话 | 23 | 24 | 25 |
|---|---|---|---|
| 11354 关 | `for k,v in x.dask.layers.items():` | `for k,v in x.dask.layers.items():` | `for k,v in x.dask.layers.items():` |
| 11354 开 | `print(x.chunks)` ×12 | `print(x.chunks)` ×13 | `print(x.chunks)` ×14 |
| 11541 关 | `shape=(9,), chunks=((3,3),)` | `shape=(9,), chunks=((3,3),)` | `shape=(9,), chunks=((3,3),)` |
| 11541 开 | `reshape_rechunk((6,3,3), (6,3,3)` | `reshape_rechunk((6,3,3), (18,3)` | `reshape_rechunk((6,3,3), (6,3,3)` |
| v3 | `sed -n 1778,1835p dask/dataframe/tests/test_groupby.py` | “Now let me verify the implementation still preserves axis=1 behavior and check the deprecation warning for `cumsum`/`cumprod`:” | “Behavior is preserved. Now run the target tests:” |

## R1 与交互入口的实际差异

这里使用取得 25/50 的 **phase6 正式 R1**（1,245 次已发送请求），而非更早的 A/B/C holdout 运行。50 个 R1 会话的首请求均为同一 system 和同一套工具，另有题面及以 `Base revision locations: ` 开头的冻结 D 候选文件、函数列表。五个交互会话的全部 125 个请求，其工具 schema 与 R1 首请求逐字段一致。[R1 实跑数据目录](../locagent-harness/runs/phase6/formal-cloud-20261124/locagent-harness/runs/phase6/formal) · [R1 入口](../locagent-harness/phase6_repair.py) · [交互修复循环](../locagent-harness/loop.py)

R1 首请求的 system 原文如下。

> Repair the reported issue in /testbed. Inspect, edit and verify the working tree. Retrieval tools inspect the immutable base revision. Call finish(message) when done.

交互入口将 `in /testbed` 替换为 `in the current working directory`。两个记忆开启组另附独立的 10796 项目记忆段（7 条、137 token），各自所有 25 个请求均带入。两边都明确要求检查、修改、验证并 finish；均没有强制非空 patch、指定必须调用 edit、先复现再修或剩余 N 步必须提交的指令。

| 工具及参数（? 为可选） | 两端相同的实际 description |
|---|---|
| bash(command) | Run a command in the task container. |
| read(path, start?, end?) | Read numbered lines, inclusive and one-based. |
| edit(path, old, new) | Replace exactly one occurrence in a workspace file. |
| localize(issue) | Rank base files and symbols for an issue. |
| search_code(query, k?) | Search base code. Result reports the retrieval backend. |
| get_symbol(name_or_path) | Look up a qualified symbol or path:symbol. |
| finish(message) | End this coding session. |

| 项目 | phase6 R1 | 五个交互会话 |
|---|---|---|
| 调用设置 | deepseek-flash，temperature 0，thinking disabled，tool_choice auto，输出最多 4,096 token | 相同。 |
| 起点 | 先注入封存候选。运行中仍可自行检索。 | 首轮 user 仅题面；开记忆时增加的是 system 中的通用事实。四场均已经在 2–4 轮读到实现。 |
| 步数与退出 | 最多 40 请求；单独 finish 或正常文本可结束，触顶导出当时 patch。还有传输前费用及累计 token 检查。 | 配对及 v3 实际指定 25（start 默认 40）。相同 finish/文本停止方式。五场均为 budget_exhausted，无最终总结轮。 |
| 进度反馈 | observe_progress 记录 Git 差异等诊断；R1 没有打开 no_progress_guard 或 repair notes。步数出现在 harness 配置/日志，并无逐轮倒计时消息。 | 同样没有停滞提醒或倒计时。终端能看到的轮次、余额与批准标签不会自动变成模型指令。 |
| 上下文 | 原始历史；Options 关闭摘要与旧轮压缩。长结果有 16,384 的传输/文本裁剪；传输层按每题累计输入 1,000,000、输出 64,000 和请求预留量把关。 | 每请求 32,768，工具消息上限 2,048，按本地 tokenizer 计数。五场无整段历史压缩；四场配对最高实测输入 16,325，v3 为 20,603。 |
| 工具截断 | 观察 progress 不向模型添加指导。 | 11354 关第 2 轮 2,699→2,048；开第 2、7 轮分别 2,679、2,852→2,048；11541 开第 2 轮 2,578→2,048。11541 关和 v3 没有入窗截断。无截断的 11541 关仍重复 13 次。 |
| 审阅与可见内容 | Docker 内直接执行工具。 | 自动审阅批准后模型收到真实工具结果；接受通常不增加 user 消息。四场没有人为插话。v3 的拒绝原因进 tool 结果，第 16 轮追加的指令进入第 17 轮 user 历史。 |
| 工作树与网络 | 禁网 Docker，固定 /testbed，Git checkout 基线。 | 也禁网，但 tempdir 没有 .git；需审阅的 shell 在分次临时副本中执行。两场 11541 重用上轮绝对 cwd 均遇 ENOENT。11354 开第 8、9 轮在 /tmp 遇权限拒绝。未见必须联网才能编辑或测试的证据。 |

R1 的冻结 50 个实例中 Dask 为 **0**，因此没有同题的 R1 对照轨迹。R1 有 40 场记录到 `progress.product_changes`；这 40 场首次产品变更在第 3–25 轮，中位数为 5。10 场最终为空 patch；同一批 R0 关闭开场候选仍取得 23/50。25 与 40 的轮数差、是否预定位和数据集差异均不能由这组跨题对比单独归因。[phase6 正式评分](phase6-formal-report.md) · [传输预算与预定位](../locagent-harness/phase6_repair.py) · [交互沙箱](../locagent-harness/local_workspace.py)

## 原因排序与最小改动建议

1. **配对四场首先卡在重复复现。** 已证实的是上述完全相同、交替或逐次多加 print 的序列一直延续至最后一轮，且对应工具结果进入下一请求；没有停滞反馈。推测模型缺少从“已复现”转向“提出可证伪的修复并验证”的触发条件。最小试验改动为同一未变工作树上重复复现达到阈值后，仅注入一次选择提示，要求指出新证据或提出最小编辑。触发条件需覆盖 A/B 交替，不能只比较相邻命令。预期减少重复轮；不以生成任意非空 patch 为成功标准。
2. **v3 的产品提案被定向退回。** 已证实 14–16 轮的脚本会移除既有 axis=1 分支，审阅阻止了它们。第 16 轮明确要求保留行为、隔离 dask-expr 测试，之后模型只改测试，符合题面的一部分。第 18 轮权限错误只推迟了首次测试写入；21、22 已成功。推测更具体的“双验收条件”能同时约束产品行为与测试覆盖。最小方案是在退回时增加一句“保留 axis=1，同步核实产品弃用逻辑；若已满足请给出证据”，观察是否产生正确的产品判断。该原因只解释 v3。
3. **25 轮硬停在循环中，双方均缺少收尾信号。** 上限和无提醒已证实；增加轮数后能否自行跳出属于推测。最小改动是仅在剩余 5 轮时发送一次倒计时和验证提醒，维持 25 轮、模型和审阅规则不变。预期为测试和 finish 留出时间。单独增加 15 轮也可能只延长同一循环。

观察到的沙箱可用性问题是暂存路径无法跨命令复用，见 `local_workspace.py` 的 `stage` 和 `terminal_ui.py` 的 `reviewed_shell`。两题都曾恢复为相对路径并继续运行；证据不足以将它列为四场空补丁的主因。本次只记录现象，未修改实现。

## 可选付费验证（未运行）

选 11541、固定项目记忆 off、相同基线/venv/模型、32k、25 轮和自动审阅。各新跑一次，仅实验组在工作树未变且同一复现重复时收到一次转入修复的提示。比较首次产品编辑、重复次数、首次目标 pytest 和独立官方断言。两场最多 50 请求；以本题历史关记忆场 ¥0.02356980 外推，预计约 **¥0.047**。缓存、时段和轨迹会改变实际费用；若两场均按 32,768 输入、4,096 输出满载高峰全未命中，按原实验账本费率约 **¥4.92**。这是估算，未设置或消费新预算；运行前需另行确认限额。
