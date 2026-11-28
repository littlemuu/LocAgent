# Dask 交互修复 v2 实录与核验

**实跑结果：** 第 5 轮发送前触及输入硬上限，会话以 `context_limit` 结束。共结算 4 笔、13,359 token、¥0.007687920。最终 patch 为空。[终端录制](interactive-real-demo-v2.cast)

本机为 macOS arm64。工作起点为 `feat/observability` 的 `a5271a0`，其父提交为 `6975a77`。两者之间只新增了 v1 的报告和录像。无 Docker 退回方案的文件及测试清单已补入 [v1 报告](interactive-real-demo.md)。

## 离线自检

| 项目 | 实测结果 |
|---|---|
| 隔离方式 | `tempdir`，独立 HOME，shell 禁止联网 |
| 解释器 | `/Users/xiaomu/Projects/LocAgent-OpenHands/locagent-harness/runs/dask-10796-env/bin/python` |
| 包版本 | CPython 3.11.8、pytest 7.4.4、NumPy 1.26.4、pandas 2.1.4 |
| 导入来源 | 在副本内断言 `Path(dask.__file__).resolve() == Path.cwd() / "dask/__init__.py"`，通过 |
| 指定 pytest | 收集 2,370 项，筛中并执行 94 项，**94 passed**，其余 2,276 项由 `-k` 排除；pytest 报告 1.85 秒，退出码 0 |
| 自检费用 | 0 次模型请求，¥0 |

根目录的 venv 缺少 pandas，端到端准备环境缺少 pytest，两者均缺少 partd。单独建立测试 venv 后，首次使用机器上的 CPython 3.11.18 时，这版 Dask 在导入 dataframe 时因 `inspect.signature` 处理 property 报错。改用 3.11.8，并补齐上游 pytest 标记和配置所需插件后完成自检。包版本见 [依赖清单](../dask-test-requirements.txt)。

公开任务缓存含 256 个 Python 文件，全部与基线提交 `3e9ae492934e133547e5eaec5020186fad39898a` 的同名文件 SHA-256 一致。测试副本从公开缓存复制它们，再按固定哈希从同一基线补入 `pyproject.toml`、`dask/dask.yaml` 和四个模板。预检及真实会话都逐文件验哈希，沿用上游断言与 pytest 配置。这道题从默认本地缓存交互启动时会自动选用已准备的测试源码和 venv；也可显式指定 `--test-venv`。普通 shell 与待审阅副本使用同一个只读 venv；字节码和 pytest 缓存关闭，避免出现在修复 diff 中。[自检实现](../dask_preflight.py) · [pytest 原始输出](../runs/dask-10796-preflight.log)

在仓库根目录可直接重跑自检：

```sh
e2e-preparation-v1/.venv/bin/python -B locagent-harness/dask_preflight.py
```

新机器需要先准备本地依赖和公开基线。以下为 macOS arm64 的首次准备命令，下载结束后，自检可全程断网执行：

```sh
runs=locagent-harness/runs
mkdir -p "$runs"
uv python install --no-bin --install-dir "$runs/dask-python" 3.11.8
uv venv --python "$runs/dask-python/cpython-3.11.8-macos-aarch64-none/bin/python3.11" "$runs/dask-10796-env"
uv pip install --python "$runs/dask-10796-env/bin/python" --only-binary :all: -r locagent-harness/dask-test-requirements.txt
curl -q -fsSL https://codeload.github.com/dask/dask/tar.gz/3e9ae492934e133547e5eaec5020186fad39898a -o "$runs/dask-base.tgz"
e2e-preparation-v1/.venv/bin/python -B locagent-harness/dask_preflight.py --prepare-from "$runs/dask-base.tgz"
```

副本内实际执行的命令如下：

```sh
python -m pytest dask/dataframe/tests/test_groupby.py -k "cumulative or cumsum or cumprod or cumcount" -q
```

94 项是原始源码、默认 dataframe 后端的基线。可选的 dask-expr 后端未安装；启用查询规划时的行为【待确认】。本机已核验 macOS 沙箱，Linux bubblewrap 路径【待确认】。

## Harness 回归

上一轮无 Docker 退回方案共 149 项通过。本轮新增 2 项，分别覆盖普通与待审阅副本中解释器一致且 venv 只读，以及 Dask 环境自动选择、会话配置保留和无效环境拒绝。完整 harness 回归 **151 passed**。另用脚本化模型从正式 `session.py start` 入口运行 4 轮，日志中的 `isolation.interpreter` 与沙箱中 Python 上报的路径一致，最终状态 `finish_tool`。[完整 pytest 输出](../runs/dask-10796-harness-pytest.log)

## 实跑预算与验收

v2 使用公开原题、`deepseek-flash`、`memory`、8,192 输入 token、最多 20 轮。以 v1 的 12 笔回执合计 ¥0.025148840 为参照，按相同每轮均价估计 12–20 次请求约 ¥0.025–0.042【待确认】。具体费用取决于模型完成轮次、输出及缓存命中，账本上限为 ¥0.50。

## 逐轮动作、人工决定与结算

会话 `interactive-real-20261128-180921-16066` 由 `scripts/demo_interactive_real.sh --v2 --limit-cny 0.5` 启动，使用原题。第 1 轮的两条命令由用户逐条批准。第 2 轮起用户委托 Codex 代审，后续六条均经批准。表中 token 与费用逐笔取自真实回执与账本。[会话日志](../runs/interactive-real-20261128-180921-16066.jsonl) · [会话账本](../runs/interactive-real-20261128-180921-16066.ledger.json)

| 轮 | 模型动作与人工决定 | 输入 token | 输出 token | 本轮结算（元） |
|---:|---|---:|---:|---:|
| 1 | 用户批准列目录并看 Git 历史。目录可读，tempdir 缺少 Git 元数据，整体退出码 128。用户随后批准搜索三个累计函数定义，搜索成功。 | 737 | 109 | 0.000671240 |
| 2 | Codex 批准读取 `groupby.py` 第 1700–1860 行，并搜索文件里的 `axis` 用法。两条均成功。 | 1,390 | 98 | 0.001029360 |
| 3 | Codex 批准读取同文件的另外两段实现，以及搜索 `test_groupby.py` 中的累计函数测试。两条均成功。 | 4,589 | 126 | 0.003713160 |
| 4 | Codex 批准读取测试断言，以及查找测试和实现中的 dask-expr 条件。两条均成功。 | 6,150 | 160 | 0.002274160 |
| 5 | 发送前的候选上下文压缩后仍超额，停止；本轮没有模型回执。 | — | — | 0 |
| **合计** | **4 笔真实结算** | **12,866** | **493** | **0.007687920** |

模型只调用了 shell，共 8 次。它用了文本搜索，没有调用 LocAgent 检索，因此没有前五候选或分数。所有审阅都针对读取命令；没有文件编辑提案、diff 退回或危险写入拦截。用户把确认委托给 Codex，这一操作决定没有作为追加指令写入模型上下文。插话、退回和拦截后的模型反应均无观察样本。全程没有 Ctrl-C 或 resume。

## 停机、复测与回执核验

只有第 5 轮触发压缩，共 3 个事件。先压缩两条旧工具结果，计数从 9,147 降至 9,140，再降至 9,054；随后把早期轮次替换成 working_memory，降至 8,739，仍比 8,192 上限多 547。会话配置保护最近三轮。预算快照记录了 1 次工作记忆写入，共 8 条（3 条 Git 诊断、5 个候选路径）。含 working_memory 的输入实际发送 0 次。终止发生在模型开始编辑或执行 pytest 之前。

最终 patch 为 **0 字节**。已核对会话基线 262 个文件的 SHA-256，在全新、相同基线的 tempdir 副本中独立重跑指定 pytest，**94 passed，2,276 deselected，1.90 秒**，退出码 0。模型自己执行目标测试 0 次，本次没有可验证的修复改动。dask-expr 模式和官方 SWE-bench 结果【待确认】。[结束后复测输出](../runs/interactive-real-20261128-180921-16066.postcheck.log)

四条发送记录的轮次、序号与四条供应商回执逐笔对应。回执 ID 全部唯一，分别与账本一致。4 笔 received、0 笔待核对、0 次回执重用，账本内重复计费 0 笔。asciinema v2 录像含 69 个终端输出事件，最后事件时间 **117.760042 秒**；v1 录制保留。可在仓库根目录用 `asciinema play locagent-harness/docs/interactive-real-demo-v2.cast` 回放。[v2 录像](interactive-real-demo-v2.cast) · [v1 录像](interactive-real-demo.cast)
