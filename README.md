# LocAgent × OpenHands

## 项目导航

- **上游原版**保存在 [`master` 分支](https://github.com/littlemuu/LocAgent/tree/master)。
- **自研 harness** 的代码集中在 [locagent-harness/](locagent-harness/)，从[会话入口](locagent-harness/session.py)可追到[工具调用与修复循环](locagent-harness/loop.py)。
- **项目级报告**位于 [docs/](docs/)，可从[报告索引](docs/REPORTS_INDEX.md)按实验阶段查阅。
- **Harness 专题报告**位于 [locagent-harness/docs/](locagent-harness/docs/)，涵盖[上下文记忆](locagent-harness/docs/context-memory.md)和[可观测性](locagent-harness/docs/observability-report.md)。
- **自研修复成绩**取自 Phase 6 的 50 道冻结题。按列加总可核验 R0 为 23/50、R1 为 25/50。[脱敏逐题表](locagent-harness/docs/phase6-holdout50.csv) · [冻结题单](freezes/holdout-v1/ids.txt)
- **OpenHands 对照实验**归档于 [holdout50-final-run-20261117/](holdout50-final-run-20261117/)，A/B/C 三组结果见[最终报告](holdout50-final-run-20261117/delivery/FINAL_REPORT_ZH.md)。
- **小模型检索评测**比较两个检查点在同一批 20 题上的开场查询和金标文件排名。[逐题对照](locagent-harness/paired_eval/pure-opening20-20261201/report.md)
- **Dask 失败回放**展示如何从已有轨迹识别重复探查和工作目录错误。[离线分析](docs/dask-offline-replay.md)
- **会话查看与恢复**可直接查看[会话列表、轮次与策略对比](locagent-harness/docs/session-viewer/report.md)和[中断恢复实录](locagent-harness/docs/resume-demo/report.md)。
- **三分钟离线演示**用本地录像和六张截图展示人工审批、上下文压缩与断点续跑。[操作步骤](locagent-harness/docs/offline-demo-3min.md)

## 核验自研 harness 的 25/50

2026-11-24 的 Phase 6 在同一批 SWE-bench Verified 题上比较两种开场。R0 直接从题面开始，R1 在第一次请求前加入已封存的候选文件和函数。逐题表按冻结题单排序，只保留公开实例 ID 和两组官方报告里的 `resolved` 标志（1 为解决，0 为未解决）。两组都解决 19 题，仅 R0 解决 4 题，仅 R1 解决 6 题，两组均未解决 21 题。[逐题 CSV](locagent-harness/docs/phase6-holdout50.csv) · [冻结题单](freezes/holdout-v1/ids.txt)

在仓库根目录执行下面的命令，应输出 `R0 23/50, R1 25/50`。

```sh
awk -F, 'NR > 1 {r0 += $2; r1 += $3} END {printf "R0 %d/%d, R1 %d/%d\n", r0, NR-1, r1, NR-1}' locagent-harness/docs/phase6-holdout50.csv
```

## OpenHands 对照实验（2026-11-18）

冻结的 Verified holdout50 一次性 A/B/C 实验与审阅已完成。原始 resolved 为 A 21/50、B 20/50、C 20/50，三项预注册精确 McNemar / Holm p 均为 1；本轮未提供 C 更优的证据。供应商余额不足和 harness 日志/评分不一致均保留原结果，没有补跑或重新评分。

- [最终实验报告](holdout50-final-run-20261117/delivery/FINAL_REPORT_ZH.md)
- [150 组逐题结果](holdout50-final-run-20261117/delivery/ABC-per-task.csv)
- [预注册口径](holdout50-final-run-20261117/PREREGISTRATION_ZH.md)
- [GitHub 代码快照范围与复现边界](docs/GITHUB_SNAPSHOT_ZH.md)

本分支继承原 LocAgent 的 `master` 历史、源码和许可证，并汇集本地 OpenHands 项目的代码、测试、各版本冻结副本与实验脚本。历史实验授权已消费；仓库中保留授权记录不代表允许再次运行付费实验。

## 在本机工作树复跑离线 pytest

以下命令在统一分支的工作树根目录执行，复用主工作树已有的 Python 环境、Loc-Bench 冻结题面、源码、评分器和 tokenizer。首次运行会为缺少的资产创建本地符号链接。原生隔离用例需要 macOS 的 `sandbox-exec` 或 Linux 的 `bwrap`。

```sh
assets=$(git worktree list --porcelain | sed -n '1s/^worktree //p')
mkdir -p locagent-harness/runs
for asset_path in benchmarks locbench-task-independent-20261118 locbench-localization-preflight-20261118 locagent-harness/runs/tokenizer-flash-1017; do
  if [ -d "$assets/$asset_path" ] && [ ! -e "$asset_path" ]; then
    ln -s "$assets/$asset_path" "$asset_path"
  fi
done
export HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 DO_NOT_TRACK=1 LITELLM_LOCAL_MODEL_COST_MAP=True
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PAIRED_EVAL_ASSET_ROOT="$assets"
"$assets/.venv/bin/python" -B -m pytest -p no:cacheprovider -q locagent-harness/test_*.py
PYTHONPATH="$PWD/runtime" V8_LEGACY_ROOT="$PWD/vendor/legacy" V8_RETRIEVAL_PYTHON="$assets/.venv/bin/python" \
  "$assets/.venv/bin/python" -B -m pytest -p no:cacheprovider -q tests
```

本次合并回归中，以上两组分别通过 285 项和 48 项。另用主工作树保存的验收用例与冻结数据测试合并后的代码，Phase 6/7 通过 15 项，Phase 8 CPU 通过 26 项。

## 终端交互

在仓库根目录运行本地示例，使用已缓存的 Python 文件、真实检索索引和脚本化模型。修改发生在临时副本中。下面两条命令任选一条。

```sh
scripts/demo_interactive.sh           # 手动确认
scripts/demo_interactive.sh --guided  # 自动演示插话、批准编辑、拒绝 rm
```

在编辑 diff 出现时输入 `i`、回车、输入一句追加指令，再输入 `y`。到 `rm target.py` 时输入 `n`，观察工具怎样把「用户拒绝」送回 Agent。`e` 会取消当前动作，并把修改意见作为工具结果返回。运行中也可先键入 `i` 再回车，界面会在确认处或下一轮组装请求前接收指令。已发送的请求使用原输入。录制可用 `asciinema play locagent-harness/docs/interactive-demo.cast` 播放。[彩色终端实录](locagent-harness/docs/interactive-demo.cast)

`session.py start`（修复）和 `locate`（只读定位）均支持 `--interactive`。终端订阅刷盘后的 JSONL 事件，显示工具参数、结果摘要、压缩策略及前后 token、回执用量和累计结算。检索最多列出五个不同文件，沿用返回顺序，BM25 取该文件首个返回实体在同一索引上的分数。fixture 没有供应商用量回执，相应数字显示【待确认】。

- `--auto-approve` 自动同意本次交互进程的动作。它与 `--interactive` 合用可保留事件流并跳过询问；普通批处理仍按原入口运行。
- `--command-rules FILE.json` 可覆盖[命令分级列表](locagent-harness/interactive_rules.json)。常用只读形式直接执行，未知命令、未列入的选项、管道、重定向及 shell 展开会要求确认。`pytest` 按任务约定直接运行，测试自身可以执行代码。
- `edit` 在写入前显示统一 diff。需确认的 shell 命令获准后在一次性任务容器副本内执行；若工作区有改动，还会显示实际 diff。批准后接管副本，拒绝或反馈会丢弃它。容器提交和文件树比对可能较慢，容器内存中的后台进程不会随快照复制。带挂载卷的容器无法安全复制时，工具返回错误。
- Ctrl-C 后用 `e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py resume <session_id>` 继续。带凭证的原会话仍需提供 `--credentials` 文件路径。恢复沿用原来的交互设置、检查点和账本；先前的自动批准不会延续。回执缺失时停下来对账。可用原有 `session.py replay <session_id>` 查看事件。

### 无 Docker 的交互修复

`session.py start --interactive --sandbox auto` 先探测 Docker 守护进程。Docker 不可用时，任务源码根目录含 `.git` 就使用 worktree，否则复制到 tempdir。启动和恢复时均打印选定的隔离方式。也可显式指定 `--sandbox docker|worktree|tempdir`。缓存的 Loc-Bench 题按公开清单逐文件校验；dev24 可使用已有的 phase4 缓存，或用 `--source DIR` 提供该任务的源码。普通非交互入口沿用原有行为。

本地工作区从任务源码创建私有副本。worktree 使用私有 Git 对象库和独立 HEAD，避免向原仓库写引用或引入上游提交历史；需要支持 `git worktree add --relative-paths` 的 Git。shell 在 macOS 的 `sandbox-exec` 或 Linux 的 `bwrap` 中运行，使用独立 HOME、受限文件访问和禁用网络的环境。获准的有副作用命令只在候选副本执行一次。终端显示文件 diff，批准后接管封存的副本，拒绝则丢弃。源码缓存保持只读，`runs/<id>.workspace/` 保存恢复所需的文件检查点，应与 JSONL 和账本一起保留。恢复沿用创建会话时的后端；已有 Docker 检查点仍依赖 Docker。

离线验证可在仓库根目录运行以下命令。脚本模型在临时工作区创建、编辑并读取一个样例文件，无需凭证。

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py start \
  --id dask__dask-10796 --interactive --sandbox auto --scripted \
  --steps 4 --context-tokens 8192 --strategy memory
```

付费演示另用 [真实交互录制脚本](scripts/demo_interactive_real.sh)。收到预算确认后，以 `--limit-cny 0.5` 启动；最多 12 轮，使用同一个会话账本。脚本用 asciinema 只录终端输出，预定文件为 `locagent-harness/docs/interactive-real-demo.cast`。演示题面会明确要求提议一次可拒绝的临时文件写入。测试依赖是否齐全、模型是否采纳反馈，以实际日志为准。

Dask v2 使用原始题面、任务专用只读 venv 和 20 轮上限。先用 `e2e-preparation-v1/.venv/bin/python -B locagent-harness/dask_preflight.py` 在断网副本内跑目标测试。启动与恢复时，终端显示实际隔离后端和 Python 路径。预算确认后，通过 `scripts/demo_interactive_real.sh --v2 --limit-cny 0.5` 录制，由操作者现场决定是否插话和接管 diff。[准备步骤与离线自检](locagent-harness/docs/interactive-real-demo-v2.md)

新建交互修复默认将单条工具内容限制为 2,048 token，可用 `--tool-result-tokens N` 调整。终端显示超预算后的窗口缩减、工作记忆和截断事件。v2 第 5 轮的离线回放与 v3 启动入口见[回放报告](locagent-harness/docs/interactive-v3-budget.md)。

## 跨会话的项目记忆

新建修复会话（`session.py start`）和定位会话（`locate`）默认使用 `--project-memory auto`。例如 Dask 的记忆保存在 `locagent-harness/runs/project-memory/dask__dask.md`。`--runs-dir DIR` 可指定 harness 数据目录。用 `--project-memory off` 关闭读写，也可传数据目录中 `project-memory/` 下的 Markdown 文件名或完整路径来选择固定快照。文件头绑定仓库。设计参考了会话启动时读取项目说明、限制载入量的做法。[Claude Code 项目记忆](https://code.claude.com/docs/en/memory) · [Codex 项目指令](https://developers.openai.com/codex/guides/agents-md)

启动时，harness 把符合时间条件的完整条目放进第一条 system 消息的独立段落。默认上限 1,024 token，可通过 `--project-memory-tokens N` 调整。终端显示是否加载、实际条数、token 数和截断提示。计数优先使用固定版本的本地 Flash tokenizer，缺少 tokenizer 时用 UTF-8 字节数作保守上限。恢复会话沿用日志中的启动快照。批量评测沿用原有入口和提示词。

会话结束后，按规则从已执行工具、隔离探针和审阅记录提取候选，逐条用 `y` 写入、`n` 跳过或 `e` 编辑并再次确认。`--auto-approve` 默认只批准工具；同时显式指定 `--memory-auto-write` 才会自动批准候选。无交互终端时，可事后从已完成的会话导入并确认。每次加载、提议、批准和写入都可从 JSONL 复核。管理命令另建操作日志，保留原会话记录。

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py memory show --repo dask/dask
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py memory edit --repo dask/dask
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py memory edit --repo dask/dask \
  --from-session interactive-real-20261128-203007-17930
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py memory clear --repo dask/dask
```

`env`、`test`、`layout`、`tool`、`pitfall` 使用受限的通用表述。测试命令可以保留调用方式和耗时，题目专属的测试路径、节点名和筛选式用占位符表示。条目保留来源会话和 UTC 写入时间。在 benchmark 会话中，harness 用固定元数据核对仓库、实例、基线和 `created_at`，并从原始已完成日志核实该条观察。仅严格早于当前题的其他题目可供加载。缺少来源日志或未获观察证实的手工编辑会被过滤。项目记忆和会话内的 `--strategy memory` 可分别配置。[Dask v2/v3 候选与原命令核验](locagent-harness/docs/project-memory-extraction.md) · [配对实验方案和费用估算](locagent-harness/docs/project-memory-experiment.md) · [两道 Dask 题的实跑结果](locagent-harness/docs/project-memory-pair-results.md)

## 本地会话查看器

[界面报告与截图](locagent-harness/docs/session-viewer/report.md)记录了 Dask 单轮压缩和 Sphinx 两策略对比的实际案例。

在仓库根目录运行以下命令，生成可直接打开的单文件 HTML。生成器只使用 Python 标准库（macOS / Linux），无需安装前端依赖、启动服务或提供凭证。浏览器在本地切换轮次，刷新数据时重新生成页面即可。

```sh
python3 -B locagent-harness/session_viewer.py
open locagent-harness/runs/session-viewer/index.html
```

Linux 可用 `xdg-open` 或从文件管理器打开同一文件。用 `--runs DIR`、`--replay DIR`、`--output FILE.html` 可覆盖默认路径。页面从 `locagent-harness/runs/<id>.jsonl` 读取 harness 会话，也识别已有的 `runs/locbench-memory60-*/<题目>/<策略>/session.jsonl`。缺少终态的日志显示为中断，详情注明进程状态未知。相同轮次在 resume 后重做时展示最后一次尝试，已记录的同一轮回执按轮去重。总 token 使用回执的输入与输出之和，缺回执的统计显示【待确认】。

**演示路径**　列表搜索 `dask__dask-10796/memory`，打开第 9 轮查看 8,192 预算线、3 条新增记忆和归档原文。策略对比选择 `sphinx-doc__sphinx-8551`、8,192 预算、第 28 轮，可展开查看两组保留和丢失的锚点。三张实际页面截图见[列表](locagent-harness/docs/session-viewer/list.png)、[详情](locagent-harness/docs/session-viewer/session.png)和[对比](locagent-harness/docs/session-viewer/compare.png)。

策略对比读取 `docs/offline-replay-r1/per-case.json` 和 `round-evidence.json`，按轨迹 ID、摘要及轮数匹配。后者保存原评分器已计算的逐轮可见项和保留项。旧回放只有逐轨迹汇总时，仍可查看汇总，逐轮内容显示【待确认】。如需从原始归档重新导出逐轮证据，可使用已有离线回放环境：

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/replay_context_memory.py \
  --viewer-details --output locagent-harness/runs/viewer-offline-export
python3 -B locagent-harness/session_viewer.py --replay locagent-harness/runs/viewer-offline-export
```

新的 harness 日志在压缩事件中保存替换前后内容，预算事件保存当轮记忆快照。对于旧日志，页面只在已有 checkpoint 或工具记录足以比对时展示整轮原文差异。工作记忆按条目比较，具有稳定身份的测试命令、最后一个完整栈或带 ID 的条目可以显示为修改；其他不同条目分别列为新增、删除。测试使用显式标记为示例的 fixture。

## Loc-Bench 中断恢复演示

查看已经完成的实跑可以直接打开[中文报告与三张截图](locagent-harness/docs/resume-demo/report.md)。在本机从仓库根目录运行以下命令可只读回放这次会话，并刷新静态页面。

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/session.py replay resume-memory-demo-20261127
python3 -B locagent-harness/session_viewer.py
open locagent-harness/runs/session-viewer/index.html
```

要**新开一次付费演示**，在已有 Loc-Bench 固定 20 题数据、冻结 tokenizer 和实验虚拟环境的机器上运行：

```sh
scripts/demo_resume.sh
```

脚本新建带时间戳的会话，选用 `dask__dask-10796`、`memory` 策略和 8,192 输入预算。启动与恢复共用 ¥0.50 的会话账本。凭证从现有的 `~/.config/locagent/deepseek.env` 读取；若位置不同，可用 `CREDENTIALS` 指定文件路径。要同时截图，可设置 `SCREENSHOTS_DIR` 并使用本地 Node.js 和 Chrome。

1. `session.py locate` 等到含工作记忆的压缩请求结算、工具尚未执行时向自身发 SIGINT。脚本检查退出码 130，保存中断日志前缀的摘要及已结算回执。
2. `session.py resume <id>` 从原账本和检查点继续。`session.py replay <id>` 导出完整回放。
3. 脚本逐笔核对请求和回执、比对工作记忆、封存预测后评分，写入 `locagent-harness/runs/<id>/verification.json`，并生成查看器页面。新运行的轮数、中断点和花费取决于模型实际回复。若未到达演示中断点，脚本保留日志并退出。

## 阶段 1 历史说明

以下段落保留阶段 1 当时的状态，不代表当前实验进度。

研究问题：**定位改进是否提升 Coding Agent 的端到端修复率？** 定位是手段，SWE-bench resolve 率是主要目标，当前尚未得出效果结论。

日常开发在本目录使用独立 `runtime/`、`data/dev37/` 和根目录 `.venv`：

```sh
./dev bootstrap   # 仅首次：本地锁定轮包，断网安装；已有环境拒绝覆盖
./dev test        # 离线单元与实际 SDK 测试
./dev regression  # 原 37 题离线回归
./dev verify      # 核验阶段 1 冻结哈希
```

验证输出要求新目录；如需重跑先归档相应 verification 子目录。统一路径配置在 `project_config.json`。旧 `workspace/` 与 `legacy/` 为保留的历史档案，原路径与原实验报告不改写；日常入口不依赖它们指向的旧环境。

阶段 1 报告见 `docs/STAGE1_REPORT_ZH.md`，协议与端到端设计见 `design/`，冻结清单见 `freezes/stage1-lock.json`。本轮未调用付费 API、未生成真实向量、未执行 holdout 或云端修复评测。交付阶段 1 后停止。

---

以下为迁移前项目介绍，保留历史上下文；其中状态与命令不作为当前日常入口。

# LocAgent / OpenHands 项目

当前工作入口：`workspace/`。本目录将当前代码、历史实验、原版依赖与基准源码集中管理；原工作区保留。

**最新开发（2026-11-16）**：v8 完整混合检索已接入实际 OpenHands SDK，40项离线测试和端到端演示通过；真实向量与付费调用尚未启用。见 [v8 接入与复现](docs/V8_OFFLINE_INTEGRATION_ZH.md)。


**真实向量恢复（2026-11-16）**：已核验9,846个文档向量及60个查询向量，历史排名复现通过；与37题预统计输入匹配为0。编码前需处理重复限定名及固定题面查询长度，当前仍无新增付费调用。见 [恢复结果与37题覆盖](docs/V8_REAL_VECTOR_RECOVERY_RESULT_ZH.md)。

**最近真实验证（v7）**：六题自检提示 v7 已真实完成，12/12组、46请求，无技术中止。平均 Recall@5 从73.61%升至80.56%，首位命中均5/6；已曝光开发题各跑一次，不代表稳定泛化收益。新增响应计量费用上界0.517462元，累计472请求/5.490738元。

先读 [当前进度](docs/STATUS_ZH.md)、[目录与架构](docs/ARCHITECTURE_ZH.md)、[开发与复现](docs/DEVELOPMENT_ZH.md)。历史报告见 [报告索引](docs/REPORTS_INDEX.md)，开发记录见 [日志索引](docs/LOGS_INDEX.md)。最新完整结果：[六题自检报告](workspace/verification/sdk-finish-selfcheck-v7-live/REPORT_ZH.md)。

| 目录 | 内容 |
|---|---|
| `workspace/` | 当前完整代码、tests、experiments、engine_adaptation、verification 与原历史资料，保持原相对结构 |
| `legacy/locagent-demo/` | 原 LocAgent 代码、服务/界面及历史记录 |
| `legacy/locbench-adapter/` | 原基准适配器 |
| `benchmarks/` | batch134 基准资料，各适配版本引用的白名单 Python 源码快照及父清单 |
| `docs/` | 新的项目导航、当前结论、开发说明与分类索引 |
| `scripts/` | 仅做本地完整性检查和关键离线回归的入口 |
| `migration/` | 来源映射、复制文件哈希、排除清单与验证记录 |

原冻结计划包含旧绝对路径，完整保留，不能批量替换路径后声称仍是同一冻结计划。旧环境通过两个明确的本机符号链接复用，基准快照已另行收集；本次是本机项目整理，并非已经完成跨机器可移植化。**暂时保留旧目录**；以后迁移运行路径需要生成新计划并验证。已消费的真实授权不会因复制获得新的使用次数。

没有复制 `.env`、本地 provider 配置、虚拟环境实体或缓存；`.env.example`、依赖锁与本机环境位置保留。整理没有模型请求、费用或上传。旧 `workspace/README.md` 是历史时间线，当前状态以本首页及 docs 为准。
