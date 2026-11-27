from collections import Counter

import pytest

from replay_context_memory import add_round, derived, evidence, facts, patch_paths, retention, visible


def test_retention_counts_visible_distinct_targets():
    pool = [
        ("user", "src/a.py src/a.py src/missing.pyx"),
        ("tool", 'Traceback (most recent call last):\n  File "src/a.py", line 8, in f\nValueError: bad'),
        ("assistant", "KeyError: only in my reasoning"),
        ("user", "elsewhere/a.py /testbed/src/b.py a.py.old\nValueError: bad"),
    ]
    data = facts(pool, ["src/a.py", "src/b.py", "src/missing.py"], ["src/a.py", "dir/new.py"])
    before = evidence([0, 1, 2], data, original=True)
    after = evidence([3], data, original=False)
    assert retention(before, after) == {"gold_path": (1, 0), "patch_filename": (1, 1), "error_line": (3, 1)}
    assert retention(before, before)["error_line"] == (3, 3)
    assert data[3][0] == {"src/b.py"}


def test_tool_json_arguments_and_partial_errors():
    value = visible({"role": "tool", "content": '{"stderr":"Traceback (most recent call last):\\nTypeError: broken"}'})
    later = visible({"role": "assistant", "tool_calls": [{"function": {
        "name": "read", "arguments": '{"path":"src/a.py"}'}}]})
    data = facts([value, later, ("user", "TypeError: bro[truncated]")], ["src/a.py"], [])
    assert data[1][0] == {"src/a.py"}
    assert retention(evidence([0], data, original=True), evidence([2], data, original=False))["error_line"] == (2, 0)


def test_counts_weighted_across_rounds_and_absent_targets():
    stats = Counter()
    add_round(stats, 12, 8, 10, True, dict(gold_path=(3, 1), patch_filename=(0, 0), error_line=(1, 0)))
    add_round(stats, 4, 4, 10, False, dict(gold_path=(1, 1), patch_filename=(0, 0), error_line=(0, 0)))
    result = derived(stats)
    assert result["compression_rate"] == .25 and result["gold_path_retention"] == .5
    assert result["gold_path_triggered_retention"] == pytest.approx(1/3)
    assert result["patch_filename_retention"] is None
    assert result["error_line_retention"] == 0
    assert (result["triggered_rounds"], result["over_before"], result["over_after"]) == (1, 1, 0)


def test_empty_and_renamed_final_patch():
    assert patch_paths("") == set()
    assert patch_paths("diff --git a/src/b.py b/tests/c.py\nrename from src/b.py") == {"src/b.py", "tests/c.py"}


def test_visible_complete_line_inside_clipped_json_and_path_punctuation():
    clipped = visible({"role": "tool", "content": '{"stderr":"TypeError: bad\\n[truncated]'})
    features = facts([clipped, ("tool", "raise TypeError('example')\nSee src/x.py.")], ["src/x.py"], [])
    assert features[0][3] == {"TypeError: bad"}
    assert features[1][3] == set()
    assert features[1][0] == {"src/x.py"}


def test_over_budget_column_is_conditioned_on_trigger():
    stats = Counter()
    empty = dict(gold_path=(0, 0), patch_filename=(0, 0), error_line=(0, 0))
    for after, changed in [(95, True), (80, True), (100, False)]:
        add_round(stats, 100, after, 90, changed, empty)
    assert stats["over_after"] == 2
    assert stats["triggered_over_after"] == 1


def test_stage_attribution_records_loss_and_recovery_without_double_counting():
    from replay_context_memory import stage_losses

    before = [{"a.py", "b.py", "c.py"}, set(), {"error A", "error B"}]
    middle = [{"b.py"}, set(), {"error A", "error B"}]
    final = [{"c.py", "new.py"}, set(), {"error A"}]
    assert stage_losses(before, middle, final) == {
        "gold_path_tool_lost": 2, "gold_path_history_lost": 1,
        "gold_path_restored": 1, "gold_path_net_lost": 2,
        "error_line_tool_lost": 0, "error_line_history_lost": 1,
        "error_line_restored": 0, "error_line_net_lost": 1}
