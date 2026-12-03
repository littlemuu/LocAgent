from hashlib import sha256
import json

import pytest

from replay_repair_guidance import alternating_runs, replay


def journal(tmp_path, commands):
    path = tmp_path / "fixture.jsonl"
    rows = [dict(event="session", steps=len(commands))]
    changed = False
    for step, batch in enumerate(commands, start=1):
        rows.append(dict(event="request", step=step))
        for command in batch:
            if command == "edit":
                rows.append(dict(event="tool", step=step, name="edit", result=dict(exit_code=0)))
                changed = True
            else:
                rows.append(dict(event="tool", step=step, name="bash", result=dict(exit_code=0),
                                 arguments=json.dumps(dict(command=command))))
    rows.append(dict(event="result", patch="fixture" if changed else ""))
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path, sha256(path.read_bytes()).hexdigest()


def test_saved_rounds_require_delivery_entire_repeat_and_unchanged_diff(tmp_path):
    a, b = "pytest x.py", "pytest y.py"
    path, checksum = journal(tmp_path, [[a, a], [b], [a], [b], [a], [b], [a, "ls"], ["edit"], [a]])
    result = replay(path, checksum)
    assert result["first_repeated_round"] == 3
    assert result["stalls"] == [dict(after=5, target_step=6, matching_rounds=[1, 3, 5], reason="alternating")]
    assert result["countdowns"] == [dict(step=5, diff_empty=True)]
    assert result["candidate_rounds"] == [6]
    assert result["changed_rounds"] == [8]


def test_equivalent_commands_and_no_final_undeliverable_prompt(tmp_path):
    a, b = "pytest  -q x.py", "pytest -q 'x.py'"
    assert replay(*journal(tmp_path, [[a], [b], [a]]))["stalls"] == []
    result = replay(*journal(tmp_path, [[a], [b], [a], [a]]))
    assert result["stalls"][0]["reason"] == "equivalent_command"
    assert result["candidate_rounds"] == [4]
    assert result["countdowns"] == []


def test_alternation_excludes_interruptions_and_diff_boundaries():
    pattern = "ACABABAB"
    rounds = {i: {k} for i, k in enumerate(pattern, 1)}
    assert alternating_runs(rounds, set()) == [[3, 8]]
    assert alternating_runs(rounds, {4}) == []
    rounds[4] = {"A", "B"}
    assert alternating_runs(rounds, set()) == []


def test_replay_requires_audited_bytes_and_full_record(tmp_path):
    path, checksum = journal(tmp_path, [["pytest x"]])
    with pytest.raises(ValueError, match="differs"):
        replay(path, "0" * 64)
    path.write_bytes(path.read_bytes().split(b'{"event": "result"')[0])
    with pytest.raises(ValueError, match="Incomplete"):
        replay(path, sha256(path.read_bytes()).hexdigest())
