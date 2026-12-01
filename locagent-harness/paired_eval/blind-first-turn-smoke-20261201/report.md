# Qwen3-4B GRPO 独立首轮检索：三题真实权重配对报告

2026 年 12 月 1 日，现有 5090 服务，Phase 3G `checkpoint-200`。主模型为 `deepseek-flash`，温度 0、关闭 thinking。两组在本批次重新运行，按题交替先后，共用 ¥1 上限。

**独立首轮检索直接命中 0/3，两组最终 Acc@5 均为 3/3。** 小模型只收到公开题面前 4,096 个字符和两个检索工具定义。每题在主模型第 1 轮前独立生成一次决策，后续轮次全部交给主模型。Docling 与 Dask 上均主动跳过。Ultralytics 上选择字面搜索，查询为 `augment.py line1500`，返回页没有可见文件路径。三题的首个金标证据均来自主模型自己的调查。两次 `NO_CALL` 与一次合法检索均通过格式校验。

本次六场均完成提交，首次命中轮次与首次读取金标轮次逐题相同。盲检索组主模型共多用 3 轮，实际只读工具调用共多 8 次；其重复调用率从 8.3% 降至 2.3%。这三题没有显示出独立首轮证据带来的准确率或轮次收益。两组主模型是各自独立的真实运行，即使盲检索主动跳过，同题后续轨迹也可能不同。

51 次主模型请求均已收到回执，账本按冻结费率结算 **¥0.13329948**。Qwen 共请求 3 次，累计延迟 **2.01 秒**，自托管 API 费为 ¥0。六场墙钟用时 **90.35 秒**。按 ¥3/小时估算，这段运行窗口的 GPU 租金约 **¥0.0753**，与主模型合计约 **¥0.2086**。窗口前后的持续开机租金另计。仅运行本次三题配对，服务保持运行。

[逐题 JSONL](per-case.jsonl) · [封存预测](predictions.jsonl) · [封存摘要](predictions.sha256) · [运行配置](run.json)

## 两组计量

| 组别 | 题数 | Acc@5 命中/可评分 | 首次命中平均轮次（命中题数） | 工具调用 | 重复率 | 非法 | 回退 |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 3 | 3/3 | 1.33（3） | 36 | 8.3% | 1 | 0 |
| blind_first_turn | 3 | 3/3 | 1.33（3） | 44 | 2.3% | 0 | 0 |

| 组别 | 模型 | 请求 | 输入 token | 输出 token | 累计延迟 ms | API 费用估计（元） |
|---|---|---:|---:|---:|---:|---:|
| baseline | main_model | 24 | 128616 | 3905 | 37075.8 | 0.058688 |
| baseline | small_model | 0 | 0 | 0 | 0.0 | 0.000000 |
| blind_first_turn | main_model | 27 | 152718 | 4307 | 38459.9 | 0.074612 |
| blind_first_turn | small_model | 3 | 4486 | 39 | 2010.8 | 0.000000 |

- baseline 回退分布 无
- blind_first_turn 回退分布 无
- 小模型组共有 3 次路由机会，采用 1 次检索，主动跳过 2 次，回退 0 次。

两组均可评分的同题共 3 对。加入小模型后，0 题从未命中变为命中，0 题从命中变为未命中，3 题持平。

## 独立首轮检索

小模型返回的首轮证据直接命中金标 0/3 题。第 0 轮为首轮注入，第 1 轮起为主模型请求。— 表示无数据或未命中。

| 题号 | Baseline 第 1 轮检索提案（按顺序） | 小模型独立工具与 query | 决策 / 原因 | 首轮命中 |
|---|---|---|---|---:|
| DS4SD__docling-472 | locagent_retrieve <code>"tesseract_ocr_cli_model _run_tesseract"</code><br>search_text <code>"read_csv"</code> | — | no_call | 0 |
| dask__dask-11609 | search_text <code>"to_dask_dataframe"</code><br>locagent_retrieve <code>"to_dask_dataframe"</code> | — | no_call | 0 |
| ultralytics__ultralytics-17728 | search_text <code>"center=True"</code><br>search_text <code>"def letterbox"</code> | search_text <code>"augment.py line1500"</code> | call | 0 |

| 题号 | 组别 | Acc@5 | 首次命中轮 | 首读金标轮 | 主模型轮数 | 非法 | 回退 | API 费（元） |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| DS4SD__docling-472 | baseline | 1 | 1 | 2 | 5 | 1 | 0 | 0.008050 |
| DS4SD__docling-472 | blind_first_turn | 1 | 1 | 2 | 4 | 0 | 0 | 0.004224 |
| dask__dask-11609 | baseline | 1 | 2 | 3 | 12 | 0 | 0 | 0.039351 |
| dask__dask-11609 | blind_first_turn | 1 | 2 | 3 | 12 | 0 | 0 | 0.036450 |
| ultralytics__ultralytics-17728 | baseline | 1 | 1 | 2 | 7 | 0 | 0 | 0.011287 |
| ultralytics__ultralytics-17728 | blind_first_turn | 1 | 1 | 2 | 11 | 0 | 0 | 0.033938 |
