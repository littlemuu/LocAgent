# Dask v2、v3 项目记忆离线提取

2026 年 11 月 29 日在本地重放两份 `dask__dask-10796` 会话 JSONL。以下命令只预览候选，未写入项目记忆，模型请求为 0，本轮费用为 ¥0。日志在原录制机器的 `runs/` 下。

```sh
.venv/bin/python locagent-harness/project_memory_extract.py \
  locagent-harness/runs/interactive-real-20261128-180921-16066.jsonl \
  locagent-harness/runs/interactive-real-20261128-203007-17930.jsonl
```

| 会话 | 轮次 | 类别 | 可供确认的候选 |
| --- | --- | --- | --- |
| v2 | 启动 | env | 测试解释器位于 `$VIRTUAL_ENV/bin/python`。 |
| v2 | 1 | env | tempdir 源码副本没有 `.git`。 |
| v3 | 启动 | env | 测试解释器位于 `$VIRTUAL_ENV/bin/python`。 |
| v3 | 1 | env | tempdir 源码副本没有 `.git`。 |
| v3 | 3 | tool | 文件工具使用工作区相对路径。 |
| v3 | 9、12 | pitfall | 对已有相同命中的搜索，先运行聚焦测试。 |
| v3 | 10、25 | test | `python -m pytest <test-selector> -k <expression> -q`，本次筛选约 2 秒。 |
| v3 | 11 | env | 测试环境缺少可选包 dask-expr。 |
| v3 | 18 | pitfall | edit 被权限拒绝时检查源码副本的写权限。 |

v2 得到 2 条，v3 得到 7 条。两个会话都记录了沙箱预检读到的解释器，且与配置的 venv 一致。候选仅保留沙箱中的环境变量。v2 第 1 轮的 Git 命令在 stderr 返回仓库错误。该会话在执行 pytest 之前达到输入预算。结束后的独立复测不计入会话中的成功命令。[v2 会话记录](interactive-real-demo-v2.md)

v3 第 1 轮的审阅意见指出副本没有 `.git`。第 3 轮实际拒绝了一次绝对路径读取。第 11 轮尝试导入 `dask_expr`，Python 返回 `ModuleNotFoundError`。第 18 轮的 edit 因副本文件权限被拒。上一轮已修复复制时的权限，故该候选只描述错误发生时的检查方法。[v3 审阅与权限修复记录](interactive-real-demo-v3.md)

v3 第 10、25 轮实际运行的测试命令如下。两轮通过 `tail` 读取输出结尾，pytest 都报告 94 passed、2,276 deselected，用时分别为 1.93 秒和 1.89 秒。提取器同时核对命令形态和 pytest 的成功汇总，随后用占位符替换测试路径和筛选表达式。下方原命令仅供核对这次历史会话。

```sh
python -m pytest dask/dataframe/tests/test_groupby.py -k "cumulative or cumsum or cumprod or cumcount" -q
```

同一轮的审批、模型提案、工作记忆、patch 和外部复测结果不作为测试执行证据。审阅退回只识别已有映射的通用原因，逐字反馈及涉及具体修复方案的退回不生成项目记忆。

将两份原日志的候选在内存中按正式存储规则合并，得到 7 条不同的事实。以原始 JSONL 作来源核验，调用正式加载器并使用本地 Flash tokenizer，得到以下结果。预览过程中没有创建仓库记忆文件。

| 当前 Loc-Bench 任务 | 实际载入 | 段落 token | 来源过滤结果 |
| --- | ---: | ---: | --- |
| 10750 | 0 | 0 | 7 条来自较晚的任务 |
| 10796 重跑 | 0 | 0 | 7 条均来自本题 |
| 11354 | 7 | 137 | 全部来自严格更早的 10796 |
| 11541 | 7 | 137 | 全部来自严格更早的 10796 |

## 本轮回归

新增 61 项测试，其中存储与来源校验 30 项、提取规则 20 项、会话与 CLI 11 项。完整 harness 离线回归于 macOS 宿主通过，共 **225 passed in 28.51s**。其中 7 项原生隔离测试需要宿主允许启动 `sandbox-exec`。另在临时数据目录用真实 Dask venv 运行四轮 `start --scripted --interactive --auto-approve`，结果为 `finish_tool`，产生预期的探针 patch，记忆写入 0 次，供应商请求 0 次。[回归输出](../runs/project-memory-regression.log)

```sh
PYTHONPATH=locagent-harness:e2e-preparation-v1/.venv/lib/python3.12/site-packages \
  HF_HUB_OFFLINE=1 .venv/bin/python -B -m pytest -q --ignore=locagent-harness/runs locagent-harness
```
