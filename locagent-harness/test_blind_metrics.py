"""Blind retrieval evidence is scored independently of the main agent's later reads."""
import pytest

from paired_eval.metrics import CaseEvents, report, score


def opening(**changes):
    event = dict(event="blind_opening", step=0, name="locagent_retrieve", query="ParserError",
                 paths=["candidate.py"], decision="call", invalid=False, fallback_reason=None,
                 invoked=True, prompt_tokens=42, completion_tokens=10, latency_ms=10.0)
    return dict(event, **changes)


def attempt(name, step, paths):
    return dict(event="tool_attempt", step=step, name=name, arguments={},
                paths=paths, delivered=True, invalid=False)


def scored(events, arm="blind_first_turn", gold=("gold.py",)):
    row = events.prediction(dict(status="completed", files=["gold.py"], steps=3), [])
    row.update(instance_id="example", retriever_router=arm)
    return score(row, gold, lambda files, labels, _: {5: {"acc": int(bool(set(files) & set(labels)))}} if labels else None)


def test_early_path_and_late_read_are_distinct():
    events = CaseEvents()
    events.append(opening(paths=["gold.py"]))
    events.append(attempt("locagent_retrieve", 0, ["gold.py"]))
    events.append(attempt("read_file", 2, ["gold.py"]))
    r = scored(events)
    assert (r["small_model_first_turn_hit"], r["first_hit_round"], r["first_gold_read_round"]) == (1, 0, 2)
    assert r["small_model"]["calls"] == 1 and r["tool_call_count"] == 2
    assert r["small_model_first_turn"]["query"] == "ParserError"
    assert scored(events, gold=())["small_model_first_turn_hit"] is None

    miss = CaseEvents()
    miss.append(opening(paths=["distractor.py"]))
    miss.append(attempt("read_file", 2, ["gold.py"]))
    assert scored(miss)["small_model_first_turn_hit"] == 0
    assert scored(miss)["first_hit_round"] == 2


@pytest.mark.parametrize(("decision", "reason", "invalid"), [
    ("fallback", "timeout", False), ("fallback", "unknown_tool", True), ("no_call", None, False)
])
def test_unsuccessful_opening_is_scored_miss(decision, reason, invalid):
    e = CaseEvents()
    e.append(opening(decision=decision, name=None, query=None, invalid=invalid, paths=[], fallback_reason=reason))
    r = scored(e)
    assert r["small_model_first_turn_hit"] == 0 and r["first_hit_round"] is None
    assert r["invalid_call_count"] == int(invalid)
    assert r["fallback_count"] == int(reason is not None)
    assert r["tool_call_count"] == 0 and r["small_model"]["calls"] == 1


def test_compare_all_first_round_searches_and_escape_queries():
    base = CaseEvents(secrets=("private-fixture",))
    for query in ["first|query", "private-fixture"]:
        base.append(dict(event="main_opening_search", name="search_text", query=query))
    base_row = scored(base, "baseline")
    assert base_row["small_model_first_turn_hit"] is None
    assert [item["query"] for item in base_row["main_first_turn_searches"]] == ["first|query", "[redacted]"]
    blind = CaseEvents()
    blind.append(opening())
    text = report([scored(blind), base_row], "live")
    assert 'first&#124;query' in text and 'private-fixture' not in text
    assert "ParserError" in text and "直接命中金标 0/1" in text
    assert "1 对" in text and "首读金标轮" in text and "API 费" in text
