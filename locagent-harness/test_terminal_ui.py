import json
from io import StringIO

import pytest
from rich.console import Console

import session
from interactive_demo import FixtureBox, fixture_shell
from interactive_policy import CommandPolicy, edit_diff
from loop import Tools
from phase6_ledger import Phase6Ledger
from session_store import records, writer
from terminal_ui import Terminal, ranked_entities


@pytest.mark.parametrize(("command", "confirm"), [
    ("ls -la", False), ("cat src/main.py", False), ("rg -n 'old value' src", False),
    ("grep -r word src", False), ("find . -name '*.py'", False), ("git status -sb", False),
    ("git diff --cached -- src", False), ("pytest -q tests/test_cli.py", False),
    ("rm scratch", True), ("mv a b", True), ("git reset --hard", True),
    ("git checkout branch", True), ("git push", True), ("pip install thing", True),
    ("curl example.invalid", True), ("wget example.invalid", True), ("cat a > b", True),
    ("cat a >> b", True), ("ls; touch file", True), ("ls\nmv a b", True),
    ("find . -delete", True), ("rg --pre program needle", True),
    ("git diff --output=patch", True), ("pytest --junitxml=x", True), ("cat *", True),
    ("cat $(ls)", True), ("python -c pass", True), ("ls | cat", True),
])
def test_command_policy(command, confirm):
    assert CommandPolicy.load().needs_confirmation(command) is confirm


def test_custom_policy(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"confirm": ["ls"], "read_only": {"ls": [], "pwd": []}}))
    policy = CommandPolicy.load(path)
    assert policy.needs_confirmation("ls")
    assert not policy.needs_confirmation("pwd")


def terminal(log, answers, *, auto=False, rows=()):
    stream = StringIO()
    commands = iter(answers)
    return Terminal(log, "memory", auto=auto, rows=rows,
                    console=Console(file=stream, width=160),
                    read=lambda _: next(commands)), stream


@pytest.mark.parametrize(("choice", "modified"), [("y", True), ("n", False), ("e", False)])
def test_edit_decision(choice, modified, tmp_path):
    box = FixtureBox(tmp_path)
    box.path.write_text("line\nold")
    tools = Tools(box)
    with writer(tmp_path/"events", new=True) as log:
        ui, stream = terminal(log, [choice, "请只改文案"])
        ui.guard_tools(tools, box.source)
        result = tools.functions["edit"](path=box.path.name, old="old", new="new")
        assert box.path.read_text() == ("line\nnew" if modified else "line\nold")
        assert "-old" in stream.getvalue() and "+new" in stream.getvalue()
        assert "\\ No newline at end of file" in stream.getvalue()
        if choice == "n":
            assert result == {"error": "用户拒绝"}
        if choice == "e":
            assert result["feedback"] == "请只改文案"
    rows = list(records(tmp_path/"events"))
    assert [r["event"] for r in rows] == ["approval", "decision"]


def test_ambiguous_edit_never_presented(tmp_path):
    with pytest.raises(ValueError, match="exactly_once"):
        edit_diff("old old", "sample", "old", "new")


@pytest.mark.parametrize(("answers", "exists"), [(["n"], True), (["y","n"], True), (["y","y"], False)])
def test_shell_stage_is_adopted_only_after_diff(answers, exists, tmp_path):
    box = FixtureBox(tmp_path)
    box.path.write_text("original\n")
    tools = Tools(box)
    with writer(tmp_path/"events", new=True) as log:
        ui, stream = terminal(log, answers)
        ui.guard_tools(tools, box.source, fixture_shell)
        result = tools.functions["bash"](command="rm target.py")
        assert box.path.exists() is exists
        assert ("-original" in stream.getvalue()) == (answers[0] == "y")
        if exists:
            assert result["error"] == "用户拒绝"


def test_auto_skips_read_and_redacts_before_display(tmp_path):
    path = tmp_path/"events"
    with writer(path, new=True, secrets=("private-test-value",)) as log:
        ui, stream = terminal(log, [], auto=True)
        assert ui.confirm("bash", command="echo private-test-value") is None
        assert "private-test-value" not in stream.getvalue()
        assert "private-test-value" not in path.read_text()
        assert "自动批准" in stream.getvalue()


def test_receipt_totals_are_restored_and_reuse_is_counted_once(tmp_path):
    path = tmp_path/"events"
    receipt = dict(event="response", step=1, usage=dict(prompt_tokens=10, completion_tokens=2,
                   total_tokens=12), settled_nanocny=3)
    with writer(path, new=True) as log:
        log.append(receipt)
    with writer(path, new=False) as log:
        _, stream = terminal(log, [], rows=records(path))
        log.append(receipt)
        log.append(dict(receipt, step=2))
        log.append(dict(event="compression", step=2, before_tokens=200, after_tokens=160))
    assert "输入 10 / 输出 2 · 累计 24 token · 已结算 ¥0.000000006" in stream.getvalue()
    assert "压缩 memory  200 → 160" in stream.getvalue()


def test_distinct_candidates_preserve_return_order():
    entities = [f"{i}.py:symbol" for i in range(7)]
    ranks = ranked_entities(dict(entities=[entities[0], "0.py:other", *entities[1:]]))
    assert list(ranks.values()) == entities[:5]


def test_plain_demo_uses_original_functions_and_journal(tmp_path):
    path = tmp_path/"plain.jsonl"
    config = dict(session_id="plain", mode="interactive-demo", scripted=True, strategy="truncate")
    assert session.execute(path, config)["status"] == "finish_tool"
    rows = list(records(path))
    assert not any(r["event"] in {"tool_start","approval","decision","user_instruction"} for r in rows)
    assert [r["result"]["exit_code"] for r in rows if r["event"]=="tool" and r["name"]=="bash"] == [0]


def test_interrupt_resume_delivers_interjection_to_exact_next_round(tmp_path, monkeypatch):
    path = tmp_path/"resume.jsonl"
    config = dict(session_id="resume", mode="interactive-demo", scripted=True, strategy="truncate")
    answers = iter(["i", "保留文件", "interrupt"])
    def read(self, prompt):
        answer = next(answers)
        if answer == "interrupt":
            raise KeyboardInterrupt
        return answer
    monkeypatch.setattr(Terminal, "read_line", read)
    with pytest.raises(KeyboardInterrupt):
        session.execute(path, config, interactive=True)
    assert list(records(path))[-1]["event"] == "interrupted"
    answers = iter(["y", "n"])
    assert session.execute(path)["status"] == "finish_tool"
    rows = list(records(path))
    for row in (r for r in rows if r["event"] == "request"):
        count = sum(m.get("content")=="保留文件" for m in row["body"]["messages"])
        assert count == int(row["step"] >= 3)
    assert sum(r["event"] == "user_instruction" for r in rows) == 1
    assert any(r["event"]=="tool" and r["name"]=="bash" and r["result"].get("error")=="用户拒绝" for r in rows)


def test_paid_repair_reuses_confirmed_reply_without_post(tmp_path):
    ledger = Phase6Ledger(tmp_path/"ledger.json", 10)
    row = ledger.reserve(100, 32, "test:1")
    usage = dict(prompt_tokens=10, prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=10,
                 completion_tokens=1, total_tokens=11)
    raw = dict(id="fixture-id", model="fixture", usage=usage)
    ledger.settle(row["sequence"], raw, 1)
    def wire(pending):
        return session.Transport(log, dict(session_id="test", scripted=False), None, ledger, 0, pending)
    with writer(tmp_path/"events", new=True) as log:
        terminal(log, [])
        pending = dict(sequence=row["sequence"], elapsed=1, body=raw)
        assert wire(pending).exchange({}) == raw
        with pytest.raises(ValueError, match="ledger_reply_id_mismatch"):
            wire(dict(pending, body=dict(raw, id="different"))).exchange({})
        with pytest.raises(RuntimeError, match="Missing confirmed reply"):
            wire(None).exchange({})
    assert len(ledger.read()["calls"]) == 1
    assert [r["event"] for r in records(tmp_path/"events")] == ["provider_reuse"]


@pytest.mark.parametrize("approve", [False, True])
def test_shell_transaction_reviews_real_git_tree_in_disposable_copy(tmp_path, approve, monkeypatch):
    """Run Git and guided shell commands inside fixture dirs, with no Docker daemon."""
    import shutil
    import shlex
    import subprocess
    from bindings import DockerSandbox
    from guided_docker import GuidedDockerSandbox
    from interactive_shell import staged_shell

    class Box(GuidedDockerSandbox):
        def __init__(self):
            self.started, self.name = True, "original"

        def cli(self, args, **kwargs):
            if args[0] == "inspect":
                return subprocess.CompletedProcess(args, 0, b"[]")
            if args[0] == "run":
                shutil.copytree(tmp_path/"original", tmp_path/self.name)
            return subprocess.CompletedProcess(args, 0, b"")

        def exec_raw(self, args):
            root = tmp_path/self.name/"testbed"
            argv = [arg.replace("/tmp/locagent-review-", str(tmp_path/"git-"))
                       .replace("/testbed", str(root)) for arg in args]
            return subprocess.run(argv, cwd=root, capture_output=True, check=False)

        def close(self):
            shutil.rmtree(tmp_path/self.name)

    def local_execute(box, script, **kwargs):
        root = tmp_path/box.name
        script = script.replace("/testbed", shlex.quote(str(root/"testbed"))).replace(
            "/tmp/locagent-session-", shlex.quote(str(root/"temp")) + "/locagent-session-")
        result = subprocess.run(["/bin/bash", "-c", script], cwd=root/"testbed", capture_output=True, text=True)
        return dict(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)

    monkeypatch.setattr(DockerSandbox, "execute", local_execute)
    original = tmp_path/"original"/"testbed"
    original.mkdir(parents=True)
    (original.parent/"temp").mkdir()
    (original/"old.py").write_text("before\n")
    box = Box()
    assert box.execute('cd "$SCRATCH" && echo original > draft')["exit_code"] == 0
    with staged_shell(box, 'echo proposed > draft && cd "$WORKSPACE" && echo after > old.py') as (result, diff, adopt):
        assert result["exit_code"] == 0
        assert result["shell_cwd"] == "scratch/"
        assert "-before" in diff and "+after" in diff
        assert (original/"old.py").read_text() == "before\n"
        if approve:
            adopt()
    assert (tmp_path/box.name/"testbed"/"old.py").read_text() == ("after\n" if approve else "before\n")
    subsequent = box.execute('cat "$SCRATCH/draft"')
    assert subsequent["shell_cwd"] == ("workspace/" if approve else "scratch/")
    assert subsequent["stdout"] == ("proposed\n" if approve else "original\n")


def test_preview_includes_editor_newline_normalization():
    patch = edit_diff("first\r\nsecond\r\n", "file.py", "second", "new")
    assert "-first\r\n" in patch and "+first\n" in patch and "+new\n" in patch
