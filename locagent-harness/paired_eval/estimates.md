# 正式配对跑的模型和预算

20 道 Loc-Bench 开发题 × 两臂。按历史轨迹外推，主模型共约 172.3 万输入、5.12 万输出 token，两臂共享 `--limit-cny 6`。若短租 24 GB 单卡，另预算 0.5–1.5 小时，参考租金 ¥0.94–2.82。主模型及租金合计参考 ¥2.68–6.68。本轮只检查本机文件，未启动推理服务，演练费用为 ¥0。

## 冻结的小模型

选用 `littlemuu/tool-use` 的 Phase 3G，`loss_type=grpo`、seed 20261116、200 步。选取依据是与指定训练配方一致，未用本题单挑 checkpoint。本机检出的训练仓库为 `/Users/xiaomu/Projects/tool-use`，代码版本 `1b004694498d29ade2e3d4b4c75e1f15fdc2d18b`。以下相对路径均相对于该仓库。

| 组件 | 位置和核验 |
|---|---|
| GRPO LoRA | `outputs/phase3g/grpo/checkpoint-200/`，rank 16，alpha 32。已读配置、确认 global_step 为 200，核对 `adapter_model.safetensors` 为 132,187,888 字节，SHA-256 为 `ecbd2c83f9e72fe5abb041bcf8c7750b78a65712e864c7ed2f1ee5eab930fd62`，匹配该训练仓本地的 `reports/phase3g/train_run.json`。推理只挂载该最终 adapter。 |
| 基座 | `data/models/Qwen3-4B-Instruct-2507/`。冻结 revision 为 `cdbee75f17c01a7cc42f958dc650907174af0554`。本机该目录只有第 3 片且散列正确，按 `configs/phase2_model.json` 还缺前两片，共 7,945,351,360 字节。 |
| AutoDL | 历史配置 `configs/phase3/execution.json` 的工作目录是 `/root/autodl-tmp/tool-use`。远端所需基座和 adapter 使用上面相同的相对路径。实例状态、文件是否仍在、可用显存均未联网确认。 |
| 推理协议 | `rewards/qwen_protocol.py`、`eval/bfcl_native.py`。Qwen chat template 带 OpenAI function schema，关闭 thinking，贪心解码，原生调用为 `<tool_call>{"name":"…","arguments":{…}}</tool_call>`。训练解析器接受普通文本表示不调用，Harness 提示约定明确的跳过标记，避免把破损输出当作跳过。 |

正式复用的参考环境是 Linux/CUDA、单张 24 GB 卡；仓库的 `configs/phase2/gpu_infer.lock.txt` 固定 vLLM 0.11.0、Transformers 4.57.6、PyTorch 2.8.0。基座权重约 8.05 GB，另需 LoRA、KV cache 和框架工作空间。本地 arm64 也可在基座补齐后用 Transformers + PEFT 常驻加载，复用 `eval/bfcl_native.py` 的适配器加载方式；CPU FP32 单权重约 16 GB，MPS 半精度模式与实际吞吐尚未验证。当前优先选择已有完整基座的单卡做正式推理。

在已备齐三片且均通过冻结 SHA-256 校验的机器上，服务可按如下方式暴露 adapter。命令是正式运行的配置示例，本轮没有执行。Harness 使用同一机器的回环端口或已建立的本地转发端口；请求的 `model` 应是 `qwen3-4b-grpo`。

```bash
cd /root/autodl-tmp/tool-use
.venv-infer/bin/vllm serve data/models/Qwen3-4B-Instruct-2507 \
  --host 127.0.0.1 --port 8000 --dtype bfloat16 --max-model-len 8192 \
  --enable-lora --max-lora-rank 16 \
  --lora-modules qwen3-4b-grpo=outputs/phase3g/grpo/checkpoint-200 \
  --enable-auto-tool-choice --tool-call-parser hermes
```

## 主模型的计量依据

历史批次与本实验共用同一份 20 道题、`run_case`、`memory` 策略、8,192 输入上限、最多 12 次请求、单次最多 2,048 输出及每题最多 64 次工具调用。历史 `memory` 臂的 161 次主模型回执来自原工作区 `locagent-harness/runs/locbench-memory60-20261127/ledger.json`，聚合条件是 `context.split(":")[1] == "memory"`；逐条加总 `usage`、`elapsed_seconds`、`settled_nanocny` 和 `all_miss_peak_nanocny`。即使本地账本未随 Git 分发，已跟踪的结果保留了同批次的题数、平均 token 和结算总额。[历史批次摘要](../docs/locbench-multistep20/summary.json)

| 口径 | 请求数 | 输入 token | 输出 token | 主服务响应时间累计 | 历史缓存、时段结算口径 | 同用量峰时全未命中 |
|---|---:|---:|---:|---:|---:|---:|
| 历史 20 题 memory 实测 | 161 | 861,464 | 25,590 | 208.1 秒 | ¥0.87069 | ¥1.92765 |
| 正式两臂等量外推 | 322 | 1,722,928 | 51,180 | 416.2 秒 | ¥1.74138 | ¥3.85530 |

两臂均使用 `deepseek-flash`、temperature 0、关闭 thinking。预算采用项目 2026-11-17 冻结的人民币/百万 token 费率，峰时缓存命中 ¥0.04、未中 ¥2、输出 ¥8，非峰时乘 0.5。按全未中计算为 `(1722928 × 2 + 51180 × 8) / 1e6`。历史 ¥0.87069 由回执及冻结价推算；真实时段、缓存、后续步数与供应商账单都会影响正式成本。如果仅干预臂比基准多 50% 用量，两臂峰时全未中约 ¥4.82。[冻结费率](../../dev24-c-v82-20261117/frozen/baseline/config/experiment.json)

建议两臂共用一个 `--limit-cny 6` 和同一请求前预留账本。它有约 56% 的峰时全未中用量余量，到限可以提前停止，未完成的配对要单列。若 40 场全部用足 12 轮且每轮恰好 8192 输入、2048 输出，冻结峰时价对应 ¥15.73。因此 ¥6 是止损预算，不能保证跑完整个理论最坏场景。两臂的步骤、工具数、模型和单轮限额应保持一致。

## 小模型耗时及独立租金

在历史同题 memory 轨迹中，102 个 `search_text` 和 4 个 `locagent_retrieve` 带合法的起始参数；另 2 个检索缺 `offset`。以与该轨迹相近的 **106 次** 合格路由估算。将这 106 次的公开题面和原提议喂给本次 `RetrieverRouter.choose` 的计数替身，再用本地冻结基座 tokenizer 按原生 chat template 离线计数，得到 **130,830 输入 token**，每次 535–1,949 个。整个计数过程没有加载权重。按每次输出 25–80 token 假设，小模型约用 2,650–8,480 输出 token；在 106 次、每次最多 128 输出的配置下，其输出上界为 13,568。实际请求次数会随主模型选工具、翻页和回退而变化。自托管回环服务的按 token API 费记 ¥0。

按单卡热态每次 1–4 秒假设，小模型约多用 1.8–7.1 分钟；历史主服务累计约 6.9 分钟。另计索引、序列化、服务初始化及人工准备，建议为已备好权重的正式实验预留 **30–90 分钟**。首次下载的时间未计入；CPU/MPS 的总墙钟需另外实测。原工作区 `docs/phase8-gpu-runbook.md` 记录 2026-11-24 的 4090 24 GB 参考价 ¥1.88/小时，本轮未查询当前租价。按该价 0.5–1.5 小时为 ¥0.94–2.82；若按两小时独立限时关机，GPU 预算为 ¥3.76。实际计费粒度和租价以开机时为准。

主模型共享上限 ¥6 加两小时租金预算，合计 **¥9.76**（按上述时价）。`--limit-cny` 只控制主模型请求，GPU 限时需在租赁侧独立执行。本地硬件场景无新增云租金，电费按实际使用另计。
