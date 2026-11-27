# holdout50 修复轨迹的离线上下文回放

对象为 phase6 正式 R1 的全部 50 条轨迹，历史官方成绩为 25/50。共回放 1,247 个请求轮，含原实验已发送的 1,245 轮和被发送前预算检查拦下的 2 轮。本次模型 API 调用、Docker 启动和 API 花费均为零。

上一批 768 场定位评测的单次输入最高为 10,119 token，低于最低预算 16,384。**未触发压缩，组间差异属于模型波动**。原结果表保留在[定位评测报告](../context-memory.md)，不能作为压缩效果证据。

## 全体轮次

| 预算 | 策略 | 触发轨迹 / 50 | 触发轮 / 1,247 | 压缩前 token | 压缩后 token | 压缩率 | 处理后仍超预算轮 | 金标路径保留 | 报错行保留 | 补丁文件名保留 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4,096 | none | 0 | 0 | 16,358,797 | 16,358,797 | 0.00% | 1091 | 100.00% | 100.00% | 100.00% |
| 4,096 | truncate | 49 | 1029 | 16,358,797 | 3,994,938 | 75.58% | 215 | 86.09% | 33.28% | 87.02% |
| 4,096 | summarize | 49 | 1056 | 16,358,797 | 4,072,038 | 75.11% | 219 | 86.89% | 34.64% | 90.66% |
| 4,096 | diagnostic | 49 | 1029 | 16,358,797 | 3,993,726 | 75.59% | 215 | 86.09% | 34.91% | 87.14% |
| 8,192 | none | 0 | 0 | 16,358,797 | 16,358,797 | 0.00% | 832 | 100.00% | 100.00% | 100.00% |
| 8,192 | truncate | 37 | 828 | 16,358,797 | 5,953,842 | 63.60% | 11 | 89.60% | 46.63% | 92.16% |
| 8,192 | summarize | 37 | 831 | 16,358,797 | 6,366,128 | 61.08% | 11 | 90.60% | 51.08% | 94.98% |
| 8,192 | diagnostic | 37 | 828 | 16,358,797 | 5,944,011 | 63.66% | 11 | 89.60% | 49.88% | 91.98% |
| 16,384 | none | 0 | 0 | 16,358,797 | 16,358,797 | 0.00% | 384 | 100.00% | 100.00% | 100.00% |
| 16,384 | truncate | 22 | 384 | 16,358,797 | 12,704,409 | 22.34% | 0 | 98.61% | 85.53% | 99.13% |
| 16,384 | summarize | 22 | 384 | 16,358,797 | 12,986,879 | 20.61% | 0 | 98.81% | 89.33% | 99.94% |
| 16,384 | diagnostic | 22 | 384 | 16,358,797 | 12,662,329 | 22.60% | 0 | 98.61% | 86.71% | 99.02% |

处理后仍超预算的轮次只代表离线候选。全体轮次的保留率也包含无需缩短的输入；下表单独列出实际触发轮次。

## 仅看发生实际压缩的轮次

每格为保留率（保留项数 / 压缩前可见项数）。不同策略的触发轮集合可以不同。none 无触发轮，三项均不适用。

| 预算 | 策略 | 触发轮数 | 处理后仍超预算轮 | 金标路径 | 报错 / Traceback 行 | 最终补丁文件名 |
|---:|---|---:|---:|---:|---:|---:|
| 4,096 | none | 0 | 0 | 不适用 | 不适用 | 不适用 |
| 4,096 | truncate | 1029 | 153 | 83.70%（1,078/1,288） | 33.12%（1,715/5,178） | 84.69%（1,245/1,470） |
| 4,096 | summarize | 1056 | 184 | 84.98%（1,120/1,318） | 34.53%（1,789/5,181） | 89.29%（1,350/1,512） |
| 4,096 | diagnostic | 1029 | 153 | 83.70%（1,078/1,288） | 34.76%（1,800/5,178） | 84.83%（1,247/1,470） |
| 8,192 | none | 0 | 0 | 不适用 | 不适用 | 不适用 |
| 8,192 | truncate | 828 | 7 | 85.42%（920/1,077） | 41.92%（1,999/4,769） | 88.97%（1,097/1,233） |
| 8,192 | summarize | 831 | 10 | 86.86%（939/1,081） | 46.76%（2,230/4,769） | 93.01%（1,157/1,244） |
| 8,192 | diagnostic | 828 | 7 | 85.42%（920/1,077） | 45.46%（2,168/4,769） | 88.73%（1,094/1,233） |
| 16,384 | none | 0 | 0 | 不适用 | 不适用 | 不适用 |
| 16,384 | truncate | 384 | 0 | 95.99%（503/524） | 73.53%（2,086/2,837） | 97.82%（673/688） |
| 16,384 | summarize | 384 | 0 | 96.56%（506/524） | 80.47%（2,283/2,837） | 99.85%（687/688） |
| 16,384 | diagnostic | 384 | 0 | 95.99%（503/524） | 75.68%（2,147/2,837） | 97.53%（671/688） |

## diagnostic 相对 truncate 的变化

以下为全体轮次的百分点差（diagnostic 减 truncate）。正数表示该指标较高。

| 预算 | 压缩率 | 金标路径保留 | 报错行保留 | 补丁文件名保留 |
|---:|---:|---:|---:|---:|
| 4,096 | +0.01 | +0.00 | +1.64 | +0.12 |
| 8,192 | +0.06 | +0.00 | +3.26 | -0.17 |
| 16,384 | +0.26 | +0.00 | +1.18 | -0.12 |

**保护与评分共用同一条 DIAGNOSTIC 规则。** 报错行保留率衡量规则所识别文本的逐行保真度，其改善具有指标与策略同源的优势；泛化能力与真实定位收益【待确认】。每条旧工具结果默认最多选取 32 行，超限时最后一个 Traceback 的完整栈和所有识别出的异常头优先保留，必要时可突破 32 行；剩余名额给较新的诊断行。其他内容沿用 truncate 的首尾与关键行摘取。若输入仍过长，早期轮沿用 truncate 的历史摘要，已经保护的行也可能在这一步丢失。

## 回放与评分口径

- 从仓库根目录可用 `e2e-preparation-v1/.venv/bin/python -B locagent-harness/replay_context_memory.py --output locagent-harness/docs/offline-replay-r1` 复现。需要原始本地轨迹、评分表与已缓存的 tokenizer。
- 每一轮独立取历史 session.jsonl 中原始 request.body。固定历史模型回复和后续工具结果，继续回放后面的所有轮次。这测量输入大小和文本保留，无法据此推算重新运行时的修复率、下一步行动或实际账单。
- 共用 harness 的 Budget 和 STRATEGIES；保留系统提示、任务和最近 3 个完整工具轮。每次实际缩短计入压缩事件，同一轮有多次缩短仍只计一个触发轮。none 原样计数。处理后仍超过预算的候选也纳入离线统计，在同一硬预算实跑时这些轮会被拦截。
- token 含消息及工具 schema，使用日志标注的 tiktoken cl100k_base 近似计数。同一历史消息出现在多个请求中时按各轮分别计数。压缩率为 1 − 全部压缩后 token 之和 / 全部压缩前 token 之和。
- 在所有候选上下文固定后，评分阶段才打开 phase7 文件覆盖表中的 R1 金标和各轨迹的最终 prediction 补丁。文件级金标覆盖 50 题，包括历史上函数标签提取不完整的 3 题。补丁文件取 diff 的旧、新文件名去重；空补丁没有目标名。
- 金标按区分大小写的仓库相对路径完整匹配，兼容 /testbed/、./、a/、b/ 前缀。补丁文件名只匹配 basename，所以其他目录的同名文件也会命中。报错锚点来自原始工具输出的异常头、Traceback 头和栈帧、pytest 失败行及常见命令错误；规则见 DIAGNOSTIC。逐行去除首尾空白，保留必须能在处理后的任一消息中匹配完整诊断行。该规则衡量字面可见性，无法判断摘要是否传达了等价语义。
- 每轮、每类锚点先去重，以压缩前实际可见的锚点为分母。跨轮和轨迹累加分子、分母后再相除；同一锚点在不同轮次可重复计入。未出现的目标不进分母，分母为零在 JSON 记 null。

## 第二步实跑方案（待确认总上限）

1. 在 Loc-Bench 独立 78 题中，按 SHA-256(UTF-8 编码的 context-replay-v1/ 加 instance_id) 的字节序排序，固定前 20 题。不参考题目成绩或金标。按此顺序、每个 ID 后一个换行，名单 SHA-256 为 ee86d3b3c66bc03ed0439dfdc035cf01c6fb11738c5a3010c0b5183619eddaa8。
2. 每题以自写 harness 的多步只读定位模式配对运行 none、truncate、summarize、diagnostic，合计 80 场。沿用相同模型、题面、快照和 BM25 工具；8,192 输入 token 硬上限，保留最近 3 轮。计划每场最多 12 个模型请求（包含 finish），单次输出最多 2,048 token，单页工具证据最多 4 KiB、每场累计最多 96 KiB。需要在多步入口实现这组参数，替换旧定位器的 4 请求和 14 KiB 限制。允许自然提前提交，不填充无关文本。超预算且无法压缩的请求在发送前停止。每题轮换四种策略的先后顺序。
3. 预测封存后解封金标，按组报告文件 Acc@5、平均步数、平均 token、结算金额、压缩触发轨迹和轮数、超预算停机数。同时给出同题配对命中变化及触发范围。若某档没有触发，单列这一事实。
4. 这 20 题在上一批六组共 120 场、471 个已结算请求，实测缓存命中 1,245,308 / 1,950,215 个输入 token，输出 113,251 token。按每场平均 8 请求、每请求平均输入 6,000 token、沿用历史缓存命中率和输出长度作规划，冻结峰价按百万 token 计为缓存命中 ¥0.04、未命中 ¥2、输出 ¥8，非高峰乘以 0.5。80 场预计 ¥2.05（非高峰）至 ¥4.11（高峰）【待确认】。若每场均用满 12 次、输入均为 8,192 token，保持相同缓存命中率和输出长度，按峰价约 ¥7.73【待确认】。这些金额随长度、缓存和时段变化。沿用全矩阵共享账本，发送前需要预留空间。尚未启动这 80 场，等待单独确认 --limit-cny。

[汇总 JSON](summary.json) · [逐轨迹 JSON](per-case.json)

## 附录 · 20 个实际触发轮

在 diagnostic 实际触发的轮次中，按预算分层，以固定哈希排序抽取 7 / 7 / 6 轮，每条轨迹最多入选一次。轮内选一个发生变化的旧工具结果，优先展示带诊断行的结果。每侧最多摘三行，优先选同一诊断锚点；长行与敏感片段经过省略。若工具消息已并入早期对话摘要，压缩后栏展示实际摘要中的可见内容。token 数为整轮输入。

### 1. pytest-dev__pytest-7236 · 第 26 轮 · 预算 4,096

整轮 16,299 → 2,477 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    ad9a2ef Isolated base source
    """ discovery and running of std-library "unittest" style tests. """
    import sys

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["src/_pytest/unittest.py\

### 2. pydata__xarray-6938 · 第 6 轮 · 预算 4,096

整轮 6,259 → 4,024 token。整轮可见的 3 条不同诊断行中，truncate 留下 3 条，diagnostic 留下 3 条。

压缩前摘行

    3d389a8 Isolated base source
    3688:    def swap_dims(
    3689-        self: T_Dataset, dims_dict: Mapping[Any, Hashable] = None, **dims_kwargs

压缩后摘行（工具结果）

    {"exit_code": 0
    3d389a8 Isolated base source
    3688:    def swap_dims(

### 3. pytest-dev__pytest-5787 · 第 38 轮 · 预算 4,096

整轮 34,553 → 3,948 token。整轮可见的 27 条不同诊断行中，truncate 留下 8 条，diagnostic 留下 8 条。

压缩前摘行

    E           ValueError: 23

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["src/_pytest/reports.py\

### 4. pylint-dev__pylint-4970 · 第 13 轮 · 预算 4,096

整轮 9,758 → 1,721 token。整轮可见的 13 条不同诊断行中，truncate 留下 8 条，diagnostic 留下 9 条。

压缩前摘行

    Traceback (most recent call last):
      File "/tmp/t.py", line 8, in <module>
    TypeError: 'NoneType' object is not iterable

压缩后摘行（早期对话摘要）

    TypeError: 'NoneType' object is not iterable

### 5. sphinx-doc__sphinx-8035 · 第 19 轮 · 预算 4,096

整轮 16,227 → 2,048 token。整轮可见的 6 条不同诊断行中，truncate 留下 0 条，diagnostic 留下 0 条。

压缩前摘行

    FAILED tests/test_ext_autodoc.py::test_autodoc_special_members - AssertionErr...
    FAILED tests/test_ext_autodoc.py::test_autodoc_member_order - TypeError: argu...
    FAILED tests/test_ext_autodoc.py::test_autodoc - AssertionError: assert '\x1b...

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["sphinx/ext/autodoc/__init__.py\

### 6. mwaskom__seaborn-3069 · 第 27 轮 · 预算 4,096

整轮 21,753 → 2,184 token。整轮可见的 4 条不同诊断行中，truncate 留下 0 条，diagnostic 留下 0 条。

压缩前摘行

    Traceback (most recent call last):
      File "<string>", line 4, in <module>
    AttributeError: module 'matplotlib' has no attribute 'axis'

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["seaborn/_core/scales.py\

### 7. django__django-15629 · 第 34 轮 · 预算 4,096

整轮 23,685 → 2,289 token。整轮可见的 14 条不同诊断行中，truncate 留下 7 条，diagnostic 留下 7 条。

压缩前摘行

    Traceback (most recent call last):
      File "/testbed/django/test/utils.py", line 460, in inner
      File "/testbed/django/test/testcases.py", line 1571, in skip_wrapper

压缩后摘行（早期对话摘要）

    AssertionError: None != 'nocase'
    FAILED (failures=1)

### 8. pylint-dev__pylint-6903 · 第 17 轮 · 预算 8,192

整轮 9,847 → 8,165 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    # Licensed under the GPL: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
    from __future__ import annotations
    import os

压缩后摘行（工具结果）

    {"exit_code": 0
    # Licensed under the GPL: https://www.gnu.org/licenses/old-licenses/gpl-2.0.html
    fr

### 9. psf__requests-5414 · 第 35 轮 · 预算 8,192

整轮 10,808 → 1,671 token。整轮可见的 10 条不同诊断行中，truncate 留下 0 条，diagnostic 留下 0 条。

压缩前摘行

    idna.core.IDNAError: Empty Label

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["requests/models.py\

### 10. psf__requests-2931 · 第 14 轮 · 预算 8,192

整轮 9,009 → 7,474 token。整轮可见的 34 条不同诊断行中，truncate 留下 34 条，diagnostic 留下 34 条。

压缩前摘行

    447eb21 Isolated base source
    requests/utils.py:686:def to_native_string(string, encoding='ascii'):
    requests/models.py:30:    iter_slices, guess_json_utf, super_len, to_native_string)

压缩后摘行（工具结果）

    {"exit_code": 0
    447eb21 Isolated base source
    requests/utils.py:686:def to_native_string(string, encoding='ascii'):

### 11. sympy__sympy-13757 · 第 36 轮 · 预算 8,192

整轮 27,121 → 2,203 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    e07ac57 Isolated base source
    4041:    def __mul__(f, g):
    4051:    def __rmul__(f, g):

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["sympy/polys/polytools.py\

### 12. pytest-dev__pytest-10081 · 第 21 轮 · 预算 8,192

整轮 16,103 → 2,753 token。整轮可见的 6 条不同诊断行中，truncate 留下 0 条，diagnostic 留下 0 条。

压缩前摘行

    E       AssertionError: assert ['tearDown:te...tCase.test_1'] == []
    E         Left contains one more item: 'tearDown:test_pdb_teardown_skipped_class.MyTestCase.test_1'
    E         Use -v to get more diff

压缩后摘行（早期对话摘要）

    [Earlier turns truncated]
    [{"role":"user"
    Base revision locations: {"files": ["src/_pytest/unittest.py\

### 13. sphinx-doc__sphinx-8551 · 第 14 轮 · 预算 8,192

整轮 10,881 → 7,454 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    """
        sphinx.domains.python
        ~~~~~~~~~~~~~~~~~~~~~

压缩后摘行（工具结果）

    {"exit_code": 0
    """
        sphinx.domains.python

### 14. django__django-13821 · 第 18 轮 · 预算 8,192

整轮 22,524 → 1,709 token。整轮可见的 21 条不同诊断行中，truncate 留下 13 条，diagnostic 留下 10 条。

压缩前摘行

    ERROR: backends.sqlite.test_operations (unittest.loader._FailedTest)
    ERROR: backends.sqlite.tests (unittest.loader._FailedTest)
    FAILED (errors=3, skipped=24)

压缩后摘行（早期对话摘要）

    AttributeError: supports_json_field
    FAILED (errors=3)

### 15. pytest-dev__pytest-5631 · 第 40 轮 · 预算 16,384

整轮 16,438 → 15,733 token。整轮可见的 10 条不同诊断行中，truncate 留下 10 条，diagnostic 留下 10 条。

压缩前摘行

    def num_mock_patch_args(function):
        """ return number of arguments used up by mock arguments (if any) """
        patchings = getattr(function, "patchings", None)

压缩后摘行（工具结果）

    {"exit_code": 0
    def num_mock_patch_args(function):
        """ return number of arguments used up by mock arguments (if any) """

### 16. matplotlib__matplotlib-24177 · 第 30 轮 · 预算 16,384

整轮 19,428 → 16,374 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    764:            self._request_autoscale_view("y")
    832:            self._request_autoscale_view("x")
    914:        self._request_autoscale_view()

压缩后摘行（工具结果）

    {"exit_code": 0
    764:            self._request_autoscale_view("y")
    832:            self._request_autoscale_view("x")

### 17. sympy__sympy-13091 · 第 12 轮 · 预算 16,384

整轮 19,927 → 15,316 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    a1972d6 Isolated base source
            return self.class_key(), args, S.One.sort_key(), S.One
        def __eq__(self, other):

压缩后摘行（工具结果）

    {"exit_code": 0
    a1972d6 Isolated base source
            return self.class_key(), args, S.One.sort_key(), S.One

### 18. matplotlib__matplotlib-26208 · 第 30 轮 · 预算 16,384

整轮 19,216 → 16,152 token。整轮原始工具输出无规则命中的诊断行。

压缩前摘行

    """
    Stacked area plot for 1D arrays inspired by Douglas Y'barbo's stackoverflow
    answer:

压缩后摘行（工具结果）

    {"exit_code": 0
    """
    Stacked area plot for 1D arrays inspired by Douglas Y'barbo's stackoverflow

### 19. sympy__sympy-13877 · 第 31 轮 · 预算 16,384

整轮 39,075 → 4,408 token。整轮可见的 9 条不同诊断行中，truncate 留下 5 条，diagnostic 留下 5 条。

压缩前摘行

    Traceback (most recent call last):
      File "<string>", line 27, in <module>
    IndexError: tuple index out of range

压缩后摘行（早期对话摘要）

    IndexError: tuple index out of range

### 20. mwaskom__seaborn-3187 · 第 23 轮 · 预算 16,384

整轮 20,260 → 16,011 token。整轮可见的 27 条不同诊断行中，truncate 留下 27 条，diagnostic 留下 27 条。

压缩前摘行

    dfad1e3 Isolated base source
                new = new.label()
            forward, inverse = new._get_transform()

压缩后摘行（工具结果）

    {"exit_code": 0
    dfad1e3 Isolated base source
                new = new.label()
