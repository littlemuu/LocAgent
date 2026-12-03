# 三分钟离线演示

在统一分支的仓库根目录打开终端。提前用本地 Markdown 预览打开[会话查看器报告](session-viewer/report.md)和[中断恢复报告](resume-demo/report.md)，两份报告各含三张截图。录像与图片都随分支提供。

先在同一终端选好播放器，并为本次演示建立临时配置目录。本机的 asciinema 2.4.0 装在主工作树内的工具环境中。

```sh
player=$(command -v asciinema) || player="$(git worktree list --porcelain | sed -n '1s/^worktree //p')/locagent-harness/runs/observability-tools/bin/asciinema"
export ASCIINEMA_CONFIG_HOME="$(mktemp -d)"
"$player" --version
```

| 时间 | 操作 | 讲解要点 |
|---|---|---|
| 0:00–1:30 | 执行下方命令，以两倍速完整播放 180 秒的 Dask 精华录像。 | 第 14–16 轮可看到操作者退回写入、插话并拒绝。最后落盘的两处修改都在测试文件里。目标测试在修改前后均为 94 passed，会话在第 25 轮达到上限。[录像对应的实验报告](interactive-real-demo-v3.md) |
| 1:30–2:15 | 切到查看器报告，依次展示[列表](session-viewer/list.png)、[单会话](session-viewer/session.png)和[策略对比](session-viewer/compare.png)。 | 从列表找到 Dask。第 9 轮输入由 12,630 压到 5,821 token，低于 8,192 的预算。再看 Sphinx 第 28 轮，同一输入中的两个金标文件路径，truncate 保留了一个，memory 保留了两个。 |
| 2:15–3:00 | 切到恢复报告，依次展示[中断](resume-demo/interrupt.png)、[恢复](resume-demo/resume.png)和[压缩详情](resume-demo/compression.png)。 | 第 7 轮收到模型回执后中断，恢复时复用这笔回执，重复发出的请求为 0。第 8 轮继承了 11 条工作记忆。[回执与记忆核对记录](resume-demo/verification.json) |

```sh
"$player" play -s 2 locagent-harness/docs/interactive-real-demo-v3-highlight.cast
```

单独演示终端交互时，去掉 `-s 2` 即可按原速播放三分钟。回放读取既有终端输出，屏幕里的审批、测试和费用均来自历史会话。
