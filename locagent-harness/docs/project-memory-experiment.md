# Dask 项目记忆配对实验设计

## 实例归属和时间

**SWE-bench Verified 的合格实例数为 0。** 本地从 Verified test parquet 只读 `repo`、`instance_id` 和 `created_at`，得到 500 个唯一实例、12 个仓库，`dask/dask` 为 0。再统计仓库中的公开元数据得到相同结果。Verified 全集最晚的 `created_at` 为 `2023-08-07T19:30:22Z`，早于记忆来源 `dask__dask-10796` 的 `2024-01-15T10:17:11Z`。10796 属于 Loc-Bench，基线为 `3e9ae492934e133547e5eaec5020186fad39898a`。因此指定的 Verified 实验没有可自检的基线，按原约束可执行的请求数和费用均为 0。[Verified 官方数据卡](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified) · [本地 Verified 元数据](../../data/selection/verified-metadata.json) · [Loc-Bench 固定版](https://huggingface.co/datasets/czlll/Loc-Bench_V1/tree/c44cf3b74e07ca642cec841b471a9939907c12a7)

[Loc-Bench 时间元数据](../locbench-memory-metadata.json) 从上述固定版的 `test` parquet 按列读取 `repo`、`instance_id`、`base_commit`、`created_at`。源文件 SHA-256 为 `8df0833c2c1276c5837aab923d489ab97d7654529abe759d0f59242c4978a662`。只保留本地公开清单中的 78 个实例，逐条核对仓库、实例、基线，并将源时间从 Unix 毫秒转换为 UTC 秒。本次 78 个时间均在整秒。输出 SHA-256 为 `32b16c7fb918553a0da3864ddc328a4826f58b2b0ba1c4ac1e56a755c851c4fe`。[公开任务清单](../../locbench-task-independent-20261118/public/tasks.json)

## 可选的 Loc-Bench 替代实验

如同意改用 Loc-Bench，以下两题有可在现有 `dask-10796-env` 中执行的 Array 测试，且各自的评测断言能在无修复的基线上检出失败。本轮只跑离线测试。所有时间来自数据集 `created_at`。

| Loc-Bench 实例 | UTC 时间、基线提交 | 原基线公开测试 | 仅加官方 test_patch 后的原基线 | 选择 |
|---|---|---|---|---|
| `dask__dask-11354` | 2024-08-29 13:04:57 · `31d57d34c1c72c551200355a738bf6cf1b1aed78` | 14 通过，94 排除，0.11s | 9 失败、11 通过，97 排除，0.22s | 候选 1 |
| `dask__dask-11541` | 2024-11-20 09:12:24 · `5b115c4360fec6a4aa6e0edf8ad1d89a87c986dd` | 6 通过，45 排除，0.05s | 1 失败、4 通过，45 排除，0.07s | 候选 2 |
| `dask__dask-11434` | 2024-10-16 14:34:00 · `091f4e9bd226836faeaf30bdc3b5182ba14d22a6` | 1 通过，0.21s | 1 通过，0.22s | 排除，现有环境中的断言不能区分原基线 |

自检从官方固定提交的源码包补齐 `pyproject.toml`、`dask/dask.yaml` 和 `dask/widgets/templates` 的四个 `.j2` 资源。依次核对公开清单内 262、265、264 个 Python 文件与对应上游文件的 SHA-256，再使用 harness 的 `make_capsule(..., "tempdir")` 和 `Workspace.execute` 在 macOS 禁网沙箱内运行。每次都断言 Dask 从工作树导入。沿用只读 Python 3.11.8、pytest 7.4.4、NumPy 1.26.4、pandas 2.1.4，新增依赖 0 个。11354 和 11434 在默认配置下因缺少 dask-expr 的 FutureWarning 被上游 pytest 当作错误。三题自检统一使用 Dask 自带的 `DASK_DATAFRAME__QUERY_PLANNING=False` 设置，仅测试 Array。收集和运行均使用上游 pytest 配置。[11354 源码包](https://codeload.github.com/dask/dask/tar.gz/31d57d34c1c72c551200355a738bf6cf1b1aed78) · [11541 源码包](https://codeload.github.com/dask/dask/tar.gz/5b115c4360fec6a4aa6e0edf8ad1d89a87c986dd) · [11434 源码包](https://codeload.github.com/dask/dask/tar.gz/091f4e9bd226836faeaf30bdc3b5182ba14d22a6)

以下选择器用于复核和事后计分。在干净的公开基线上执行一次，再在单独的评测副本里仅应用该行官方 `test_patch`，执行相同命令。两次都直接运行 pytest，以其退出码和汇总作准。评测副本、测试补丁和本表均不进入模型工作树、项目记忆或提示词。

```sh
# dask__dask-11354
DASK_DATAFRAME__QUERY_PLANNING=False python -m pytest dask/array/tests/test_rechunk.py -k 'rechunk_auto or rechunk_down or rechunk_zero' -q
# dask__dask-11541
DASK_DATAFRAME__QUERY_PLANNING=False python -m pytest dask/array/tests/test_reshape.py -k 'reshape_blockwise or argwhere_reshaping' -q
# dask__dask-11434
DASK_DATAFRAME__QUERY_PLANNING=False python -m pytest dask/array/tests/test_array_core.py::test_broadcast_shapes -q
```

若采用替代实验，两题的正式启动还需要将这六个已核对的资源随各自的基线一同放进运行时清单。当前非 10796 的 Loc-Bench `start --source` 只复制原公开清单所列的 Python 文件。自检是在完整资源副本中完成的。可以复用 10796 的源码验证方法，为这两个固定基线扩展资源清单。沙箱 shell 使用独立环境，需在每条 pytest 命令前加上述环境变量，或在两个独立沙箱的专用 Dask 配置中固定同一选项。单独在宿主 shell 设置不会传入。实验前应在相同的正式入口用脚本化模型或直接探针再验一次资源、解释器和测试，冻结两组相同配置。

## 配对与测量

1. 冻结从 10796 的 v2、v3 事件中经人工确认的通用事实，保存文件摘要、条目和来源会话。A 组 `--project-memory off`，B 组加载这个固定快照；每个 B 会话日记需能复核实际注入的条目和来源。两组各使用独立的新会话、工作树、账本；同题基线、公开原题、venv、显式 dataframe 配置、资源版本均一致。每道题两组各跑一次。第一题 A→B，第二题 B→A；避免手工插话。
2. 两组均使用 harness 配置的 `deepseek-flash`。公共参数为 `session.py start --strategy memory --context-tokens 32768 --steps 25 --tool-result-tokens 2048 --interactive --sandbox tempdir --auto-approve`，使用同一冻结 tokenizer 和 `--test-venv`。禁用自动记忆写入及模型精炼。给审阅与 shell 相同权限。对齐计费时段并记录模型实际 ID、缓存命中/未命中 token。前缀缓存不能由本地独立工作树隔离。
3. 逐轮对齐 `tool`、审阅、供应商回执和账本记录。分别标记查缺失 `.git`、绝对路径被工具拒绝、找已知缺失的可选包、排查相同的权限故障；以这些**浪费轮次的并集**为总数。同一轮混有其他动作计入并列为混合轮。记录首次实际执行目标 pytest 的轮次（仅打印、纯收集、未批准不计，覆盖注册目标的宽选集也计）；从未运行单列。再记录总模型轮数、收据输入/输出 token、实际结算和停止原因。
4. 两组最终 patch 各自在干净基线重放，执行同一组公开测试，再在独立评测副本上应用官方 `test_patch` 执行冻结测试，记录通过、失败、跳过、退出码或应用冲突。报告每题 B−A 的配对差值及原始计数。两题样本只供描述；不同于 10796 的 Array 任务可能很少触发查询规划相关问题。

## 请求数和费用

10796 的 v3 有 25 个唯一回执，输入 291,207（命中 274,176、未命中 17,031），输出 5,266。账本在空闲时段结算 ¥0.04357852。以下按每次会话用满 25 轮估算，以这次实测为单次会话的用量基线。无模型记忆精炼，每轮至多一笔模型请求。提前完成或预算阻断会减少笔数。[v3 回执报告](interactive-real-demo-v3.md) · [DeepSeek 人民币计价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

| 范围 | 会话数 | 最多请求 | v3 相同用量、时段、缓存的预计费用 | 相同用量、全未命中且高峰 |
|---|---:|---:|---:|---:|
| 指定 Verified 队列 | 0 | 0 | ¥0 | ¥0 |
| 两道 Loc-Bench 候选 | 4 | 100 | ¥0.1743 | ¥2.4982 |
| 如另有第三道合格候选 | 6 | 150 | ¥0.2615 | ¥3.7473 |

高峰列按每百万未命中输入 ¥2、输出 ¥8，与实际 token 量有关。项目记忆会改变前缀和后续轨迹。如果其他用量不变且 B 组每轮均额外发送完整 1,024 token，高峰且全未命中时再加至多约 ¥0.1024（两题）或 ¥0.1536（三题）。另按每次实际输入 32,768、输出满 4,096、全未命中且全在高峰计，100 或 150 笔合计分别为 ¥9.8304 或 ¥14.7456。这是按本地目标窗口的满载情形估算。供应商实际分词及账本的保守字节预留仍会影响能跑的轮数。

每个会话有自己的账本，在发送前预留该请求的最高费用，小额度可能提前停机。若给的是总额度，按剩余总额和各会话的分配上限逐次取小值传给 `--limit-cny`。本轮模型请求 0 次、费用 ¥0，待确认替代队列和额度后才运行。
