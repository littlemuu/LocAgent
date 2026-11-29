"""Human interaction for durable session journals. All displayed events are post-redaction."""
import json
import re
import select
import sys
import termios

from rich.console import Console
from rich.text import Text

from interactive_shell import staged_shell
from interactive_policy import CommandPolicy, edit_diff, read_source
from session_store import safe

UNKNOWN = "【待确认】"


def visible(value):
    # Render control bytes and directional controls literally; only Rich sets styles.
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))


def brief(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = visible(text)
    return text if len(text) <= 140 else text[:139] + "…"


def ranked_entities(result):
    """First returned entity per distinct path, in result order, on the frozen BM25 index."""
    entities = result.get("entities", [])
    if "text" in result:
        entities = re.findall(r"^#\d+ (.+?) \[[\w]+\]\npath=", result["text"], re.M)
    selected = {}
    for row in entities:
        entity = row["id"] if isinstance(row, dict) else row
        selected.setdefault(entity.partition(":")[0], entity)
        if len(selected) == 5:
            break
    return selected


def candidate_scores(engine, query, selected):
    import bm25s
    tokens = bm25s.tokenize(query, stemmer=engine.stemmer, return_ids=False, show_progress=False)[0]
    scores = engine.bm.get_scores_from_ids(engine.bm.get_tokens_ids(tokens))
    indices = {n: i for i, n in enumerate(engine.searchable) if n in selected.values()}
    return [dict(path=path, entity=n, bm25=float(scores[indices[n]]) if n in indices else None)
            for path, n in selected.items()]


class ReviewPrompt:
    def __init__(self, console=None, read=None):
        self.console = console or Console(highlight=False, markup=False)
        self.read = read or self.read_line

    def line(self, message, style=""):
        self.console.print(Text(visible(message), style=style), soft_wrap=True)

    def read_line(self, prompt):
        # A pasted secret must never be echoed by the terminal.
        if sys.stdin.isatty():
            fd = sys.stdin.fileno()
            previous = termios.tcgetattr(fd)
            hidden = previous.copy()
            hidden[3] &= ~termios.ECHO
            try:
                termios.tcsetattr(fd, termios.TCSANOW, hidden)
                self.line(prompt, "bold cyan")
                line = sys.stdin.readline()
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, previous)
        else:
            self.line(prompt, "bold cyan")
            line = sys.stdin.readline()
        if not line:
            raise KeyboardInterrupt
        return line.rstrip("\r\n")

    def choice(self, prompt, *, auto=False, on_instruction=None):
        while True:
            choice = "y" if auto else self.read(prompt).strip().lower()
            if choice == "i" and on_instruction:
                on_instruction()
            elif choice in ("y", "n", "e"):
                return choice


class Terminal(ReviewPrompt):
    def __init__(self, log, strategy, *, auto=False, policy=None, rows=(), console=None, read=None):
        self.log, self.strategy, self.auto = log, strategy, auto
        super().__init__(console, read)
        self.policy = policy or CommandPolicy.load()
        self.step = 0
        self.instructions = {}
        self.receipts = {}
        for row in rows:
            self.remember(row)
        log.interaction = self
        self.line("交互模式 · 确认处输入 i 插话，或运行中键入 i 并回车，在下一轮开始前输入指令。")

    def remember(self, row):
        if row["event"] == "user_instruction":
            self.instructions.setdefault(row["target_step"], []).append(row["content"])
        elif row["event"] == "response":
            self.receipts[row["step"]] = dict(usage=row.get("usage"), settled_nanocny=row.get("settled_nanocny"))

    def observe(self, row):
        self.remember(row)
        kind = row["event"]
        step = row.get("step")
        if isinstance(step, int):
            self.step = step
        if kind in ("repair_stall", "repair_countdown"):
            self.line(f"第 {row['target_step']} 轮提示 · {row['content']}", "yellow")
        elif kind == "isolation":
            interpreter = f" · Python {row['interpreter']}" if row.get("interpreter") else ""
            self.line(f"隔离方式 · {row['sandbox']}{interpreter}", "cyan")
        elif kind == "request":
            self.line(f"[{step}] 请求模型")
        elif kind == "compression":
            action = f" · {row['action']}" if row.get("action") else ""
            self.line(f"[{step}] 压缩 {self.strategy}{action}  {row['before_tokens']} → {row['after_tokens']} token", "yellow")
        elif kind in ("tool_admission", "budget_window", "budget_stop"):
            self.line(f"[{step}] {row['action']}  {row['before_tokens']} → {row['after_tokens']} token", "yellow")
        elif kind == "token_count":
            self.line(f"[{step}] 预算检查 {row['input_tokens']} / {row['budget']} token")
        elif kind == "response":
            usage = row.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            totals = [(r["usage"].get("total_tokens") if isinstance(r.get("usage"), dict) else None)
                      for r in self.receipts.values()]
            charges = [r.get("settled_nanocny") for r in self.receipts.values()]
            total = sum(totals) if None not in totals else UNKNOWN
            cost = f"¥{sum(charges)/1e9:.9f}" if None not in charges else UNKNOWN
            self.line(f"[{step}] 输入 {usage.get('prompt_tokens', UNKNOWN)} / 输出 {usage.get('completion_tokens', UNKNOWN)}"
                      f" · 累计 {total} token · 已结算 {cost}", "cyan")
        elif kind == "tool_start":
            self.line(f"[{step}] → {row['name']} {brief(row['arguments'])}", "bold")
        elif kind in ("tool", "tool_result"):
            result = row.get("result", row.get("message", {}).get("content", ""))
            if isinstance(result, dict) and "exit_code" in result:
                result = f"exit={result['exit_code']} " + str(result.get("stderr") or result.get("stdout", ""))
            self.line(f"[{step}] ← {row.get('name', '工具')} {brief(result)}")
        elif kind == "candidates":
            for rank, item in enumerate(row["files"], 1):
                score = item["bm25"]
                label = UNKNOWN if score is None else format(score, ".4f")
                self.line(f"  {rank}. {item['path']}  BM25={label}（{item['entity']}）")
        elif kind == "approval":
            self.line(f"[{step}] {row['name']} 待确认", "yellow")
            if "diff" in row:
                for line in row["diff"].split("\n"):
                    self.line(line, "green" if line.startswith("+") else "red" if line.startswith("-") else "")
            else:
                self.line(row["command"])
        elif kind == "decision":
            self.line(f"[{step}] {row['name']} · {row['decision']}")
        elif kind == "user_instruction":
            self.line(f"追加指令 → 第 {row['target_step']} 轮：{row['content']}")
        elif kind in ("interrupted", "resume", "provider_reuse", "result"):
            self.line(f"{kind} {row.get('status', '')}")

    def emit(self, kind, **fields):
        self.log.append(dict(event=kind, step=self.step, **fields))

    def add_instruction(self, target):
        text = self.read("追加指令（回车提交）").strip()
        if text:
            self.emit("user_instruction", target_step=target, content=text)

    def begin_round(self, history, step, *, replaying=False):
        # An already-paid reply must keep the input against which it was generated.
        self.step = step
        if sys.stdin.isatty() and select.select([sys.stdin], [], [], 0)[0]:
            if sys.stdin.readline().strip().lower() == "i":
                self.add_instruction(step + int(replaying))
        for text in self.instructions.get(step, []):
            history.append(dict(role="user", content=text))

    def confirm(self, name, **preview):
        self.emit("approval", name=name, **preview)
        choice = self.choice("y 执行 / n 拒绝 / e 修改意见 / i 插话", auto=self.auto,
                             on_instruction=lambda: self.add_instruction(self.step + 1))
        decision = {"y": "自动批准" if self.auto else "批准", "n": "用户拒绝", "e": "用户要求修改"}[choice]
        result = {"error": decision}
        if choice == "e":
            result["feedback"] = safe(self.read("给 Agent 的修改意见"), self.log.secrets)
        self.emit("decision", name=name, decision=decision, feedback=result.get("feedback"))
        return None if choice == "y" else result

    def guard_tools(self, tools, source=None, stage=staged_shell):
        source = source or (lambda path: read_source(tools.box, path))
        edit = tools.functions["edit"]
        bash = tools.functions["bash"]

        def reviewed_edit(path, old, new):
            before = source(path)
            patch = edit_diff(before, path, old, new)
            denied = self.confirm("edit", diff=patch)
            if denied:
                return denied
            if source(path) != before:
                return {"error": "文件已变化，请重新生成修改"}
            return edit(path=path, old=old, new=new)

        def reviewed_shell(command, **kwargs):
            if self.policy.needs_confirmation(command):
                denied = self.confirm("bash", command=command)
                if denied:
                    return denied
                with stage(tools.box, command, **kwargs) as (result, patch, adopt):
                    if patch:
                        denied = self.confirm("bash diff", diff=patch)
                        if denied:
                            return denied
                    adopt()
                    return result
            return bash(command=command, **kwargs)

        tools.functions.update(edit=reviewed_edit, bash=reviewed_shell)

    def candidates(self, engine, query, result):
        selected = ranked_entities(result)
        try:
            files = candidate_scores(engine, query, selected)
        except (IndexError, ValueError, KeyError, AttributeError):
            files = [dict(path=p, entity=n, bm25=None) for p, n in selected.items()]
        self.emit("candidates", files=files)
