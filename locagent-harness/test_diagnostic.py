import json

import pytest

from context_budget import Budget, Diagnostic, STRATEGIES, Truncate, packed


TRACE = ('Traceback (most recent call last):\n'
         '  File "pkg/example.py", line 8, in load\n'
         '    reader()\n'
         '    ^^^^^^^^\n'
         'ValueError: invalid input')


@pytest.mark.parametrize("wrap", [lambda text: text, lambda text: json.dumps({"exit_code": 1, "stderr": text})])
def test_full_trace_in_middle_of_long_output(wrap):
    long_line = "x" * 1500
    content = wrap("\n".join((long_line, TRACE, "FAILED test_a.py::test_case", long_line)))
    output = STRATEGIES["diagnostic"]().tool(content)
    assert TRACE in output
    assert "FAILED test_a.py::test_case" in output.splitlines()
    assert "[truncated]" in output and long_line not in output


def test_overflow_protects_last_whole_trace_and_all_exception_headers():
    earlier = TRACE.replace("example.py", "earlier.py").replace("ValueError: invalid input", "TypeError: first")
    headers = [f"KeyError: exception {i}" for i in range(40)]
    content = "\n".join([earlier, *headers, *("ERROR test " + str(i) for i in range(60)), TRACE])
    output = Diagnostic().tool(content)
    assert TRACE in output and all(line in output.splitlines() for line in headers + ["TypeError: first"])
    assert "earlier.py" not in output and "ERROR test " not in output
    assert len(output.split("[diagnostics]\n")[1].splitlines()) > Diagnostic.line_limit


def test_optional_diagnostic_lines_are_capped_with_recent_lines_preferred():
    lines = [f"tool: command not found {i}" for i in range(50)]
    output = Diagnostic().tool("\n".join(lines)).split("[diagnostics]\n")[1].splitlines()
    assert output == lines[-Diagnostic.line_limit:]
    assert Diagnostic().tool("just text" * 100) == Truncate().tool("just text" * 100)


def test_in_budget_skips_diagnostic_strategy(monkeypatch):
    def unexpected(*args):
        pytest.fail("in-budget request touched compression")
    monkeypatch.setattr(Diagnostic, "tool", unexpected)
    monkeypatch.setattr(Diagnostic, "history", unexpected)
    body = {"tools": [], "messages": [{"role": r, "content": t} for r, t in [
        ("system", "system"), ("user", "task"), ("assistant", "tool"), ("tool", TRACE),
        ("assistant", "tool"), ("tool", "recent")]]}
    class Count:
        source = "test"
        def __call__(self, body):
            return len(packed(body))
    events = []
    prepared, _ = Budget(Count(), "diagnostic", len(packed(body)), 1).prepare(
        body, lambda kind, **_: events.append(kind))
    assert prepared == body and events == ["token_count"]


def test_plain_bracketed_output_preserves_literal_backslashes():
    exception = r"ValueError: C:\new\notes"
    content = "[status] reading path\n" + "x" * 1000 + "\n" + exception + "\n" + "y" * 1000
    assert exception in Diagnostic().tool(content).splitlines()
