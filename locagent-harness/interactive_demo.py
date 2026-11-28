"""Offline terminal demo. Only the named fixture file in a temporary copy can be edited."""
import json
from contextlib import contextmanager
from difflib import unified_diff
from pathlib import Path
from tempfile import TemporaryDirectory

from bindings import HOME
from context import estimate
from context_budget import Budget
from locagent_e2e.baseline import CurrentRetriever
from loop import run, Tools
from readonly_agent.core import Snapshot
from retrieval import Locator
from session_store import SessionInterrupted

FIXTURE = HOME.parent / "workspace/engine_adaptation/v4/fixture"
TARGET = "target.py"
ACTIONS = [
    ("localize", {"issue": "called target"}),
    ("edit", {"path": TARGET, "old": "return 1", "new": "return 2"}),
    ("bash", {"command": "rm target.py"}),
    ("finish", {"message": "本地交互样例完成"}),
]


class FixtureBox:
    def __init__(self, root):
        self.path = root / TARGET

    def source(self, path):
        if path != TARGET:
            raise ValueError("fixture_path_mismatch")
        return self.path.read_text()

    def file(self, operation, path, old, new):
        text = self.source(path)
        if operation != "replace" or not old or text.count(old) != 1:
            raise ValueError("invalid_fixture_edit")
        self.path.write_text(text.replace(old, new, 1))
        return dict(exit_code=0, stdout="replaced")

    def execute(self, command):
        # No shell interpreter or network access. Even an approved deletion is
        # confined to our disposable copy.
        if command != "rm target.py":
            raise ValueError("unknown_fixture_command")
        self.path.unlink()
        return dict(exit_code=0, stdout="removed fixture copy")


@contextmanager
def fixture_shell(box, command):
    if command != "rm target.py":
        raise ValueError("unknown_fixture_command")
    patch = "".join(unified_diff(box.source(TARGET).splitlines(True), [],
                                 fromfile="a/" + TARGET, tofile="/dev/null"))
    yield dict(exit_code=0, stdout="removed fixture copy"), patch, lambda: box.execute(command)


class FixtureWire:
    def __init__(self, step):
        self.step, self.records = step, []

    def exchange(self, body):
        name, args = ACTIONS[self.step]
        self.step += 1
        self.records.append(dict(settled_nanocny=0))
        call = dict(id=f"fixture-{self.step}", type="function",
                    function=dict(name=name, arguments=json.dumps(args)))
        return dict(model="offline-fixture", choices=[dict(finish_reason="tool_calls",
                    message=dict(role="assistant", content=None, tool_calls=[call]))])


class FixtureCheckpoint:
    def __init__(self, log, state, box):
        self.log, self.state, self.box = log, state, box

    def save(self, step, messages):
        self.state = dict(event="checkpoint", step=step, messages=messages,
                          fixture_source=self.box.path.read_text() if self.box.path.exists() else None)
        self.log.append(self.state)


def execute_demo(config, log, state, interaction):
    print("本地 fixture · 模型回复为脚本；无供应商 token 回执，费用为零。", flush=True)
    with TemporaryDirectory() as tmp:
        box = FixtureBox(Path(tmp))
        source = state["fixture_source"] if state else (FIXTURE / TARGET).read_text()
        if source is not None:
            box.path.write_text(source)
        checkpoint = FixtureCheckpoint(log, state, box)
        task = dict(instance_id="interactive-fixture", problem_statement="检查 called，修改 target.py 的返回值。")
        locator = Locator(task, box, Path(tmp))
        snapshot = Snapshot(FIXTURE, sorted(p.name for p in FIXTURE.glob("*.py")))
        snapshot.e2e_source_root = FIXTURE
        locator.engine = CurrentRetriever(snapshot)
        tools = Tools(box, locator)
        if interaction:
            interaction.guard_tools(tools, source=box.source, stage=fixture_shell)
        start = state["step"] if state else 0
        if state:
            log.append(dict(event="resume", checkpoint_step=start))
        def count(body):
            return estimate(body)
        count.source = "fixture:estimate:utf8_bytes/3"
        try:
            status = run(task, FixtureWire(start), tools, len(ACTIONS), log,
                         context_budget=Budget(count, config["strategy"], 8192), continuation=checkpoint)
        except KeyboardInterrupt:
            log.append(dict(event="interrupted", step=interaction.step if interaction else start, signal="SIGINT"))
            raise SessionInterrupted from None
        result = dict(event="result", status=status)
        log.append(result)
        return result
