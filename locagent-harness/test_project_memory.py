import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from local_workspace import compare
from project_memory import HERE, Entry, Store
from project_memory_extract import NO_GIT, RELATIVE


@pytest.fixture
def tasks():
    rows = json.loads((HERE / "locbench-memory-metadata.json").read_bytes())
    return [r for r in rows if r["instance_id"] in ("dask__dask-10750", "dask__dask-10796", "dask__dask-10963")]


def record(root, sid, task, *, completed=True):
    rows = [
        dict(event="session", session_id=sid, task=task),
        dict(event="isolation", sandbox="tempdir"),
        dict(event="tool", step=1, name="read", arguments={"path": "/source"},
             result={"error": "ValueError: Path outside task tree"}),
    ]
    if completed:
        rows.append(dict(event="result", status="step_limit"))
    (root / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_source_id_cannot_leak_its_own_fact_on_rerun(tmp_path, tasks):
    store = Store(tmp_path, "dask/dask")
    record(tmp_path, "original", tasks[1])
    entry = store.add("tool", RELATIVE, session_id="original", task=tasks[1])
    assert entry.created_at == tasks[1]["created_at"]
    loaded = store.load(tasks[1], count=len)
    assert (loaded.text, loaded.entries, loaded.tokens, loaded.filtered) == ("", (), 0, {"same_task": 1})


def test_future_source_rejected_even_when_requested_date_is_forged(tmp_path, tasks):
    store = Store(tmp_path, "dask/dask")
    record(tmp_path, "future", tasks[2])
    store.add("tool", RELATIVE, session_id="future", task=tasks[2])
    assert store.load(dict(tasks[0], created_at="2099-01-01T00:00:00Z")).filtered == {"not_earlier": 1}


def test_earlier_source_loads_with_exact_audit(tmp_path, tasks):
    store = Store(tmp_path, "dask/dask")
    record(tmp_path, "early", tasks[0])
    entry = store.add("tool", RELATIVE, session_id="early", task=tasks[0])
    loaded = store.load(tasks[1], count=len)
    assert loaded.text.endswith(f"[tool] {RELATIVE}") and loaded.tokens == len(loaded.text)
    assert loaded.entries == (entry,) and not loaded.truncated and not loaded.filtered
    assert "early" not in loaded.text and entry.written_at.endswith("Z")
    assert store.path.read_text().startswith("# Project memory for dask/dask\n")
    assert store.path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("invalid", ["different_task", "changed_fact", "unknown_source", "unfinished", "missing"])
def test_source_evidence_bound_to_completed_journal(tmp_path, tasks, invalid):
    store = Store(tmp_path, "dask/dask")
    if invalid != "missing":
        record(tmp_path, "earlier", tasks[1] if invalid == "different_task" else tasks[0], completed=invalid != "unfinished")
    category, text = ("env", NO_GIT) if invalid == "changed_fact" else ("tool", RELATIVE)
    store.add(category, text, session_id="earlier", task=None if invalid == "unknown_source" else tasks[0])
    loaded = store.load(tasks[2], count=len)
    assert not loaded.entries and sum(loaded.filtered.values()) == 1


def test_equal_timestamp_and_unknown_current_are_ineligible(tmp_path, tasks, monkeypatch):
    import project_memory as memory

    real = memory._catalog().copy()
    real[memory._task_key(tasks[1])] = real[memory._task_key(tasks[0])]
    monkeypatch.setattr(memory, "_catalog", lambda: real)
    store = Store(tmp_path, "dask/dask")
    record(tmp_path, "earlier", tasks[0])
    store.add("tool", RELATIVE, session_id="earlier", task=tasks[0])
    assert store.load(tasks[1]).filtered == {"not_earlier": 1}
    assert store.load(dict(tasks[1], base_commit="a" * 40)).filtered == {"unknown_current": 1}


def test_dedup_preserves_earliest_independently_evidenced_source(tmp_path, tasks):
    store = Store(tmp_path, "dask/dask")
    for source, task in (("late", tasks[2]), ("early", tasks[0])):
        record(tmp_path, source, task)
        assert store.add("tool", RELATIVE.upper().replace(" ", "  "), session_id=source, task=task)
    assert store.add("tool", RELATIVE, session_id="late", task=tasks[2]) is None
    assert [e.session_id for e in store.entries()] == ["early"]
    assert store.load(tasks[1], count=len).entries[0].session_id == "early"


def test_duration_deduplicates_only_the_matching_command(tmp_path):
    store = Store(tmp_path, "dask/dask")
    assert store.add("test", "Use pytest -q (about 1 s).", session_id="a")
    assert store.add("test", "Use pytest -q (about 6 s).", session_id="b") is None
    assert store.add("test", "Use python -m pytest -q (about 6 s).", session_id="b")
    assert len(store.entries()) == 2


def test_truncation_counts_the_full_section_and_only_whole_entries(tmp_path):
    store = Store(tmp_path, "dask/dask")
    first = store.add("env", NO_GIT, session_id="first")
    initial = store.load(None, evaluation=False, count=len)
    store.add("tool", RELATIVE, session_id="second")
    partial = store.load(None, max_tokens=initial.tokens, evaluation=False, count=len)
    assert partial.truncated and partial.tokens == len(initial.text) and partial.entries == (first,)
    assert partial.text == initial.text
    small = store.load(None, max_tokens=1, evaluation=False, count=len)
    assert small.truncated and (small.tokens, small.text, small.entries) == (0, "", ())


@pytest.mark.parametrize(("category", "text"), [
    ("solution", "Use pytest."),
    ("test", "Use pytest tests/test_case.py::test_answer."),
    ("test", "Use pytest -k personal_expression."),
    ("env", "Contact engineer@example.invalid."),
    ("layout", "Update src/target.py to remove the conditional."),
    ("pitfall", "Insert a return before the second branch."),
    ("tool", RELATIVE + "\n+    return 9"),
])
def test_unsafe_input_is_rejected_without_echo_or_write(tmp_path, category, text):
    store = Store(tmp_path, "dask/dask")
    with pytest.raises(ValueError) as caught:
        store.add(category, text, session_id="test")
    assert text not in str(caught.value) and not store.path.exists()


def test_secret_in_approved_shape_or_metadata_is_rejected(tmp_path):
    store = Store(tmp_path, "dask/dask")
    with pytest.raises(ValueError):
        store.add("tool", RELATIVE, session_id="one", secrets=["workspace-relative"])
    with pytest.raises(ValueError):
        store.add("tool", RELATIVE, session_id="sensitive-source", secrets=["sensitive-source"])
    assert not store.path.exists()


def test_all_five_categories_round_trip_and_manual_edits_lose_source(tmp_path, tasks):
    store = Store(tmp_path, "dask/dask")
    record(tmp_path, "original", tasks[0])
    entries = [store.add(cat, text, session_id="original", task=tasks[0]) for cat, text in
               [("env", NO_GIT), ("tool", RELATIVE), ("test", "Use python -m pytest <test-selector> -q."),
                ("pitfall", "Check source file write permissions if an edit is denied."), ("layout", "Tests live in tests/.")]]
    assert store.entries() == entries
    with pytest.raises(ValueError):
        store.replace(entries[1], "tool", "Replace the answer.", session_id="manual")
    assert store.entries() == entries
    changed = store.replace(entries[1], "layout", "Package sources live in src/.", session_id="manual")
    assert changed.session_id == "manual" and changed.created_at is None
    assert changed not in store.load(tasks[1], count=len).entries
    store.remove(changed)
    assert len(store.entries()) == 4 and store.clear() == 4 and not store.entries()


def test_edited_markdown_cannot_bypass_content_policy_or_repo_binding(tmp_path):
    store = Store(tmp_path, "dask/dask", "custom.md")
    store.add("env", NO_GIT, session_id="first")
    wrong = Store(tmp_path, "other/repo", store.path)
    with pytest.raises(ValueError):
        wrong.entries()
    with pytest.raises(ValueError):
        wrong.clear()
    store.path.write_text(store.path.read_text().replace(NO_GIT, "Edit tests/the_target.py."))
    with pytest.raises(ValueError):
        store.load(None, evaluation=False)


def test_storage_never_enters_the_candidate_patch(tmp_path):
    source, tree = tmp_path / "source", tmp_path / "candidate"
    source.mkdir()
    tree.mkdir()
    for folder in (source, tree):
        (folder / "a.py").write_text("ok = True\n")
    store = Store(tmp_path / "runs", "dask/dask", forbidden_roots=(source, tree))
    store.add("env", NO_GIT, session_id="demo")
    assert compare(source, tree) == ""
    (tree / "a.py").write_text("ok = False\n")
    patch = compare(source, tree)
    assert "+ok = False" in patch and "project-memory" not in patch and NO_GIT not in patch
    assert not list(tree.glob("*.md"))
    with pytest.raises(ValueError):
        Store(tmp_path / "runs", "dask/dask", tree / "memory.md")
    with pytest.raises(ValueError):
        Store(tree / "runs", "dask/dask", forbidden_roots=(tree,))


def test_symlinks_and_hardlinks_cannot_redirect_memory(tmp_path):
    source = tmp_path / "candidate"
    source.mkdir()
    private = tmp_path / "project-memory"
    private.symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError):
        Store(tmp_path, "dask/dask")
    private.unlink()
    private.mkdir()
    store = Store(tmp_path, "dask/dask")
    target = source / "candidate.md"
    target.write_text("original")
    store.path.symlink_to(target)
    with pytest.raises(OSError):
        store.add("tool", RELATIVE, session_id="demo")
    store.path.unlink()
    store.path.hardlink_to(target)
    with pytest.raises(ValueError):
        store.entries()
    assert target.read_text() == "original"


def test_concurrent_add_and_read_preserve_complete_unique_facts(tmp_path):
    store = Store(tmp_path, "dask/dask")
    facts = [("env", NO_GIT), ("tool", RELATIVE), ("layout", "Tests live in tests/.")]
    def add(pair):
        store.add(*pair, session_id="operator")
        return store.entries()
    with ThreadPoolExecutor(max_workers=5) as executor:
        snapshots = list(executor.map(add, facts * 4))
    assert {e.text for e in store.entries()} == {text for _, text in facts}
    assert all(all(isinstance(e, Entry) for e in snapshot) for snapshot in snapshots)


def test_disabled_and_empty_load_create_no_files(tmp_path):
    for option in ("off", "auto"):
        store = Store(tmp_path, "dask/dask", option)
        loaded = store.load(None)
        assert loaded.entries == () and loaded.text == "" and loaded.tokens == 0 and not loaded.truncated
    assert not list(tmp_path.iterdir())


def test_distinct_repositories_cannot_collide_on_separator(tmp_path):
    left = Store(tmp_path, "some__user/repo")
    right = Store(tmp_path, "some/user__repo")
    assert left.path != right.path
    left.add("env", NO_GIT, session_id="left")
    assert not right.entries()


def test_redirected_runs_directory_cannot_point_into_a_saved_workspace(tmp_path):
    workspace = tmp_path / "saved.workspace" / "base"
    workspace.mkdir(parents=True)
    path = tmp_path / "alias"
    path.symlink_to(workspace, target_is_directory=True)
    with pytest.raises(ValueError):
        Store(path, "dask/dask")


def test_unchanged_manual_edit_preserves_provenance(tmp_path, tasks):
    record(tmp_path, "early", tasks[0])
    store = Store(tmp_path, "dask/dask")
    entry = store.add("tool", RELATIVE, session_id="early", task=tasks[0])
    assert store.replace(entry, "tool", RELATIVE.upper(), session_id="manual") is None
    assert store.entries() == [entry] and store.load(tasks[1], count=len).entries == (entry,)

def test_verified_tasks_use_the_public_instance_date_and_base(tmp_path):
    rows = json.loads((HERE.parent / "data/selection/verified-metadata.json").read_bytes())
    early, late = sorted((r for r in rows if r["repo"] == "astropy/astropy"),
                         key=lambda r: r["created_at"])[:2]
    store = Store(tmp_path, early["repo"])
    record(tmp_path, "verified-early", early)
    entry = store.add("tool", RELATIVE, task=early, session_id="verified-early")
    assert store.load(late, count=len).entries == (entry,)
    assert store.load(early).filtered == {"same_task": 1}
    assert store.load(dict(late, base_commit="b" * 40)).filtered == {"unknown_current": 1}
