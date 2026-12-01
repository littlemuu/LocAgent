# Loc-Bench 20 题单轮独立检索：基座与 Phase 3G 配对结果

**在这 20 道开发题上，基座 Top-5 命中 11 题，单轮 GRPO 命中 1 题，下降 50 个百分点。** 基座的 20 次决定均为调用，GRPO 的 20 次决定中有 10 次主动 `NO_CALL`。另有 2 次自由文本拒答 “I cannot fulfill this request with the available tools.”，没有遵循精确 `NO_CALL` 协议，按格式非法计入。该口径将两种拒答分别计数。

RTX 5090 的同一服务进程逐片校验了 Qwen3-4B-Instruct-2507 和 Phase 3G checkpoint-200。基座请求关闭 LoRA，GRPO 请求启用已核验的 adapter，其余推理配置一致。逐题检查请求体散列，确认两组除模型别名外的输入逐字节相同。[权重散列及版本](weight-audit.json)

公开题面前 4,096 字符及两种工具定义作为唯一任务输入。两组使用相同 Qwen chat template、贪心解码、关闭 thinking、最多输出 128 token。每题各推理一次，每个合法调用执行一次；两组按题轮换先后。本实验全程未调用主模型，付费 API 支出 ¥0。

| 模型 | 合法调用/20 | 主动 NO_CALL/20 | 非法/20 | BM25/调用 | 字面检索/调用 | Top-5 | Top-10 | 推理秒 | 推理+工具秒 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| qwen3-4b-base | 20/20（100%） | 0/20（0%） | 0/20（0%） | 19/20（95%） | 1/20（5%） | 11/20（55%） | 11/20（55%） | 17.34 | 17.94 |
| qwen3-4b-grpo | 8/20（40%） | 10/20（50%） | 2/20（10%） | 0/8（0%） | 8/8（100%） | 1/20（5%） | 1/20（5%） | 13.41 | 13.59 |

两组总墙钟用时 97.44 秒，含源码快照核验、BM25 索引、推理、工具与落盘。每组累计秒数仅计各自的请求与工具。检索结果按首个 4 KiB 页中可见的真实文件首次出现顺序去重。未调用或无候选均计未命中。若首个返回页不足 10 个不同文件，Top-10 只评已有文件。

- Top-5 配对：变好 1，变坏 11，持平 8。
- Top-10 配对：变好 1，变坏 11，持平 8。

## 行为变化与首轮失败原因

基座的 11 个命中，在 GRPO 组分别转为 3 次主动跳过、2 次非法文本拒答及 6 次已执行但未命中金标的字面搜索。GRPO 组的 8 次合法调用里，5 次没有返回任何可见文件，另外 2 次返回了非金标文件，只有 1 次命中。这表明这里同时观察到调用倾向、工具选择和字面查询与源码的匹配程度变化。20 个固定开发样本只支持本题单、当前提示及单页检索下的比较。

以 Ultralytics 为例，`augment.py line1500` 将文件名与行号合成了一个连续搜索串，字面检索没有匹配；基座把相近查询交给 BM25，返回了金标文件。Sentence-Transformers 的表现相反，GRPO 直接字面检索 `NoDuplicatesBatchSampler` 返回 4 个文件并命中首位，基座的 `NoDuplicatesBatchSampler.py` 没有候选。Top-5 与 Top-10 相同，是因为两组所有实际首个金标排名均在前五或未命中。

## 代表性题目

优先覆盖非法输出和配对命中变化，再展示跳过、同工具换查询等其他差异。同类型取题单中的第一题。括号为返回页可见文件数。

| 题号 | 基座工具与 query | GRPO 工具与 query | 基座 → GRPO Top-5 |
|---|---|---|---|
| langchain-ai__langgraph-2571 | locagent_retrieve "AsyncPostgresSaver setup method" (3) | 非法或失败（invalid_format） (0) | 1 → 0 |
| locustio__locust-2976 | locagent_retrieve "client_listener method in MasterRunner class" (1) | NO_CALL (0) | 1 → 0 |
| ultralytics__ultralytics-17728 | locagent_retrieve "augment.py line 1500" (1) | search_text "augment.py line1500" (0) | 1 → 0 |
| UKPLab__sentence-transformers-3073 | locagent_retrieve "NoDuplicatesBatchSampler.py" (0) | search_text "NoDuplicatesBatchSampler" (4) | 0 → 1 |
| DS4SD__docling-472 | locagent_retrieve "pandas.read_csv(io.StringIO(decoded_data), sep=\"\\t\")" (0) | NO_CALL (0) | 0 → 0 |

## 冻结题单逐题对照

按冻结题单顺序排列。排名从 1 开始，按首轮返回页内不同文件的首次出现顺序计算。“—”表示返回页中没有金标文件，包括未执行检索的情况。

| 题号 | 基座工具与 query | 基座首个金标排名 | GRPO 工具与 query | GRPO 首个金标排名 |
|---|---|---:|---|---:|
| DS4SD__docling-472 | locagent_retrieve "pandas.read_csv(io.StringIO(decoded_data), sep=\"\\t\")" | — | NO_CALL | — |
| dask__dask-11609 | locagent_retrieve "to_dask_dataframe" | — | NO_CALL | — |
| ultralytics__ultralytics-17728 | locagent_retrieve "augment.py line 1500" | 1 | search_text "augment.py line1500" | — |
| UKPLab__sentence-transformers-3073 | locagent_retrieve "NoDuplicatesBatchSampler.py" | — | search_text "NoDuplicatesBatchSampler" | 1 |
| ultralytics__ultralytics-17499 | locagent_retrieve "Results.save_crop" | 1 | search_text "Save_crop method" | — |
| langchain-ai__langgraph-2724 | locagent_retrieve "RunnableConfig configurable thread_id" | — | NO_CALL | — |
| langchain-ai__langgraph-2571 | locagent_retrieve "AsyncPostgresSaver setup method" | 1 | 非法或失败（invalid_format） | — |
| vitalik__django-ninja-1349 | locagent_retrieve "HttpUrl response schema" | 1 | search_text "HttpUrl" | — |
| UKPLab__sentence-transformers-3126 | locagent_retrieve "CrossEncoder.py rank method score handling" | 1 | search_text "CrossEncoder.py" | — |
| fortra__impacket-1636 | search_text "SOCKS server listens on all interfaces" | — | search_text "SOCKS server listens on all interfaces by default" | — |
| locustio__locust-2976 | locagent_retrieve "client_listener method in MasterRunner class" | 1 | NO_CALL | — |
| dask__dask-10796 | locagent_retrieve "cumsum axis" | 3 | 非法或失败（invalid_format） | — |
| dask__dask-10750 | locagent_retrieve "set_index npartitions \"auto\"" | 1 | search_text "npartitions=\"auto\"" | — |
| flet-dev__flet-4554 | locagent_retrieve "tool.poetry.dependencies private_package" | — | NO_CALL | — |
| dask__dask-11491 | locagent_retrieve "map_blocks new_axis output shape" | 1 | NO_CALL | — |
| DS4SD__docling-442 | locagent_retrieve "image placeholder location in docx parsing" | — | NO_CALL | — |
| ultralytics__ultralytics-17810 | locagent_retrieve "segmentation training label generation" | — | NO_CALL | — |
| fulcrumgenomics__prymer-99 | locagent_retrieve "OffTargetDetector._to_amplicons" | 1 | NO_CALL | — |
| SYSTRAN__faster-whisper-1141 | locagent_retrieve "PR #856" | — | NO_CALL | — |
| sqlfluff__sqlfluff-6554 | locagent_retrieve "RF01.py" | 1 | search_text "duckdb" | — |

[40 条逐题结果](per-case.jsonl) · [评分前预测](predictions.jsonl) · [封存摘要](predictions.sha256) · [运行配置](run.json)
