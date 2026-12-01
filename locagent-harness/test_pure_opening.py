from types import SimpleNamespace
import json

from eval_pure_opening import grade, one_opening


def test_grading_respects_order_and_deduplicates_only_once():
    row = {"returned_paths": ["a"] * 3 + list("bcdefghij")}
    result = grade(row, ["f"])
    assert (result["hit_at_5"], result["hit_at_10"], result["first_gold_rank"]) == (0, 1, 6)
    assert grade({"returned_paths": []}, ["f"])["hit_at_10"] == 0


def test_empty_reply_and_real_tool_fields_without_main_agent():
    class Tools:
        snapshot = SimpleNamespace(files={"z.py": "", "a.py": ""})
        def respond(self, name, args, capacity):
            assert name == "search_text" and args == {"query": "foo", "offset": 0} and capacity == 4096
            return dict(text="z.py:1: foo\nz.py:2: foo\na.py:1: foo", next_offset=None)
    def transport(body):
        assert list(json.loads(body["messages"][-1]["content"])) == ["issue"]
        assert body["temperature"] == 0 and body["max_tokens"] == 128
        msg = {"role": "assistant", "content": '<tool_call>{"name":"search_text","arguments":{"query":"foo","offset":0}}</tool_call>'}
        return dict(model=body["model"], choices=[dict(finish_reason="stop", message=msg)])
    row = one_opening("foo", Tools(), transport, "qwen3-4b-base")
    assert row["returned_paths"] == ["z.py", "a.py"] and row["tool_attempts"] == 1
