from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

import local_workspace
from bindings import DockerSandbox
from guided_docker import GuidedDockerSandbox
from loop import run, Tools
from repair_guidance import configured_guidance, countdown, probe_key, RepairGuidance, SCRATCH_NOTE, LEGACY_SCRATCH_NOTE, STALL
from run import ScriptedTransport
import session
from session_store import records, writer
from terminal_ui import Terminal


def test_probe_normalization():
    original = """python -c 'x = build()
print(x.chunks)
print(len(x.layers))
print(x.dtype)'"""
    assert probe_key(original) == probe_key('cd $(pwd); ' + original[:-1] + "\nprint(x.chunks)'")
    heredoc = "python3 - <<'END'\nprint(x)\nEND"
    assert probe_key(heredoc) and probe_key(heredoc) == probe_key(heredoc.replace("print(x)", "print(x)\nprint(x)"))
    assert probe_key(original) != probe_key(original.replace("x.dtype", "x.shape"))
    assert probe_key(original) != probe_key(original[:-1] + "\nx = next_item()\nprint(x.chunks)'")
    assert probe_key("python -c 'print(f())'") != probe_key("python -c 'print(f()); print(f())'")
    assert probe_key("pytest  -q  test_a.py") == probe_key("pytest -q 'test_a.py'")
    assert probe_key("pytest", "workspace/") == probe_key("pytest")
    assert probe_key("pytest", "scratch/tests") != probe_key("pytest", "workspace/tests")
    assert probe_key("python -m unittest") and probe_key('python "$SCRATCH/probe.py"')
    for command in ("ls", "sed -n 1,10p src.py", "python -c 'print(open(f).read())'", "python -c '"):
        assert probe_key(command) is None


def test_window_counts_distinct_rounds_and_rearms():
    guard = RepairGuidance(window=5, threshold=3)
    guard.digest = "base"
    alerts = [guard.observe(keys, "base") for keys in (["A"]*3, "B", "A", "B", "A", "B", "A")]
    assert alerts == [False, False, False, False, True, False, False]
    restored = configured_guidance({"repair_guidance": True, "probe_window": 5, "probe_threshold": 3},
                                  {"guidance_state": guard.snapshot()})
    assert not restored.observe(["B"], "base")
    assert not any(restored.observe([], "base") for _ in range(5))
    assert [restored.observe(["B"], "base") for _ in range(3)] == [False, False, True]
    assert not restored.observe(["B"], "edited")
    assert [restored.observe(["B"], "edited") for _ in range(3)] == [False, False, True]


def test_missing_fingerprint_cannot_confirm_stall():
    guard = RepairGuidance()
    guard.digest = "base"
    assert not any(guard.observe(["a"], state) for state in ("base", "base", None, None, None, "base", "base"))
    assert configured_guidance({}, {}) is None
    with pytest.raises(ValueError):
        RepairGuidance(window=2, threshold=3)


@pytest.mark.parametrize(("batches", "pattern", "offsets"), [
    (["A", "A", "A"], "repeated_probe", [-2, -1, 0]),
    (["A", "B", "A", "B", "A"], "alternating", [-4, -2, 0]),
    (["A", "B", "A", "C", "A"], "repeated_probe", [-4, -2, 0]),
    (["A", ["B", "C"], "A", "B", "A"], "repeated_probe", [-4, -2, 0]),
    ([["A", "B"], ["A", "B"], [], [], [], ["B", "A"]], "repeated_probe", [-5, -4, 0]),
])
def test_trigger_witness(batches, pattern, offsets):
    guard = RepairGuidance()
    guard.digest = "base"
    alerts = [guard.observe_match(batch, "base") for batch in batches]
    assert alerts == [None] * (len(batches) - 1) + [dict(key="A", pattern=pattern, offsets=offsets)]
    assert guard.observe_match(["A"], "base") is None


@pytest.mark.parametrize(("interactive", "flags", "enabled"), [
    (True, [], True), (True, ["--no-repair-guidance"], False),
    (False, [], False), (False, ["--repair-guidance"], True),
])
def test_cli_defaults(monkeypatch, tmp_path, interactive, flags, enabled):
    def capture(path, config, **kwargs):
        assert config["repair_guidance"] is enabled
        assert (config["probe_window"], config["probe_threshold"]) == (6, 3)
        return {"status": "scripted"}
    monkeypatch.setattr(session, "execute", capture)
    monkeypatch.setattr(session, "interactive_configuration", lambda args: {})
    monkeypatch.setattr(session, "development", lambda: {session.PRIMARY: {}})
    monkeypatch.setattr(session, "inspect_image", lambda *args: {"id": "fixture"})
    monkeypatch.setattr(sys, "argv", ["session.py", "--runs-dir", str(tmp_path), "start", "--id",
                        session.PRIMARY, "--scripted", *(["--interactive"] if interactive else []), *flags])
    session.main()


@pytest.mark.parametrize(("budget", "edited", "target"), [(5, False, 1), (9, True, 5), (4, False, None)])
def test_feedback_on_wire_and_terminal(tmp_path, monkeypatch, budget, edited, target):
    replies = []
    for step in range(1, budget+1):
        name = "finish" if step == budget else "bash"
        args = {"message": "done"} if name == "finish" else {"command": "python -c 'print(x)'"}
        call = dict(id=str(step), type="function", function=dict(name=name, arguments=json.dumps(args)))
        replies.append(dict(choices=[dict(finish_reason="tool_calls",
                                          message=dict(role="assistant", content=None, tool_calls=[call]))]))
    # Simulate an actual workspace change on the fourth call in the nonempty case.
    executed = []
    def bash(command):
        executed.append(command)
        return dict(exit_code=1, stdout="", stderr="fixture")
    def digest():
        return sha256(b"diff" if edited and len(executed) >= 4 else b"").hexdigest()
    path = tmp_path/"session.jsonl"
    lines = []
    monkeypatch.setattr(Terminal, "line", lambda self, message, style="": lines.append(message))
    with writer(path, new=True) as log:
        Terminal(log, "memory", auto=True)
        tools = Tools(SimpleNamespace(execute=bash))
        status = run(dict(instance_id="fixture", problem_statement="repair"), ScriptedTransport(replies),
                     tools, budget, log, guidance=RepairGuidance(), workspace_digest=digest)
    assert status == "finish_tool"
    rows = list(records(path))
    requests = {e["step"]: e["body"]["messages"] for e in rows if e["event"] == "request"}
    assert SCRATCH_NOTE in requests[1][0]["content"]
    events = [e for e in rows if e["event"] == "repair_stall"]
    assert [e["target_step"] for e in events] == ([4, 8] if edited else [4])
    for e in events:
        assert dict(role="user", content=STALL) in requests[e["target_step"]]
        assert sum(f"第 {e['target_step']} 轮提示 · {STALL}" == line for line in lines) == 1
    countdowns = [e for e in rows if e["event"] == "repair_countdown"]
    assert [e["target_step"] for e in countdowns] == ([target] if target else [])
    if target:
        assert countdowns[0]["diff_empty"] == (not edited)
        assert requests[target][-1] == dict(role="user", content=countdown(not edited))
        assert sum(countdown(not edited) in line for line in lines) == 1


@pytest.mark.parametrize("pending", [False, True])
def test_legacy_checkpoint_shell_instruction(tmp_path, pending):
    old_prompt = LEGACY_SCRATCH_NOTE + "\nRepair the issue."
    state = dict(step=1, messages=[dict(role="system", content=old_prompt), dict(role="user", content="repair")])
    call = dict(id="finish", type="function", function=dict(name="finish", arguments='{"message":"done"}'))
    wire = ScriptedTransport([dict(choices=[dict(finish_reason="tool_calls",
                        message=dict(role="assistant", content=None, tool_calls=[call]))])])
    wire.pending = pending
    path = tmp_path/"session.jsonl"
    with writer(path, new=True) as log:
        status = run(dict(instance_id="fixture", problem_statement="repair"), wire, Tools(SimpleNamespace(execute=None)),
                     2, log, guidance=RepairGuidance(), continuation=SimpleNamespace(state=state))
    assert status == "finish_tool"
    request = next(row for row in records(path) if row["event"] == "request")
    expected = old_prompt if pending else SCRATCH_NOTE + "\nRepair the issue."
    assert request["body"]["messages"][0]["content"] == expected


@pytest.mark.parametrize("mode", ["tempdir", "worktree"])
def test_session_drafts_across_review_resume_and_stale_cd(tmp_path, mode):
    from local_repair import LocalCheckpoint, checkpoint_path
    source = tmp_path/"source"
    source.mkdir()
    (source/"main.py").write_text("baseline\n")
    subdir = "source subdir\nwith ' quote"
    (source/subdir).mkdir()
    capsule = tmp_path/"active"
    local_workspace.make_capsule(source, capsule, mode)
    box = local_workspace.Workspace(tmp_path, capsule, session_drafts=True)
    journal = tmp_path/"review.jsonl"
    with writer(journal, new=True) as log:
        choices = iter(["y", "y", "n", "n"])
        ui = Terminal(log, "memory", read=lambda _: next(choices))
        tools = Tools(box)
        ui.guard_tools(tools, source=box.source, stage=box.stage)
        bash = tools.functions["bash"]
        result = bash('mkdir "$SCRATCH/nested dir" && cd "$SCRATCH/nested dir" && printf draft > repro')
        assert result["exit_code"] == 0
        assert result["shell_cwd"] == "workspace/" and result["stderr"] == ""
        assert bash("cat repro")["stdout"] == "draft"
        assert tools.read("main.py")["exit_code"] == 0
        assert bash('printf changed > repro && cd "$WORKSPACE" && echo edit >> main.py') == {"error": "用户拒绝"}
        assert bash('cd "$WORKSPACE"') == {"error": "用户拒绝"}
    reviews = [r for r in records(journal) if r["event"] == "approval"]
    assert [r["name"] for r in reviews] == ["bash", "bash", "bash diff", "bash"]
    assert "+edit" in reviews[2]["diff"]
    checkpoint = LocalCheckpoint([], tmp_path, box, None)
    checkpoint.save(1, [], guidance_state=RepairGuidance().snapshot())
    new_box = local_workspace.Workspace(tmp_path, checkpoint_path(tmp_path, checkpoint.state), session_drafts=True)
    restored = new_box.execute("cat repro")
    assert restored["shell_cwd"] == "scratch/nested dir" and restored["stdout"] == "draft"
    assert new_box.execute(f'cd "$WORKSPACE/{subdir}" && exit 7')["exit_code"] == 7
    observed = new_box.execute("cat ../main.py")
    assert observed["stdout"] == "baseline\n" and observed["stderr"] == ""
    assert json.loads(json.dumps(observed))["shell_cwd"] == "workspace/" + subdir
    assert local_workspace.compare(source, new_box.root) == ""
    (new_box.root/subdir).rmdir()
    fallback = new_box.execute("cat main.py")
    assert fallback["shell_cwd"] == "workspace/" and "Saved shell directory" in fallback["stderr"]
    bad = new_box.execute("cd /nonexistent-session-cwd")
    assert bad["exit_code"] != 0 and "workspace root" in bad["stderr"] and "$SCRATCH" in bad["stderr"]


def test_docker_command_uses_session_scratch(monkeypatch):
    seen = []
    def execute(self, command, **kwargs):
        seen.append(command)
        return dict(exit_code=1, stdout="", stderr="bash: cd: /gone: No such file or directory")
    monkeypatch.setattr(DockerSandbox, "execute", execute)
    result = GuidedDockerSandbox("fixture", "base").execute('cd /gone')
    assert result["exit_code"] == 1 and "workspace root" in result["stderr"]
    assert len(seen) == 1 and 'mkdir -p "$SCRATCH"' in seen[0] and seen[0].endswith('cd /gone\n)')


def test_scripted_local_session_resume_delivers_pending_reminders(tmp_path, monkeypatch):
    from session_store import SessionInterrupted
    source = tmp_path/"source"
    source.mkdir()
    (source/"main.py").write_text("baseline = 1\n")
    path = tmp_path/"resume.jsonl"
    config = dict(mode="local-repair", sandbox="tempdir", session_id="resume", source=str(source),
                  task=dict(instance_id="fixture", problem_statement="repair"), steps=9,
                  scripted=True, context_tokens=8192, keep_turns=3, strategy="memory",
                  tool_result_tokens=2048, repair_guidance=True)
    replies = []
    for index in range(9):
        if index == 0:
            name, args = "bash", dict(command='echo "echo reproduced" > "$SCRATCH/repro.sh"')
        elif index < 4:
            name, args = "bash", dict(command='bash "$SCRATCH/repro.sh"')
        elif index == 4:
            name, args = "bash", dict(command='cat "$SCRATCH/repro.sh"')
        else:
            name, args = "finish", dict(message="complete")
        call = dict(id=str(index), type="function", function=dict(name=name, arguments=json.dumps(args)))
        replies.append(dict(choices=[dict(finish_reason="tool_calls",
                                          message=dict(role="assistant", content=None, tool_calls=[call]))]))
    monkeypatch.setattr(session, "scripted", lambda: ScriptedTransport(replies))
    def interrupt(self, messages, step, **kwargs):
        if step == 5:
            raise KeyboardInterrupt
    with monkeypatch.context() as initial:
        initial.setattr(Terminal, "begin_round", interrupt)
        with pytest.raises(SessionInterrupted):
            session.execute(path, config, interactive=True, auto_approve=True)
    result = session.execute(path, auto_approve=True)
    assert result["patch"] == "" and result["status"] == "finish_tool"
    rows = list(records(path))
    assert [(r["event"], r["target_step"]) for r in rows if r["event"].startswith("repair_")] == [
        ("repair_stall", 5), ("repair_countdown", 5)]
    request = next(r for r in rows if r["event"] == "request" and r["step"] == 5)
    assert request["body"]["messages"][-2:] == [dict(role="user", content=t) for t in (STALL, countdown(True))]
    assert next(r["result"]["stdout"] for r in rows if r["event"] == "tool" and r["step"] == 5) == "echo reproduced\n"


@pytest.mark.parametrize("enabled", [False, True])
def test_phase6_r1_requires_explicit_opt_in(tmp_path, monkeypatch, enabled):
    import phase6_repair as phase6
    calls = []
    def episode(task, arm, opening, image, out, credentials, ledger, **kwargs):
        calls.append((arm, kwargs))
        return "finish_tool"
    monkeypatch.setattr(phase6, "run_episode", episode)
    kwargs = {"repair_guidance": True} if enabled else {}
    out = tmp_path/"batch"
    phase6.run_batch([dict(instance_id="fixture")], {"fixture": []}, {"fixture": {}},
                     out, None, 40, **kwargs)
    assert calls == [("R0", kwargs), ("R1", kwargs)]
    assert json.loads((out/"plan.json").read_text()).get("repair_guidance", False) is enabled


@pytest.mark.parametrize("command", ["python -c 'print(1)'", "pytest -q tests/test_a.py",
                                     "python - <<'PYTHON'\nprint(1)\nPYTHON"])
def test_probe_after_noop_cd(command):
    root = probe_key(command, "workspace/")
    assert root
    for prefix in ('cd "$WORKSPACE" && ', 'cd . && ', 'cd . && cd "$WORKSPACE" && '):
        assert probe_key(prefix + command, "workspace/") == root
    for cwd in ("workspace/sub", "scratch/"):
        assert probe_key('cd "$WORKSPACE" && ' + command, cwd) is None
        assert probe_key("cd . && " + command, cwd) == probe_key(command, cwd) != root
    assert probe_key('cd "$WORKSPACE" && ' + command, None) is None
    for prefix in ('cd sub && ', 'cd "$WORKSPACE/sub" && ', "cd '$WORKSPACE' && ",
                   'cd "$WORKSPACE" || ', 'cd "$WORKSPACE"; '):
        assert probe_key(prefix + command, "workspace/") is None
