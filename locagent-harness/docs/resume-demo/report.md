# Loc-Bench 会话中断与恢复实录

2026-11-27 在 `feat/context-memory` 上新建了会话 `resume-memory-demo-20261127`。题目 `dask__dask-10796` 来自此前冻结的 Loc-Bench 20 题。第 7 轮请求已结算、工具尚未执行时，进程收到真正的 SIGINT，并以 130 退出。随后用 `session.py resume` 跑完同一会话，文件 Acc@5 命中。以下数字来自这一次只读文件定位实跑。[逐项核验结果与全部回执 ID](verification.json)

| 核验项 | 实测结果 |
| --- | --- |
| 策略与输入上限 | memory，8,192 token |
| 第 7 轮压缩 | 4 个事件，按本地预算计数从 10,935 降至 7,097 token |
| 已付费请求 | 中断前 7 笔，恢复后新发 5 笔；共 12 次发送、12 个唯一回执、12 笔结算 |
| 重复发送已结算请求 | 0 次。恢复后首次新发送为第 8 轮 |
| 工作记忆 | 第 7 轮恢复快照摘要一致，第 8 轮请求仍含快照中的全部 11 条 |
| 结算金额 | ¥0.048366120，启动与恢复共用 ¥0.50 上限 |
| 最终预测 | 第 1 名 `dask/dataframe/groupby.py`，第 2 名 `dask/dataframe/tests/test_groupby.py`；文件 Acc@5 为 1/1 |
| 回放 | `session.py replay` 输出 154 个事件，解析后逐条等于原会话日志 |

## 如何核对恢复

中断前保存了日志字节长度、SHA-256 和当时的账本条目。恢复后再次计算这段日志的摘要，并逐笔核对前 7 笔账本与发送记录。第 7 轮的恢复事件引用了原回执 `74ae79c6-a489-4572-9e70-0cb7d143c6a8`，随后执行回执指定的工具。第 8 至 12 轮分别取得新回执。发送事件、响应和账本按轮次、账本序号及回执 ID 对齐。

从已保存的第 7 轮请求重新计算工作记忆 SHA-256，得到 `af85e165a3e02c248168903fba5b5a21d7dc974f8b9956df57ec5f388648bfaa`，与中断及恢复事件记录的一致。再逐项比对第 8 轮的实际请求，11 条全部保留。预测写入文件并按 SHA-256 封存后，验证程序读取金标，调用原定位评分器计算 Acc@5。这次验证覆盖的是回执已经落盘的中断点。

## 查看这次会话

1. [中断点](interrupt.png)取自中断时保留的日志前缀。第 7 轮已压缩并有工作记忆，尚无恢复事件。
2. [恢复点](resume.png)取自完整日志。打开同一轮可核对恢复标记及复用回执。
3. [逐事件压缩原文](compression.png)展开了第 7 轮的一项压缩。页面中四项事件各自保留替换前后的消息，可分别展开核对。

本机可打开[中断时的页面](../../runs/resume-memory-demo-20261127/interrupted.html)和[最终查看器](../../runs/session-viewer/index.html)。最终页面搜索会话 ID，选第 7 轮。其他本地证据包括[原会话日志](../../runs/resume-memory-demo-20261127.jsonl)、[账本](../../runs/resume-memory-demo-20261127.ledger.json)、[中断边界](../../runs/resume-memory-demo-20261127/before.json)、[回放](../../runs/resume-memory-demo-20261127/replay.jsonl)和[封存预测](../../runs/resume-memory-demo-20261127/prediction.json)。

## 复现与测试

在仓库根目录运行 `scripts/demo_resume.sh` 可新开一次付费演示。它依次启动只读定位、发送信号、保存中断证据、恢复、回放、封存预测、评分并重新生成页面。若需要截图，可运行 `SCREENSHOTS_DIR=/tmp/locbench-resume-shots scripts/demo_resume.sh`。已有会话的离线查看命令见 [README](../../../README.md#loc-bench-中断恢复演示)。

本机 CPU 测试命令如下，本次结果为 **65 passed**。其中包含恢复后的工具读取游标、回执缺失或不一致时的处理，以及查看器对同一轮压缩事件的保留。

```sh
PYTHONPATH=e2e-preparation-v1/.venv/lib/python3.12/site-packages \
  .venv/bin/python -B -m pytest -q locagent-harness/test_*.py
```
