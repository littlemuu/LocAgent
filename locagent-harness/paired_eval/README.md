# 单轮检索路由的 Loc-Bench 配对实验

本分支在现有文件定位循环 `locbench_multistep.run_case` 的工具分派处接入 Phase 3G Qwen3-4B GRPO。小模型可审阅主 Agent 的检索提案，也可独立选择开场检索。主 Agent 继续读取原文件、判断证据和提交排序。现有调用方省略 `router` 时执行原工具。配对启动器默认使用 baseline 和离线模型。

## 运行入口和配对控制

从本实验 worktree 根目录运行以下离线命令。`ASSETS` 指向存有原 Loc-Bench 公开题面、基础版本源码、冻结的 Flash tokenizer 及 scorer 的仓库。独立 worktree 复用原工作区中这些已有的本地资产。输出目录须为新目录。

```sh
ASSETS=/Users/xiaomu/Projects/LocAgent-OpenHands
"$ASSETS/.venv/bin/python" -B locagent-harness/paired_eval/subset.py --asset-root "$ASSETS"
"$ASSETS/.venv/bin/python" -B locagent-harness/eval_retriever_router.py \
  --asset-root "$ASSETS" --retriever-router paired --output /tmp/locbench-router-rehearsal
PAIRED_EVAL_ASSET_ROOT="$ASSETS" "$ASSETS/.venv/bin/python" -m pytest -q \
  locagent-harness/test_retriever_router.py locagent-harness/test_paired_retrieval_eval.py
```

`--retriever-router baseline|small_model|paired` 可单独诊断一组或跑完整配对。默认 dry-run 固定使用题单前三题的真实快照与 BM25，两侧模型均使用脚本回复。正式实验使用 `--execution live --retriever-router paired`、`--small-model-endpoint http://127.0.0.1:8000/v1`、`--small-model-id qwen3-4b-grpo`、本机 0600 凭证文件路径参数 `--credentials` 及共享的 `--limit-cny 6`。自托管服务的模型加载与单独计费见[算力和预算](estimates.md)。

题单复用已有 multistep20 的 SHA-256 固定种子抽样，先排除冻结 holdout ID，再按摘要排序从 78 题取前 20。每次启动都重建题单并验证有序摘要。两臂交替先后，以减小总是某一臂先暖缓存的影响。同题共享经逐文件散列验证的源码快照，分别初始化检索器、工具缓存与路由状态。两臂均使用冻结的 `deepseek-flash`、temperature 0、关闭 thinking、memory 策略、保留最近 3 轮。主模型每题最多 12 轮，输入上限 8,192、输出上限 2,048 token，最多执行 64 次只读工具，每次最多返回 4 KiB，整题最多 96 KiB。[完整题单](cohort.json) · [原多轮定位实验](../docs/locbench-multistep20/report.md)

## 独立首轮检索

`--retriever-router blind_first_turn` 将 Baseline 与盲检索组成一对。每题先让 Qwen 根据公开题面前 4,096 字符和两个工具定义独立决策一次，此时主模型尚未发出请求。有效调用的实际返回页随工具名、参数进入主模型首轮历史，并计入同一份工具次数和证据字节预算。明确跳过、参数非法或超时则直接开始原主模型流程。此后每项检索都由主模型直接执行。

盲检索的轮次为 0，主模型请求从第 1 轮起算。评分器在预测封存后，用首轮实际返回页中的文件路径计算 `small_model_first_turn_hit`。基线第 1 轮可能并行提出多个检索，`main_first_turn_searches` 按原顺序完整保留。真实三题实验使用 `--execution live --smoke --retriever-router blind_first_turn --limit-cny 1`，两组共用一份账本。

## 审阅主 Agent 提案的单轮协议

介入点是主 Agent 提出参数有效、`offset=0` 的 `locagent_retrieve`（标识符 BM25）或 `search_text`（源码字面搜索）。小模型可以跳过、保留或改写这次检索。列文件、翻页、按行阅读和最终作答仍由主 Agent 直接执行。因此实验衡量的是已有检索机会上的干预收益；主 Agent 从未发起检索的题，两臂都没有路由机会。

请求含固定系统指令、两个工具的 OpenAI function schema 和一个用户消息。用户消息是以下结构的 JSON 字符串。`issue` 取公开题面的前 4,096 个字符，`proposed` 来自本轮主 Agent。输入只含这两项，评分文件和历史轨迹均无传入接口。服务采样温度为 0，单次最多输出 128 token，关闭 thinking。每个合格检索机会至多请求一次。

```json
{"issue":"定位导入失败的实现","proposed":{"name":"locagent_retrieve","arguments":{"query":"load_config","offset":0}}}
```

训练格式的一次合法回复如下。也兼容 OpenAI chat completions 的单个 `message.tool_calls`，其中 `function.arguments` 是 JSON 字符串。训练模型可用自然语言表示无须工具；本实验通过提示约定精确的 `NO_CALL`，以便区分跳过与损坏的回复。适配器也兼容空的 thinking 标签。

```text
<tool_call>{"name":"search_text","arguments":{"query":"load_config","offset":0}}</tool_call>
```

两个工具都要求 `query` 和 `offset`，禁止多余字段或重复 JSON 键。`query` 为 1–256 个字符的非空白字符串，`offset` 必须是整数 0。回复须有一个 choice，服务返回的 `model` 须匹配所请求的 adapter 别名。启动服务时还需在加载一侧核验实际权重与 `run.json` 记录的预期散列；OpenAI-compatible 响应只回报别名。只接受本机回环服务或本机已转发的端口。实际采用新工具后，会把新工具及参数写入主 Agent 后续对话，使其能按真实查询翻页。

| 观测 | 动作和日志 |
|---|---|
| 一次合法检索 | 执行该工具，返回受同一预算约束的结果，记录 `call` |
| 精确 `NO_CALL` | 记录 `no_call`，返回 `retrieval_skipped`，保留主 Agent 后续轮次 |
| 格式、工具或参数非法 | 原样执行主 Agent 的检索提案；原因含 `invalid_format`、`multiple_calls`、`unknown_tool`、`missing_required`、`invalid_arguments` |
| 服务超时、连接/HTTP 错误、模型别名不符 | 原提案接管，分别记录 `timeout`、`endpoint_error`、`model_mismatch`；默认超时 10 秒 |
| 路由工具执行报错或连续两次路由检索返回空结果 | 当次执行原提案，记录 `tool_error` 或 `consecutive_empty_results`；字面空串与 BM25 的无命中文案均识别为空 |
| 只剩最后一次工具调用额度 | 将这一额度留给原提案，记录 `tool_budget_reserve`，小模型请求数不增加 |

已实际执行的空查询与回退调用分别消耗工具额度。路由决策、实际调用、回退原因和成功阅读记录随题输出。小模型故障只影响该机会；主模型请求发生不确定扣费或触及共享上限时，启动器停止批次并留下账本、`stop.json` 和已完成的预测行。只有预定矩阵全部写完才发布配对成绩。

## 指标与核验

- `first_hit_round` 取检索返回页或成功读到的源码中首次出现任一金标文件的主模型轮次，从 1 起算。目录枚举、未交付的尝试和模型自己猜出的路径不计入；未命中记 `null`。`first_gold_read_round` 单列首次读到金标原文件的轮次。
- `acc_at_5` 使用原 Loc-Bench `methods.metrics`，对最终提交排名去重后取前五，命中任一金标为 1。没有提交的题按空排名评分，无金标返回 `null`。先封存逐题预测及 SHA-256，再核验并读取 scorer 和金标。报告只在两组均有成绩的同题上计算变好、变差和持平。
- `tool_call_count` 计实际执行的只读工具，包括先执行失败而触发回退的尝试。`finish` 是提交，`NO_CALL` 是路由决策，两者都不增加工具数。`duplicate_call_rate` 为同题同臂中重复出现的（工具名，规范化参数）次数除以实际工具数，零次调用记 0。
- `invalid_call_count` 合并非法的小模型回复和实际工具返回错误的尝试。超时、服务异常、空结果与主动跳过各有自己的计数。`fallback_count` 及 `fallback_reason` 给出回退总量和原因分布。`routing` 按轮保留原工具、最终工具、参数是否变化和决策，不存原始参数。
- `main_model` 与 `small_model` 分别记录模型请求数、输入/输出 token、累计调用延迟和 API 费用估计。正式主模型费用按逐次 usage 和项目冻结费率结算。小模型缺少 usage 时，对应 token 总量记 `null` 并记录缺失次数；自托管的按 token API 费为 0。dry-run 的主模型输入用冻结 tokenizer，脚本输出与脚本小模型用可复现的字节估算，延迟仅反映本地 stub 执行。

[逐题评分 JSONL](dry-run/per-case.jsonl) · [封存预测 JSONL](dry-run/predictions.jsonl) · [预测摘要](dry-run/predictions.sha256) · [对照表](dry-run/comparison.md) · [运行配置](dry-run/run.json)
