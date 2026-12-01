# Phase 3G checkpoint-200 阶段 1 门控报告

2026-12-01 · RTX 5090 32 GB · 三题真实权重配对 · 主模型共享上限 ¥1

**门控结论：暂停进入阶段 2。** 16 次路由有 16 次保留了完整提案，覆盖 15 次源码搜索和 1 次 BM25。没有观察到改写、主动跳过、格式错误或回退。真实权重的协议兼容性通过，三题中的决策全部照抄。这个样本无法说明模型对其他题目的决策分布，也无法区分原提案本身合理与模型受提案提示影响的程度。

两组 Acc@5 为 2/3 与 3/3。唯一的净增命中来自 Dask。基线第 3 轮已命中、第 4 轮已读到金标，但触及上下文上限，最终排名为空；干预组第 2 轮命中、第 3 轮读取，第 12 轮完成提交。Qwen 在这题的 9 次路由全部保留提案，观测到的组间差异无法归因为小模型改进了检索策略。Ultralytics 两组都命中，主模型从 5 轮增至 11 轮。

服务在同一加载进程内逐一验证三个基座分片、LoRA 权重与主动启用的 adapter，以 Transformers + PEFT BF16 响应本机转发的 chat completions 请求。权重 SHA-256 为 `ecbd2c83f9e72fe5abb041bcf8c7750b78a65712e864c7ed2f1ee5eab930fd62`。一次独立探活返回 `qwen3-4b-grpo` 和合法的 `search_text(query="parse_config", offset=0)`，耗时 1.50 秒。下表排除该探活。[探活记录](probe.json) · [配置](run.json) · [逐题数据](per-case.jsonl) · [封存预测](predictions.jsonl) · [摘要](predictions.sha256)

45 次主模型请求已全部收到回执，按共享账本冻结费率结算 **¥0.115123**。自托管 Qwen 的按 token API 费用为 ¥0。配对批次墙钟用时 104.4 秒，对应 GPU 租金约 ¥0.087；从远端实验目录创建到评分完成约 14.0 分钟，按用户提供的 ¥3/小时计，含准备和运行的租金约 ¥0.70，共约 ¥0.815。租金按占用时长估算，实例开机至创建实验目录之前、评分后继续开机的费用另计。实例继续运行，20 题正式批次等待用户确认。

正式运行使用冻结的逐请求费率估算主模型费用。自托管 GPU 租金另计。

| 组别 | 题数 | Acc@5 命中/可评分 | 首次命中平均轮次（命中题数） | 工具调用 | 重复率 | 非法 | 回退 |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 3 | 2/3 | 1.67（3） | 29 | 3.4% | 0 | 0 |
| small_model | 3 | 3/3 | 1.33（3） | 41 | 4.9% | 0 | 0 |

| 组别 | 模型 | 请求 | 输入 token | 输出 token | 累计延迟 ms | API 费用估计（元） |
|---|---|---:|---:|---:|---:|---:|
| baseline | main_model | 18 | 89046 | 2832 | 32187.8 | 0.043802 |
| baseline | small_model | 0 | 0 | 0 | 0.0 | 0.000000 |
| small_model | main_model | 27 | 146484 | 4196 | 39940.3 | 0.071321 |
| small_model | small_model | 16 | 25747 | 459 | 19697.8 | 0.000000 |

- baseline 回退分布 无
- small_model 回退分布 无
- 小模型组共有 16 次路由机会，采用 16 次检索，主动跳过 0 次，回退 0 次。

两组均可评分的同题共 3 对。加入小模型后，1 题从未命中变为命中，0 题从命中变为未命中，2 题持平。

## 三题真实权重 smoke

| 题号 | 组别 | Acc@5 | 首次命中轮 | 首读金标轮 | 主模型轮数 |
|---|---|---:|---:|---:|---:|
| DS4SD__docling-472 | baseline | 1 | 1 | 2 | 4 |
| DS4SD__docling-472 | small_model | 1 | 1 | 2 | 4 |
| dask__dask-11609 | baseline | 0 | 3 | 4 | 9 |
| dask__dask-11609 | small_model | 1 | 2 | 3 | 12 |
| ultralytics__ultralytics-17728 | baseline | 1 | 1 | 2 | 5 |
| ultralytics__ultralytics-17728 | small_model | 1 | 1 | 2 | 11 |

路由分布 keep 16，rewrite 0，no_call 0，fallback 0

回退原因 无

真实输出抽样（每题收集最初三次返回，优先展示不同决策）

DS4SD__docling-472 第 1 轮，解析决策为 `keep`。

```json
{"proposed": {"name": "search_text", "arguments": {"query": "_run_tesseract", "offset": 0}}, "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "<tool_call>\n{\"name\": \"search_text\", \"arguments\": {\"query\": \"_run_tesseract\", \"offset\": 0}}\n</tool_call>"}}]}
```

dask__dask-11609 第 1 轮，解析决策为 `keep`。

```json
{"proposed": {"name": "search_text", "arguments": {"query": "to_dask_dataframe", "offset": 0}}, "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "<tool_call>\n{\"name\": \"search_text\", \"arguments\": {\"query\": \"to_dask_dataframe\", \"offset\": 0}}\n</tool_call>"}}]}
```

ultralytics__ultralytics-17728 第 1 轮，解析决策为 `keep`。

```json
{"proposed": {"name": "search_text", "arguments": {"query": "center=True", "offset": 0}}, "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "<tool_call>\n{\"name\": \"search_text\", \"arguments\": {\"query\": \"center=True\", \"offset\": 0}}\n</tool_call>"}}]}
```
