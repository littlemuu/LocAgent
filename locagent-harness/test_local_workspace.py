import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import local_workspace as local
import session
from session_store import records, SessionInterrupted
from terminal_ui import Terminal


@pytest.fixture
def source(tmp_path):
    root = tmp_path/"source"
    root.mkdir()
    (root/"main.py").write_text("def main():\n    return 1\n")
    return root


@pytest.mark.parametrize(("is_git", "mode"), [(True, "worktree"), (False, "tempdir")])
def test_auto_uses_task_root_not_enclosing_repository(tmp_path, source, monkeypatch, is_git, mode):
    local.git("init", "-q", str(tmp_path))
    if is_git:
        local.git("init", "-q", str(source))
    monkeypatch.setattr(local, "docker_available", lambda: False)
    assert local.isolation("auto", source) == mode
    with pytest.raises(ValueError, match="docker"):
        local.isolation("docker", source)
    monkeypatch.setattr(local, "docker_available", lambda: True)
    assert local.isolation("auto", source) == "docker"
    assert local.isolation(mode, source) == mode


@pytest.mark.parametrize("mode", ["worktree", "tempdir"])
@pytest.mark.parametrize("adopt", [True, False])
def test_reviewed_copy_adopt_or_discard(tmp_path, source, mode, adopt, monkeypatch):
    active = tmp_path/"active"
    local.make_capsule(source, active, mode)
    box = local.Workspace(tmp_path, active)
    (box.root/"earlier").write_text("untracked changes")
    def shell(capsule, command):
        tree = capsule/"tree"
        if mode == "worktree":
            assert (tree/".git").is_file()
            assert local.git("rev-parse", "--show-toplevel", cwd=tree).stdout.decode().strip() == str(tree)
        assert (tree/"earlier").read_text() == "untracked changes"
        (tree/"main.py").unlink()
        (tree/"new.txt").write_text("review me\n")
        return {"exit_code": 0}
    monkeypatch.setattr(local, "confined_shell", shell)
    with box.stage(box, "test") as (result, diff, accept):
        assert result["exit_code"] == 0
        assert "new.txt" in diff and "-def main():" in diff
        assert (box.root/"main.py").exists()
        if adopt:
            accept()
    assert (box.root/"main.py").exists() != adopt
    assert (box.root/"new.txt").exists() == adopt
    assert (source/"main.py").is_file() and not (source/"new.txt").exists()
    if mode == "worktree":
        assert local.git("rev-parse", "--is-inside-work-tree", cwd=box.root).stdout == b"true\n"


def test_source_manifest_and_environment_file(tmp_path, source):
    (source/"private.env").write_text("fixture")
    local.copy_source(source, tmp_path/"public")
    assert not (tmp_path/"public/private.env").exists()
    with pytest.raises(ValueError, match="hash"):
        local.copy_source(source, tmp_path/"bad", {"main.py": "wrong"})


def test_local_checkpoint_resume_does_not_require_docker(tmp_path, source, monkeypatch):
    def shell(capsule, command, **kwargs):
        if command != "true":
            (capsule/"tree/phase1_probe.txt").write_text("before\n")
        return dict(exit_code=0, stdout="", stderr="")
    monkeypatch.setattr(local, "confined_shell", shell)
    path = tmp_path/"demo.jsonl"
    config = dict(session_id="demo", mode="local-repair", sandbox="tempdir", source=str(source),
                  task=dict(instance_id="fixture", problem_statement="update fixture"),
                  scripted=True, strategy="memory", context_tokens=8192, keep_turns=3, steps=4)
    def prompt(self, msg):
        if self.step == 2:
            raise KeyboardInterrupt
        return "y"
    monkeypatch.setattr(Terminal, "read_line", prompt)
    with pytest.raises(SessionInterrupted):
        session.execute(path, config, interactive=True)
    result = session.execute(path, auto_approve=True)
    assert result["status"] == "finish_tool" and "+after" in result["patch"]
    events = list(records(path))
    assert sum(e["event"]=="resume" for e in events) == 1
    assert all(e["sandbox"]=="tempdir" for e in events if e["event"]=="isolation")
    assert not (source/"phase1_probe.txt").exists()


def test_cached_dask_configuration_preflight(monkeypatch):
    monkeypatch.setattr(local, "docker_available", lambda: False)
    args = SimpleNamespace(id="dask__dask-10796", source=None, sandbox="auto", strategy="memory",
                           steps=12, context_tokens=8192, keep_turns=3, session_id="preview",
                           scripted=False, limit_cny=.5, tokenizer=None, instruction=None)
    cfg = session.interactive_configuration(args)
    assert cfg["mode"] == "local-repair" and cfg["sandbox"] == "tempdir"
    assert cfg["source_hashes"] and cfg["task"]["instance_id"] == args.id


@pytest.mark.parametrize("mode,accept", [("worktree", True), ("worktree", False),
                                         ("tempdir", True), ("tempdir", False)])
def test_native_shell_boundary_and_review(tmp_path, source, mode, accept, monkeypatch):
    active = tmp_path/"active"
    local.make_capsule(source, active, mode)
    box = local.Workspace(tmp_path, active)
    sentinel = tmp_path/"outside"
    sentinel.write_text("fixture")
    monkeypatch.setenv("HARNESS_TEST_SENTINEL", "private-fixture")
    import shlex
    outside = shlex.quote(str(sentinel))
    command = (f'test -z "$HARNESS_TEST_SENTINEL" && ! cat {outside} >/dev/null 2>&1 && '
               f'! (printf changed > {outside}) 2>/dev/null && printf reviewed > new.txt')
    with box.stage(box, command) as (result, diff, adopt):
        assert result["exit_code"] == 0, result["stderr"]
        assert "+reviewed" in diff
        assert not (box.root/"new.txt").exists()
        if accept:
            adopt()
    assert (box.root/"new.txt").exists() == accept
    assert sentinel.read_text() == "fixture" and not (source/"new.txt").exists()


def test_readonly_venv_under_native_sandbox(tmp_path, source):
    import subprocess
    import sys

    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    (source / "main.py").chmod(0o400)
    capsule = tmp_path / "capsule"
    local.make_capsule(source, capsule, "tempdir")
    box = local.Workspace(tmp_path, capsule, venv=venv)
    command = """python -c 'import os, sys
from pathlib import Path
root = Path(os.environ["VIRTUAL_ENV"])
assert Path(sys.executable) == root / "bin/python"
product = Path("main.py")
product.write_bytes(product.read_bytes())
try:
    (root / "unexpected").touch()
except PermissionError:
    pass
else:
    sys.exit("venv unexpectedly writable")
print("venv ready")'"""
    direct = box.execute(command)
    assert direct["exit_code"] == 0 and direct["stdout"].strip() == "venv ready", direct
    with box.stage(box, command) as (staged, diff, _):
        assert staged == direct and not diff


def test_prepared_venv_configuration_persists_and_preserves_task(tmp_path, monkeypatch):
    import sys
    import dask_preflight as prepared
    monkeypatch.setattr(prepared, "SOURCE", tmp_path / "prepared")
    monkeypatch.setattr(prepared, "VENV", Path(sys.prefix))

    args = SimpleNamespace(id="dask__dask-10796", source=None, sandbox="tempdir", strategy="memory",
                           steps=20, context_tokens=8192, keep_turns=3, session_id="preview",
                           scripted=False, limit_cny=.5, tokenizer=None, instruction=None)
    original = session.interactive_configuration(args)
    assert "test_venv" not in original
    prepared.SOURCE.mkdir()
    config = session.interactive_configuration(args)
    assert config["test_venv"] == str(Path(sys.prefix).resolve())
    assert config["source_hashes"] == {**original["source_hashes"], **prepared.EXTRA}
    assert config["task"] == original["task"]
    args.test_venv = tmp_path
    with pytest.raises(ValueError, match="virtual environment"):
        session.interactive_configuration(args)


@pytest.mark.parametrize("mode", ["worktree", "tempdir"])
def test_private_source_writable_for_shell_and_reviewed_edit(tmp_path, source, mode):
    import stat
    from loop import Tools, run
    from run import ScriptedTransport
    from session_store import writer

    product = source / "main.py"
    test_file = source / "tests/test_main.py"
    test_file.parent.mkdir()
    test_file.write_text("expected = 1\n")
    product.chmod(0o500)
    test_file.chmod(0o400)
    outside = tmp_path / "sentinel"
    outside.touch(mode=0o400)
    (source / "sentinel-link").symlink_to(outside)
    capsule = tmp_path / "active"
    local.make_capsule(source, capsule, mode)
    box = local.Workspace(tmp_path, capsule)
    assert stat.S_IMODE((box.root / "main.py").stat().st_mode) == 0o700
    assert stat.S_IMODE((box.root / "tests/test_main.py").stat().st_mode) == 0o600
    assert stat.S_IMODE(outside.stat().st_mode) == 0o400
    with box.stage(box, "printf '# reviewed\\n' >> main.py && test -w tests/test_main.py") as (result, diff, adopt):
        assert result["exit_code"] == 0 and "+# reviewed" in diff
        adopt()
    with writer(tmp_path / "events.jsonl", new=True) as log:
        terminal = Terminal(log, "memory", read=lambda _: "y")
        tools = Tools(box)
        terminal.guard_tools(tools, source=box.source, stage=box.stage)
        actions = [("edit", dict(path="tests/test_main.py", old="expected = 1", new="expected = 2")),
                   ("finish", dict(message="done"))]
        replies = []
        for name, args in actions:
            call = dict(id=name, type="function", function=dict(name=name, arguments=json.dumps(args)))
            replies.append(dict(choices=[dict(finish_reason="tool_calls",
                                              message=dict(role="assistant", content=None, tool_calls=[call]))]))
        status = run(dict(instance_id="fixture", problem_statement="edit test"), ScriptedTransport(replies),
                     tools, 2, log)
        assert status == "finish_tool"
    edits = [r["result"] for r in records(tmp_path / "events.jsonl") if r["event"] == "tool" and r["name"] == "edit"]
    assert edits == [dict(exit_code=0, stdout="replaced")]
    assert (box.root / "tests/test_main.py").read_text() == "expected = 2\n"
    assert test_file.read_text() == "expected = 1\n" and stat.S_IMODE(test_file.stat().st_mode) == 0o400


def test_edit_write_failure_explains_permissions(tmp_path, source, monkeypatch):
    import errno
    capsule = tmp_path / "active"
    local.make_capsule(source, capsule, "tempdir")
    box = local.Workspace(tmp_path, capsule)
    file = box.root / "main.py"
    file.chmod(0o400)

    def denied(path, *args, **kwargs):
        assert path == file
        raise PermissionError(errno.EACCES, "Permission denied")
    monkeypatch.setattr(Path, "write_text", denied)
    result = box.file("replace", "main.py", "return 1", "return 2")
    assert (result["exit_code"], result["path"], result["mode"], result["errno"]) == (1, "main.py", "0400", errno.EACCES)
    assert result["error"] == "Permission denied" and "main.py (mode 0400)" in result["stderr"]
