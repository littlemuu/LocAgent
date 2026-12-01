"""Deterministic model stand-ins. They only see the same messages as a model."""
import json
import re
from time import perf_counter


def tool_call(name, args, ident):
    return {"type": "function", "id": ident, "function": {"name": name, "arguments": json.dumps(args)}}


def reply(message, reason):
    return {"choices": [{"finish_reason": reason, "message": {"role": "assistant", **message}}]}


def issue_query(issue):
    title = issue.splitlines()[0]
    words = re.findall(r"[A-Za-z][A-Za-z0-9_]+", title)
    identifiers = [w for w in words if "_" in w or re.search("[a-z][A-Z]", w)]
    return next(iter(identifiers or words), "source")[:256]


class ScriptedMain:
    def __init__(self, log, count):
        self.log, self.count, self.records = log, count, []

    def exchange(self, body):
        start = perf_counter()
        messages = body["messages"]
        by_id = {c["id"]: c["function"] for m in messages for c in m.get("tool_calls", [])}
        paths = []
        verified = []
        for m in messages:
            if m["role"] != "tool":
                continue
            fn = by_id[m["tool_call_id"]]
            obj = json.loads(m["content"])
            text = obj.get("text", "")
            if fn["name"] == "read_file" and text:
                verified.append(json.loads(fn["arguments"])["path"])
            elif fn["name"] == "list_files":
                paths.extend(p for p in text.splitlines() if p.endswith(".py") and not p.endswith("__init__.py"))
            else:
                paths.extend(re.findall(r"^path=([^;\n]+); lines=\d+-\d+;", text, re.M))
                paths.extend(re.findall(r"^([^:\n]+\.py):\d+: ", text, re.M))
        if verified or len(body["tools"]) == 1 or len(self.records) >= 5:
            name = "finish"
            args = {"message": {"files": list(dict.fromkeys(verified))[:5], "entities": [],
                                "answer": "Scripted submission from delivered source reads."}}
        elif not self.records:
            name, args = "locagent_retrieve", {"query": issue_query(messages[1]["content"]), "offset": 0}
        elif paths:
            name, args = "read_file", {"path": paths[0]}
        else:
            name, args = "list_files", {"offset": 0}
        call = tool_call(name, args, f"dry-{len(self.records) + 1}")
        raw = reply({"tool_calls": [call]}, "tool_calls")
        prompt = self.count(body)
        # Scripted completions have no provider receipt. Use a reproducible byte heuristic.
        completion = (len(json.dumps(call).encode()) + 3) // 4
        self.records.append(dict(usage=dict(prompt_tokens=prompt, completion_tokens=completion,
                                            total_tokens=prompt + completion),
                                 elapsed_seconds=perf_counter() - start, settled_nanocny=0))
        return raw


def scripted_small(index):
    """The three frozen cases exercise replacement, bad tool fallback and NO_CALL."""
    def exchange(body):
        context = json.loads(body["messages"][-1]["content"])
        if index % 3 == 2:
            raw = reply({"content": "NO_CALL"}, "stop")
        else:
            name = "search_text" if index % 3 == 0 else "unknown_retriever"
            query = (context["proposed"]["arguments"]["query"] if "proposed" in context
                     else issue_query(context["issue"]))
            args = {"query": query, "offset": 0}
            text = "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"
            raw = reply({"content": text}, "stop")
        raw["model"] = body["model"]
        raw["usage"] = dict(prompt_tokens=(len(json.dumps(body).encode()) + 3) // 4,
                            completion_tokens=(len(raw["choices"][0]["message"]["content"].encode()) + 3) // 4)
        return raw
    return exchange
