"""Offline journal, prompt and operator workflow tests using public task identities."""
from io import StringIO
import json
from pathlib import Path
import sys

import pytest
from rich.console import Console

import local_workspace
import session
from project_memory import Store
from project_memory_extract import NO_GIT, RELATIVE, extract_candidates
from project_memory_session import finish_review, load_at_start, review_candidates
from session_store import records, SessionInterrupted, writer
from terminal_ui import ReviewPrompt

CASES = json.loads(Path(__file__).with_name("locbench-memory-metadata.json").read_bytes())
SOURCE, TARGET = (next(row for row in CASES if row["instance_id"] == f"dask__dask-{n}")
                  for n in (10796, 10963))


def record_session(path, task=SOURCE):
    cfg = dict(session_id=path.stem, task=task, project_memory="auto", project_memory_tokens=1024)
    with writer(path, new=True) as log:
        for row in (dict(event="session", **cfg), dict(event="isolation", sandbox="tempdir"),
                    dict(event="tool", step=1, name="bash", arguments={"command": "git status"},
                         result={"exit_code": 128, "stderr": "fatal: not a git repository"}),
                    dict(event="tool", step=2, name="read", arguments={"path": "/testbed/fixture"},
                         result={"error": "ValueError: Path outside task tree"}),
                    dict(event="result", status="finish_tool")):
            log.append(row)
    return cfg


def reviewer(answers):
    stream = StringIO()
    return ReviewPrompt(Console(file=stream), read=lambda _: next(answers)), stream


@pytest.mark.parametrize(("auto_write", "expected"), [(False, []), (True, [NO_GIT, RELATIVE])])
def test_bulk_approval_requires_explicit_write(tmp_path, auto_write, expected):
    path = tmp_path / "old.jsonl"
    cfg = record_session(path)
    store = Store(tmp_path, SOURCE["repo"])
    with writer(path, new=False) as log:
        finish_review(path, cfg, store, log, None, auto_approve=True, auto_write=auto_write)
    assert [e.text for e in store.entries()] == expected
    assert len([r for r in records(path) if r["event"] == "project_memory_write"]) == len(expected)
    assert store.path.exists() == auto_write


def test_confirmation_edits_validated_and_confirmed_separately(tmp_path):
    path = tmp_path / "old.jsonl"
    cfg = record_session(path)
    store = Store(tmp_path, SOURCE["repo"])
    interpreter = "The test interpreter is available at $VIRTUAL_ENV/bin/python."
    ui, stream = reviewer(iter(["e", "change the assertion for this issue", "e", interpreter, "y", "n"]))
    with writer(path, new=False) as log:
        review_candidates(extract_candidates(records(path)), cfg, store, log, ui)
    assert "change the assertion" not in stream.getvalue() + path.read_text() + store.path.read_text()
    assert "未通过" in stream.getvalue()
    assert [e.text for e in store.entries()] == [interpreter]
    assert [r["decision"] for r in records(path) if r["event"] == "project_memory_write"] == ["written", "rejected"]
    assert not store.load(TARGET).entries


def test_interrupted_review_resumes_once_without_rerunning_agent(tmp_path):
    path = tmp_path / "original.jsonl"
    cfg = record_session(path)
    store = Store(tmp_path, SOURCE["repo"])
    def answers():
        yield "y"
        raise KeyboardInterrupt
    ui, _ = reviewer(answers())
    with writer(path, new=False) as log:
        with pytest.raises(SessionInterrupted):
            finish_review(path, cfg, store, log, ui, auto_approve=False, auto_write=False)
    ui, _ = reviewer(iter(["y"]))
    with writer(path, new=False) as log:
        finish_review(path, cfg, store, log, ui, auto_approve=False, auto_write=False)
        finish_review(path, cfg, store, log, ui, auto_approve=False, auto_write=False)
    assert [r["decision"] for r in records(path) if r["event"] == "project_memory_write"] == ["written", "written"]
    assert len(store.load(TARGET).entries) == 2


def test_startup_uses_audited_snapshot_on_resume(tmp_path):
    original = tmp_path / "old.jsonl"
    record_session(original)
    store = Store(tmp_path, SOURCE["repo"])
    entry = store.add("env", NO_GIT, task=SOURCE, session_id=original.stem)
    path = tmp_path / "new.jsonl"
    current = dict(task=TARGET, project_memory_tokens=1024)
    ui, stream = reviewer(iter([]))
    with writer(path, new=True) as log:
        section = load_at_start(store, current, log, None, ui)
        saved = next(records(path))
        assert saved["entries"][0]["session_id"] == entry.session_id
        store.clear()
        assert load_at_start(store, current, log, saved, ui) == section
    assert "已加载" in stream.getvalue() and NO_GIT in section
    assert len(list(records(path))) == 1


def test_token_cap_reported_without_exposing_an_omitted_fact(tmp_path):
    original = tmp_path / "old.jsonl"
    record_session(original)
    store = Store(tmp_path, SOURCE["repo"])
    store.add("env", NO_GIT, task=SOURCE, session_id=original.stem)
    ui, stream = reviewer(iter([]))
    with writer(tmp_path / "new.jsonl", new=True) as log:
        assert load_at_start(store, dict(task=TARGET, project_memory_tokens=1), log, None, ui) == ""
    assert "0 条" in stream.getvalue() and "已截断" in stream.getvalue()


def test_cli_offline_import_show_edit_clear(tmp_path, monkeypatch, capsys):
    original = tmp_path / "old.jsonl"
    record_session(original)
    original_bytes = original.read_bytes()
    def cli(action, *args, answers=()):
        choices = iter(answers)
        monkeypatch.setattr(ReviewPrompt, "read_line", lambda self, prompt: next(choices))
        monkeypatch.setattr(sys, "argv", ["session.py", "--runs-dir", str(tmp_path), "memory",
                                         action, "--repo", SOURCE["repo"], *args])
        session.main()
        return capsys.readouterr().out

    cli("edit", "--from-session", original.stem, answers=("y", "n"))
    assert original.read_bytes() == original_bytes
    assert NO_GIT in cli("show")
    store = Store(tmp_path, SOURCE["repo"])
    assert len(store.load(TARGET).entries) == 1
    cli("edit", answers=("1", "The test interpreter is available at $VIRTUAL_ENV/bin/python.", "y"))
    assert store.entries()[0].instance_id is None
    assert not store.load(TARGET).entries
    cli("clear")
    assert not store.entries()
    assert len(list(tmp_path.glob("memory-*.jsonl"))) == 3


def test_project_memory_reaches_real_repair_prompt_but_never_candidate_patch(tmp_path, monkeypatch):
    origin = tmp_path / "previous.jsonl"
    record_session(origin)
    store = Store(tmp_path, SOURCE["repo"])
    store.add("env", NO_GIT, task=SOURCE, session_id=origin.stem)
    source = tmp_path / "source"
    source.mkdir()
    (source / "fixture.py").write_text("x = 1\n")
    def shell(capsule, command, **kwargs):
        tree = capsule / "tree"
        assert all("project-memory" not in p.name for p in tree.rglob("*"))
        if command != "true":
            (tree / "phase1_probe.txt").write_text("before\n")
        return dict(exit_code=0, stdout="", stderr="")
    monkeypatch.setattr(local_workspace, "confined_shell", shell)
    cfg = dict(session_id="later", task=dict(TARGET, problem_statement="repair fixture"), mode="local-repair",
               source=str(source), sandbox="tempdir", scripted=True, strategy="memory", context_tokens=8192,
               keep_turns=3, steps=4, project_memory="auto", project_memory_tokens=1024)
    path = tmp_path / "later.jsonl"
    result = session.execute(path, cfg, interactive=True, auto_approve=True)
    assert result["status"] == "finish_tool" and "+after" in result["patch"]
    requests = [row for row in records(path) if row["event"] == "request"]
    assert requests and all(NO_GIT in r["body"]["messages"][0]["content"] for r in requests)
    assert "project-memory" not in result["patch"] and NO_GIT not in result["patch"]
    assert not list(source.rglob("*.md")) and not list(path.with_suffix(".workspace").rglob("*.md"))


def test_published_write_with_missing_receipt_recovers_without_a_second_approval(tmp_path, monkeypatch):
    path = tmp_path / "old.jsonl"
    cfg = record_session(path)
    store = Store(tmp_path, SOURCE["repo"])
    ui, _ = reviewer(iter(["y"]))
    with writer(path, new=False) as log:
        append = log.append
        def fail_once(row):
            if row["event"] == "project_memory_write":
                raise OSError("simulated journal failure")
            append(row)
        monkeypatch.setattr(log, "append", fail_once)
        with pytest.raises(OSError):
            finish_review(path, cfg, store, log, ui, auto_approve=False, auto_write=False)
    assert len(store.entries()) == 1
    with writer(path, new=False) as log:
        finish_review(path, cfg, store, log, None, auto_approve=True, auto_write=False)
    receipt = next(r for r in records(path) if r["event"] == "project_memory_write")
    assert receipt["decision"] == "recovered" and receipt["entry"]["written_at"] == store.entries()[0].written_at
    assert [e.text for e in store.entries()] == [NO_GIT]


def test_locator_system_section_is_opt_in_for_existing_batch_callers(tmp_path):
    from context_budget import Budget
    from locbench_multistep import run_case
    from readonly_agent.core import Snapshot

    (tmp_path / "main.py").write_text("x = 1\n")
    snapshot = Snapshot(tmp_path, ["main.py"])
    class Count:
        source = "fixture"
        def __call__(self, body):
            return 10
    class Captured(Exception):
        pass
    class Wire:
        records = ()
        def exchange(self, body):
            raise Captured(body)

    requests = []
    for idx, options in enumerate(({}, {"project_memory": ""}, {"project_memory": NO_GIT})):
        wire = Wire()
        with writer(tmp_path / f"locate-{idx}.jsonl", new=True) as wire.log:
            with pytest.raises(Captured) as call:
                run_case("locate fixture", snapshot, None, wire, Budget(Count(), "memory", 8192), **options)
        requests.append(call.value.args[0])
    assert requests[0] == requests[1]
    system = requests[2]["messages"][0]
    assert system["role"] == "system" and system["content"].endswith("\n\n" + NO_GIT)
    system["content"] = system["content"].removesuffix("\n\n" + NO_GIT)
    assert requests[2] == requests[0]


def test_invalid_selected_path_is_rejected_before_session_header(tmp_path):
    path = tmp_path / "invalid.jsonl"
    cfg = dict(session_id=path.stem, task=SOURCE, project_memory=str(tmp_path / "source" / "unexpected.md"))
    with pytest.raises(ValueError):
        session.execute(path, cfg)
    assert not path.exists()
