import json

import pytest

from project_memory_extract import extract_candidates


def tool(step, name, arguments, result):
    return dict(event="tool", step=step, name=name, arguments=json.dumps(arguments), result=result)


def bash(step, command, stdout="", stderr="", status=0):
    return tool(step, "bash", {"command": command}, dict(exit_code=status, stdout=stdout, stderr=stderr))


def test_piped_pytest_uses_summary_merges_durations_and_forgets_issue_selectors():
    command = 'cd $(pwd); python -m pytest tests/test_private_target.py -k "sensitive_name" -q'
    facts = extract_candidates([
        bash(10, command + " 2>&1 | tail -20", "= \x1b[32m94 passed\x1b[0m, 2276 deselected in 1.93s ="),
        bash(25, command + " 2>&1 | tail -8", "94 passed, 2276 deselected in 1.89s"),
    ])
    assert [(f.category, f.text, f.steps) for f in facts] == [
        ("test", "Use python -m pytest <test-selector> -k <expression> -q (about 2 s).", (10, 25))]


@pytest.mark.parametrize("event", [
    bash(1, "pytest tests | tail -20", "1 failed, 30 passed in 1.0s"),
    bash(1, "pytest tests | tail -20", "30 passed in 1.0s\n1 failed in 1.2s"),
    bash(1, "pytest tests", "30 passed in 1.0s", status=1),
    bash(1, "pytest -q", "30 skipped in 1.0s"),
    bash(1, "echo 'pytest tests'", "30 passed in 1.0s"),
    bash(1, "pytest tests || echo '30 passed in 1.0s'", "30 passed in 1.0s"),
    bash(1, "pytest tests --junitxml=private.xml", "30 passed in 1.0s"),
    dict(event="approval", name="bash", step=1, command="pytest tests"),
    dict(event="request", step=1, body={"content": "pytest tests; 30 passed in 1.0s"}),
])
def test_unsuccessful_unverified_or_proposed_pytest_is_not_a_candidate(event):
    assert extract_candidates([event]) == []


def test_direct_pytest_without_selector():
    facts = extract_candidates([bash(2, "pytest -q", "4 passed, 1 warning in 0.22s")])
    assert [(f.category, f.text) for f in facts] == [("test", "Use pytest -q (about 1 s).")]


def test_tempdir_git_fact_requires_actual_stderr_or_specific_review():
    denied = dict(event="decision", name="bash", step=2, decision="用户要求修改",
                  feedback="当前是没有 .git 的 tempdir 源码副本。")
    rows = [bash(1, "ls && git log -3", stderr="fatal: not a git repository: .git", status=128), denied]
    assert extract_candidates(rows) == []
    facts = extract_candidates([{"event": "isolation", "sandbox": "tempdir"}, *rows])
    assert len(facts) == 1 and facts[0].steps == (1, 2)
    assert facts[0].text == "The tempdir source copy has no .git directory."


def test_verified_import_errors_merge_and_omit_unknown_names_and_source_mentions():
    evidence = "ModuleNotFoundError: No module named 'dask_expr'"
    rows = [bash(3, "rg dask_expr", stdout=evidence),
            bash(4, "python -c 'import dask_expr'", stderr=evidence, status=1),
            bash(7, "python -c 'import dask_expr' 2>&1 | tail -2", stdout=evidence),
            bash(8, "python test.py", stderr="ModuleNotFoundError: No module named 'private_package'")]
    facts = extract_candidates(rows)
    assert [(f.text, f.steps) for f in facts] == [
        ("The optional dask-expr package is unavailable in the test environment.", (4, 7))]


def test_boundary_and_review_reasons_never_quote_paths_patches_or_feedback():
    facts = extract_candidates([
        tool(3, "read", {"path": "/tmp/answer.py"}, {"error": "ValueError: Path outside task tree"}),
        dict(event="decision", name="bash", step=9, decision="用户要求修改",
             feedback="第 5 轮已列出这些命中。请处理 private_target。"),
        tool(18, "edit", {"path": "answer.py", "old": "before", "new": "after"},
             {"error": "PermissionError: [Errno 13] Permission denied: 'answer.py'"}),
        dict(event="decision", name="bash", step=21, decision="用户要求修改",
             feedback="The fix is to change the issue-specific method to return True."),
    ])
    assert [(f.category, f.text) for f in facts] == [
        ("tool", "Use workspace-relative paths with file tools."),
        ("pitfall", "Run a focused test before repeating a search with the same hits."),
        ("pitfall", "Check source file write permissions if an edit is denied."),
    ]


def test_source_print_and_echo_after_probe_cannot_certify_missing_module():
    evidence = "ModuleNotFoundError: No module named 'pandas'"
    rows = [
        bash(1, 'python -c "print(123)"', stderr=evidence, status=1),
        bash(2, "pytest --version", stderr=evidence, status=3),
        bash(3, 'python -c "import pandas"; cat transcript', stdout=evidence, status=1),
        bash(4, "echo 'python -c \"import pandas\"'; false", stdout=evidence, status=1),
        bash(5, 'python -c "import scipy; print(scipy.__version__)"', stderr=evidence, status=1),
    ]
    assert extract_candidates(rows) == []
    errors = "________ ERROR collecting tests/test_main.py ________\nE   " + evidence
    fact, = extract_candidates([bash(6, "pytest -q", stdout=errors, status=2),
                                bash(7, "pytest -q", stdout=errors, status=2)])
    assert (fact.category, fact.text, fact.steps) == (
        "env", "The pandas package is unavailable in the test environment.", (6, 7))


def test_docker_file_boundary_checks_stderr_of_failed_operations_only():
    rejection = "Traceback (most recent call last):\nValueError: path_outside_repository\n"
    facts = extract_candidates([
        tool(1, "read", {"path": "/outside"}, {"exit_code": 1, "stderr": rejection}),
        tool(2, "edit", {"path": "../outside"}, {"exit_code": 1, "stderr": rejection}),
        tool(3, "read", {"path": "/outside"}, {"exit_code": 0, "stdout": rejection}),
    ])
    assert len(facts) == 1
    assert (facts[0].text, facts[0].steps) == ("Use workspace-relative paths with file tools.", (1, 2))


def test_locator_joins_separate_read_outcomes_to_matching_calls():
    def read(call_id, path):
        return {"id": call_id, "function": {"name": "read_file", "arguments": json.dumps({"path": path})}}
    def outcome(call_id, payload):
        return dict(event="tool_result", step=1, message=dict(
            role="tool", tool_call_id=call_id, content=json.dumps(payload)))
    calls = [read("bad", "/absolute"), read("doc", "docs/guide.md"), read("lost", "tests/test_x.py")]
    facts = extract_candidates([
        dict(event="provider_reply", step=1, body={"choices": [{"message": {"tool_calls": calls}}]}),
        outcome("unrelated", {"error": "ValueError"}),
        outcome("bad", {"error": "ValueError"}),
        outcome("doc", {"text": "issue-specific contents", "total_lines": 3}),
        outcome("lost", {"error": "ValueError"}),
    ])
    assert [(f.category, f.text) for f in facts] == [
        ("layout", "Documentation lives in docs/."), ("tool", "Use workspace-relative paths with file tools.")]


def test_layout_uses_only_generic_templates_from_successful_relative_reads():
    paths = ["tests/test_problem.py", "pkg/tests/test_target.py", "src/pkg/private.py",
             "outside/../docs/issue.md", "docs/missing.md"]
    facts = extract_candidates([tool(i, "read", {"path": path}, {"exit_code": int(i == len(paths))})
                                for i, path in enumerate(paths, 1)])
    assert [f.text for f in facts] == ["Tests live in tests/.", "Tests live alongside the package modules.",
                                       "Package sources live in src/."]


def test_interpreter_requires_confirmed_preflight_and_hides_venv_path():
    config = dict(event="session", test_venv="/machine-specific/venv")
    isolation = dict(event="isolation", sandbox="tempdir", interpreter="/machine-specific/venv/bin/python")
    assert extract_candidates([config]) == []
    assert extract_candidates([config, dict(isolation, interpreter="/usr/bin/python")]) == []
    fact, = extract_candidates([config, isolation])
    assert (fact.text, fact.steps) == ("The test interpreter is available at $VIRTUAL_ENV/bin/python.", (0,))


def test_first_result_closes_tool_evidence_window():
    rows = [bash(1, "pytest -q", "4 passed in 2s"), dict(event="result", status="finished"),
            bash(2, "python -c 'import pandas'", stderr="ModuleNotFoundError: No module named 'pandas'", status=1),
            dict(event="result", status="finished")]
    fact, = extract_candidates(rows)
    assert (fact.category, fact.steps) == ("test", (1,))
