"""Paired read-only localization with per-request context control."""
from dataclasses import asdict
import json
from time import monotonic

from bindings import CONFIG, HOME
from experiments.sdk_finish_selfcheck_v7.finish_policy import SELF_CHECK_INSTRUCTION, validate_finish
from locagent_e2e.locator_policy import SDK_SYSTEM
from readonly_agent.control import budget_notice
from readonly_agent.core import BASE, RETRIEVE, FileTools, Limits, encoded
from readonly_agent.deepseek_wire import finish_message_schema, strict_json, structured_finish
from retriever_router import SEARCH, SearchDispatch, visible_paths
from session_store import safe


LIMITS = Limits(max_requests=12, max_output_tokens=2048, page_bytes=4096,
                source_bytes=96 * 1024, max_tool_calls=64)
INPUT = 8192
ARMS = ("none", "truncate", "memory")
TOKENIZER = HOME / "runs/tokenizer-flash-1017"


class FlashCounter:
    source = "deepseek-ai/DeepSeek-V4.1-Flash-1017@08c8657; chat template"
    def __init__(self, directory=TOKENIZER):
        from jinja2.sandbox import ImmutableSandboxedEnvironment
        from tokenizers import Tokenizer
        from phase6_repair import verified_bytes
        vocab = verified_bytes(directory / "tokenizer.json", "c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b")
        template = verified_bytes(directory / "chat_template.jinja", "95b7033a693b321ceaefb6f89ad07d1e0cf2b095305711f934a4ac649456739d")
        self.tokenizer = Tokenizer.from_buffer(vocab)
        env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.loopcontrols"])
        env.filters["tojson"] = lambda x: json.dumps(x, ensure_ascii=False)
        self.template = env.from_string(template.decode())

    def __call__(self, body):
        messages = []
        for msg in body["messages"]:
            if msg.get("tool_calls"):
                calls = []
                for c in msg["tool_calls"]:
                    fn = c["function"]
                    calls.append(dict(c, function=dict(fn, arguments=json.loads(fn["arguments"]))))
                msg = dict(msg, tool_calls=calls)
            messages.append(msg)
        prompt = self.template.render(messages=messages, tools=body["tools"], thinking_mode="chat",
                                      add_generation_prompt=True)
        count = len(self.tokenizer.encode(prompt, add_special_tokens=False).ids)
        # The API may add framing (up to 9 tokens in 309 previous Loc-Bench requests).
        # Standalone working-memory measurements have no tool schema or server framing.
        return count + (64 + 2 * len(messages) if body["tools"] else 0)


def schemas():
    entries = [dict(name=t["name"], description=t["description"], parameters=t["input_schema"])
               for t in BASE + [RETRIEVE]]
    entries.append(dict(name="finish", description="Submit the ranked localization result.",
                        parameters=dict(type="object", properties={"message": finish_message_schema()},
                                        required=["message"], additionalProperties=False)))
    return [dict(type="function", function=entry) for entry in entries]


def blind_opening(issue, router, tools, limits, secrets, event):
    """One independent lookup before the first main-model request."""
    selected, decision = router.choose_opening(issue)
    name = query = None
    paths, messages = [], []
    calls = used = 0
    if selected is not None:
        name, args = selected
        query = safe(args["query"], secrets)
        capacity = min(limits.page_bytes, limits.source_bytes)
        calls = 1
        try:
            result = safe(tools.respond(name, args, capacity), secrets)
        except (ValueError, KeyError, TypeError):
            result = None
        if result is None or "error" in result or len(encoded(result)) > capacity:
            decision.decision, decision.fallback_reason = "fallback", "tool_error"
        else:
            data = encoded(result)
            used = len(data)
            paths = safe(visible_paths(name, args, result, tools), secrets)
            fn = dict(name=name, arguments=json.dumps(safe(args, secrets), ensure_ascii=False))
            call = dict(id="blind_opening_0", type="function", function=fn)
            messages = [dict(role="assistant", content=None, tool_calls=[call]),
                        dict(role="tool", tool_call_id=call["id"], content=data.decode())]
        event("tool_attempt", name=name, arguments=safe(args, secrets), invalid=not messages,
              delivered=bool(messages), paths=paths)
    event("blind_opening", name=name, query=query, paths=paths, **asdict(decision))
    return messages, calls, used


def run_case(issue, snapshot, retriever, wire, budget, limits=LIMITS, *, continuation=None,
             project_memory="", router=None, observe_retrieval=False, blind_router=None):
    if blind_router is not None and router is not None:
        raise ValueError("select_one_retrieval_mode")
    tools = FileTools(snapshot, retriever)
    dispatch = SearchDispatch(tools, router)
    offered = schemas()
    history = [dict(role="system", content=SDK_SYSTEM + "\n" + SELF_CHECK_INSTRUCTION +
                         "\nLimit the answer to file localization and concise evidence for the ranking."),
               dict(role="user", content=issue)]
    if project_memory:
        history[0]["content"] += "\n\n" + project_memory
    used = calls = memory_rounds = 0
    compressed, call_ids = set(), set()
    state = continuation.state if continuation else None
    start = state["step"] if state else 1
    if state:
        dispatch.empty_streak = state.get("router_empty_streak", 0)
        history = state["messages"]
        calls, used, memory_rounds = state["calls"], state["used"], state["memory_rounds"]
        compressed, call_ids = set(state["compressed"]), set(state["call_ids"])
        reader = tools.line_reader
        reader.nonce = state["reader_nonce"]
        reader.issued = {cursor: (tuple(binding), position)
                         for cursor, (binding, position) in state["issued"].items()}

    def event(kind, **fields):
        wire.log.append(dict(event=kind, step=step, **fields))
        if kind == "compression":
            compressed.add(step)

    event.capture_changes = continuation is not None
    interaction = getattr(wire.log, "interaction", None)
    if blind_router is not None and not state:
        step = 0
        opening, calls, used = blind_opening(issue, blind_router, tools, limits, wire.log.secrets, event)
        if opening:
            history.extend(opening)
            call_ids.add(opening[0]["tool_calls"][0]["id"])
    files = []
    for step in range(start, limits.max_requests + 1):
        if interaction and not (state and step == start):
            interaction.begin_round(history, step)
        closing = step == limits.max_requests or calls >= limits.max_tool_calls or limits.source_bytes-used < 64
        notice = budget_notice(turn=step, maximum=limits.max_requests, tool_calls_left=limits.max_tool_calls-calls,
                               source_bytes_left=limits.source_bytes-used, closing=closing)
        active = offered[-1:] if closing else offered
        body = dict(model=CONFIG["model"], temperature=CONFIG["temperature"], thinking=CONFIG["thinking"],
                    tools=active, messages=history + [dict(role="user", content=notice)], stream=False,
                    tool_choice={"type":"function","function":{"name":"finish"}} if closing else "auto",
                    max_tokens=limits.max_output_tokens)
        if state and step == start:
            request, size = state["prepared_request"], state["input_tokens"]
        else:
            request, size = budget.preview(body, event)
        if size > budget.tokens:
            status = "context_limit"
            break
        if continuation and not (state and step == start):
            request = safe(request, wire.log.secrets)
            continuation.save(step, messages=history, prepared_request=request, input_tokens=size,
                              calls=calls, used=used, memory_rounds=memory_rounds,
                              compressed=sorted(compressed), call_ids=sorted(call_ids),
                              reader_nonce=tools.line_reader.nonce, issued=tools.line_reader.issued,
                              **({"router_empty_streak": dispatch.empty_streak} if router is not None else {}))
        has_memory = any(m.get("name") == "working_memory" for m in request["messages"])
        memory_rounds += has_memory
        if not (continuation and wire.pending):
            event("request", body=request)
        if observe_retrieval:
            start_time = monotonic()
        raw = wire.exchange(request)
        receipt = wire.records[-1]
        event("response", usage=receipt["usage"], settled_nanocny=receipt["settled_nanocny"],
              **({"latency_ms": (monotonic() - start_time) * 1000} if observe_retrieval else {}))
        if receipt["usage"]["prompt_tokens"] > budget.tokens:
            raise ValueError("provider_input_exceeds_hard_limit")
        if continuation:
            continuation.after_response(step, has_memory and step in compressed, receipt)
        choices = raw["choices"]
        if len(choices) != 1 or choices[0]["finish_reason"] != "tool_calls":
            raise ValueError("unexpected_paid_response")
        response = choices[0]["message"]
        batch = response["tool_calls"]
        if not 1 <= len(batch) <= 16 or response["role"] != "assistant":
            raise ValueError("invalid_paid_tool_calls")
        executed_batch = list(batch) if router is not None else batch
        history.append(dict(role="assistant", content=response.get("content"), tool_calls=executed_batch))
        names = {entry["function"]["name"] for entry in active}
        for index, call in enumerate(batch):
            fn = call["function"]
            name, args = fn["name"], strict_json(fn["arguments"])
            if name not in names or not call["id"] or call["id"] in call_ids or not isinstance(args, dict):
                raise ValueError("invalid_paid_tool_call")
            call_ids.add(call["id"])
            if observe_retrieval and step == 1 and name in SEARCH:
                query = args.get("query")
                event("main_opening_search", name=name, query=safe(query, wire.log.secrets)
                      if isinstance(query, str) else None)
            if interaction:
                event("tool_start", name=name, arguments=args)
            if name == "finish":
                if len(batch) != 1:
                    raise ValueError("mixed_finish")
                files = validate_finish(structured_finish(args["message"]), snapshot)["files"]
                status = "completed"
                break
            capacity = min(limits.page_bytes, limits.source_bytes-used)
            result, attempts = None, []
            if calls < limits.max_tool_calls and capacity >= 64:
                outcome = dispatch.execute(issue, name, args, capacity, limits.max_tool_calls - calls)
                attempts = outcome.attempts
                calls += len(attempts)
                result = outcome.result
                if outcome.decision is not None:
                    event("router_decision", proposed_tool=name,
                          executed_tool=outcome.name if attempts else None,
                          arguments_changed=bool(attempts) and outcome.args != args,
                          **asdict(outcome.decision))
                if outcome.name != name or outcome.args != args:
                    # Correlate the result/next_offset with the call actually executed.
                    # Keep the provider's original receipt unmodified.
                    name, args = outcome.name, outcome.args
                    executed_batch[index] = dict(call, function=dict(fn, name=name, arguments=json.dumps(args)))
            if result is None:
                result = {"error": "investigation_closed"}
            if interaction and name == "locagent_retrieve" and "text" in result:
                interaction.candidates(retriever, args["query"], result)
            result = safe(result, wire.log.secrets)
            data = encoded(result)
            if len(data) > capacity:
                # No evidence bytes remain even for an error envelope.
                data = b""
            if observe_retrieval:
                for j, (tool, arguments, invalid) in enumerate(attempts):
                    delivered = bool(data) and j == len(attempts) - 1
                    paths = visible_paths(tool, arguments, result, tools) if delivered else []
                    event("tool_attempt", name=tool, arguments=safe(arguments, wire.log.secrets),
                          invalid=invalid, delivered=delivered, paths=safe(paths, wire.log.secrets))
            used += len(data)
            msg = dict(role="tool", tool_call_id=call["id"], content=data.decode())
            event("tool_result", message=msg, bytes=len(data), cumulative_bytes=used,
                  **({"name": name} if interaction else {}))
            history.append(msg)
        else:
            continue
        break
    return dict(status=status, files=files, steps=len(wire.records),
                tokens=sum(r["usage"]["total_tokens"] for r in wire.records),
                settled_nanocny=sum(r["settled_nanocny"] for r in wire.records),
                compression_rounds=len(compressed), working_memory_rounds=memory_rounds, evidence_bytes=used)
