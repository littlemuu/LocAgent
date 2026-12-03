from hashlib import sha256
import json

import pytest

from replay_dask_failures import (
    RECHUNK_LAYOUT, RESHAPE_ERROR, analyze_dask, audit_session, before_transition,
    repeated_rounds, reproduction, sandbox_failure, summarize,
)


RESHAPE = 'print(reshape_blockwise(da.ones((3,)), shape=(3,), chunks=((3,),)))'


def test_only_issue_specific_evidence_establishes_reproduction():
    task = "pm-pair-11541-off"
    exception = {"exit_code": 1, "stderr": RESHAPE_ERROR}
    assert reproduction(task, RESHAPE, exception) == "reported_equal_dimension_exception"
    assert reproduction(task, RESHAPE.replace("shape=(3,)", "shape=(9,)"), exception) is None
    assert reproduction(task, RESHAPE, {"exit_code": 1, "stderr": "ImportError"}) is None
    assert reproduction("demo", "pytest", {"exit_code": 0, "stdout": "94 passed"}) is None
    rechunk = "da.random.random((5000,300,372), chunks=(600,150,172)).rechunk((-1,'auto','auto'))"
    assert reproduction("11354", rechunk, {"exit_code": 0, "stdout": RECHUNK_LAYOUT})
    assert reproduction("11354", rechunk, {"exit_code": 0, "stdout": "670"}) is None


def test_repeat_window_is_inclusive_and_changes_break_the_epoch():
    probes = {1: {"A"}, 2: {"B"}, 6: {"A"}, 8: {"B"}, 9: {"A"}, 10: {"A"}}
    assert repeated_rounds(probes, changes={9}) == [6]


def test_directory_failure_needs_direct_evidence():
    err = {"exit_code": 1, "stderr": "bash: cd: /a/candidate/tree: No such file or directory"}
    assert sandbox_failure("cd /a/candidate/tree", err, set()) is None
    assert sandbox_failure("cd /a/candidate/tree", err, {"/a/candidate/tree"}) == "previous_cwd_missing"
    denied = {"exit_code": 1, "stderr": "Operation not permitted"}
    assert sandbox_failure("touch ./source.py", denied, set()) is None
    assert sandbox_failure("cd /tmp && touch t.py", denied, set()) == "temporary_directory_denied"
    assert sandbox_failure("cd /tmp && touch t.py", dict(denied, exit_code=0), set()) is None


def test_exposure_excludes_anchor_transition_and_right_censors():
    steps = list(range(1, 7))
    assert before_transition(steps, 2, {4}) == [3]
    assert before_transition(steps, 2, set()) == [3, 4, 5, 6]
    assert before_transition(steps, 2, {2}) == []
    assert before_transition(steps, None, set()) == []


def test_annotated_journal_real_results_denominators_and_no_raw_payload(tmp_path):
    commands = [
        ("cat code.py", ["read"], {"exit_code": 0, "stdout": "implementation"}),
        (f'python -c "{RESHAPE}"', ["test"], {"exit_code": 1, "stderr": RESHAPE_ERROR}),
        ("grep name code.py", ["search"], {"exit_code": 0, "stdout": "code evidence"}),
        ("grep name tests.py", ["search"], {"exit_code": 0, "stdout": "new test evidence"}),
        ("grep name code.py", ["search"], {"error": "review_denied"}),
        ("pytest tests.py", ["test"], {"exit_code": 0, "stdout": "passed"}),
    ]
    journal, annotated = [], []
    for step, (command, categories, result) in enumerate(commands, 1):
        journal.append({"event": "request", "step": step})
        journal.append(dict(event="tool", step=step, name="bash", result=result,
                            arguments=json.dumps({"command": command})))
        action = dict(tool="bash", journal_line=len(journal), categories=categories,
                      outcome="returned" if "exit_code" in result else "review_denied")
        annotated.append(dict(step=step, actions=[action]))
    path = tmp_path / "journal.jsonl"
    raw = "\n".join(json.dumps(r) for r in journal).encode()
    path.write_bytes(raw)
    audit = dict(session="pm-pair-11541-off", journal_sha256=sha256(raw).hexdigest(),
                 target="code.py", rounds_count=6, rounds=annotated, first_pytest=6, first_target_read=1)
    stats = audit_session(path, audit)
    assert stats["reproduction_step"] == 2
    assert stats["hits"]["over_retrieval"] == [3]
    assert stats["eligible"]["delayed_edit_test"] == [3, 4, 5]
    assert stats["hits"]["delayed_edit_test"] == [5]
    assert summarize([stats], "delayed_edit_test") == dict(sessions_hit=1, sessions_eligible=1,
        rounds_hit=1, rounds_eligible=3, cohort_sessions=1, cohort_rounds=6)
    assert "implementation" not in json.dumps(stats)
    path.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="Checksum"):
        audit_session(path, audit)


def test_reject_unaudited_manifest_before_opening_logs(tmp_path):
    path = tmp_path / "diagnosis.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="Checksum"):
        analyze_dask(tmp_path, path)
