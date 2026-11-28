"""Verify the published highlight against the immutable v3 recording."""
import json
from pathlib import Path
import runpy
import subprocess
import sys


def test_reproduce_v3_highlight_without_changing_terminal_output(tmp_path):
    root = Path(__file__).resolve().parent.parent
    script = root / "scripts/cut_cast.py"
    plan = runpy.run_path(str(script))
    original = plan["DOCS"] / "interactive-real-demo-v3.cast"
    published = original.with_name("interactive-real-demo-v3-highlight.cast")
    output = tmp_path / "highlight.cast"
    subprocess.run([sys.executable, str(script), str(original), str(output)], check=True)
    assert output.read_bytes() == published.read_bytes()
    source_header, *source = map(json.loads, original.read_bytes().splitlines())
    header, *events = map(json.loads, output.read_bytes().splitlines())
    assert header == source_header and events[-1][0] == 180
    actual = iter(events)
    for start, end, turn, caption in plan["V3"]["clips"]:
        assert next(actual)[1:] == ["o", f"--- 跳到第 {turn} 轮：{caption} ---\r\n"]
        for event in source[start:end]:
            assert next(actual)[1:] == event[1:]
    assert next(actual, None) is None
    for previous, event in zip(events, events[1:]):
        assert event[0] >= previous[0]
        if previous[2].strip().endswith(plan["PROMPTS"]):
            assert event[0] - previous[0] <= 1.000001
