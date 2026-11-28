"""Adaptive input policy for new interactive repair sessions."""
import json

from context_budget import Budget, ContextLimit, packed
from diagnostics import DIAGNOSTIC, strings
from progress import FILES

DEFAULT_TOOL_TOKENS = 2048
MIN_TOOL_TOKENS = 64


def session_budget(counter, config):
    args = counter, config["strategy"], config["context_tokens"], config["keep_turns"]
    if "tool_result_tokens" in config:
        return RepairBudget(*args, tool_tokens=config["tool_result_tokens"])
    return Budget(*args)


class RepairBudget(Budget):
    def __init__(self, *args, tool_tokens=DEFAULT_TOOL_TOKENS):
        super().__init__(*args)
        if tool_tokens < MIN_TOOL_TOKENS:
            raise ValueError(f"Tool result token limit must be at least {MIN_TOOL_TOKENS}")
        self.tool_tokens = tool_tokens

    def history_end(self, messages, keep):
        start = super().history_end(messages, keep)
        # A human instruction immediately preceding an assistant belongs to that turn.
        while start > 2 and messages[start-1]["role"] == "user" and messages[start-1].get("name") != "working_memory":
            start -= 1
        return start

    def tool_size(self, content):
        # Use the same tokenizer/template and subtract the empty message framing.
        def size(text):
            return self.count(dict(messages=[dict(role="tool", content=text)], tools=[]))
        return size(content) - size("")

    def bounded_result(self, content, limit, *, edges_only=False):
        """Fit by measured tokens regardless of Unicode, escaped newlines or long lines."""
        if self.tool_size(content) <= limit:
            return content
        try:
            obj = json.loads(content)
        except ValueError:
            obj = None
        # Keep the actual streams and exit code usable by working-memory extraction.
        shell = isinstance(obj, dict) and set(obj) <= {"exit_code", "stdout", "stderr"} and any(
            isinstance(obj.get(k), str) for k in ("stdout", "stderr"))
        fields = {k: v for k, v in obj.items() if isinstance(v, str)} if shell else {
            "text": "\n".join(strings(obj, scalars=True)) if obj is not None else content}
        lines = sum(len(v.splitlines()) for v in fields.values())
        marker = f"[已截断，共 {lines} 行，可用 sed/行号再读]"
        text = "\n".join(fields.values())
        edges = text[:1] + "\n" + marker + "\n" + text[-1:]
        if edges_only:
            return edges
        diagnostics = {k: list(dict.fromkeys(line for line in v.splitlines()
                                             if DIAGNOSTIC.search(line.strip()))) for k, v in fields.items()}

        paths = {k: list(dict.fromkeys(FILES.findall(v)))[-8:] for k, v in fields.items()}

        def excerpt(width, anchor_level):
            result = dict(obj) if shell else {}
            for k, value in fields.items():
                if len(value) <= 2 * width:
                    result[k] = value
                    continue
                parts = [value[:width], marker]
                if anchor_level >= 1:
                    parts.extend(diagnostics[k][-8:])
                if anchor_level == 2:
                    parts.extend(paths[k])
                parts.append(value[-width:] if width else "")
                result[k] = "\n".join(parts)
            return packed(result) if shell else result["text"]

        anchors = next((level for level in (2, 1) if self.tool_size(excerpt(1, level)) <= limit), 0)
        best = excerpt(1, anchors)
        if self.tool_size(best) > limit:
            best = edges
        lo, hi = 2, max(map(len, fields.values()), default=0) // 2
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = excerpt(mid, anchors)
            if self.tool_size(candidate) <= limit:
                best, lo = candidate, mid + 1
            else:
                hi = mid - 1
        return best

    def admit_tool(self, msg, event):
        content = msg["content"]
        clipped = self.bounded_result(content, self.tool_tokens)
        if clipped == content:
            return msg
        new = dict(msg, content=clipped)
        event("tool_admission", action="单条工具上限", tool_call_id=msg["tool_call_id"],
              before_tokens=self.tool_size(content), after_tokens=self.tool_size(clipped),
              original_messages=[msg], replacement_messages=[new], tokenizer=self.count.source)
        return new

    def preview(self, body, event, after_tools=None):
        original = body["messages"]

        def relay(kind, **fields):
            # Emit a single final token_count after all fallback steps.
            if kind == "compression":
                action = ("压缩旧工具输出" if fields["message_types"] == ["tool"] else
                          "写入工作记忆" if hasattr(self.strategy, "working_memory") else "摘要早期轮次")
                event(kind, action=action, **fields)
        relay.capture_changes = getattr(event, "capture_changes", False)
        candidate, count = super().preview(body, relay, after_tools)
        if count > self.tokens and self.strategy:
            candidate, count = self.relax(candidate, count, original, event)
        messages = candidate["messages"]
        note = next((m["content"] for m in messages if m.get("name") == "working_memory"), None)
        event("token_count", input_tokens=count, budget=self.tokens, tokenizer=self.count.source,
              working_memory=note)
        return candidate, count

    def prepare(self, body, event):
        candidate, count = self.preview(body, event)
        if count > self.tokens:
            self.stop(candidate, count, event)
        return candidate, count

    def relax(self, body, count, original, event):
        messages = body["messages"]
        turns = sum(m["role"] == "assistant" for m in original)
        if not turns:
            return body, count

        def replace(start, end, new, action):
            nonlocal count
            proposed = messages[:start] + new + messages[end:]
            after = self.count(dict(body, messages=proposed))
            if after < count:
                details = {"original_messages": messages[start:end], "replacement_messages": new}
                event("compression", action=action, before_tokens=count, after_tokens=after,
                      message_types=sorted({m["role"] for m in messages[start:end]}),
                      tokenizer=self.count.source, **(details if getattr(event, "capture_changes", False) else {}))
                messages[:] = proposed
                count = after

        keep = min(self.keep, turns)
        while count > self.tokens:
            if keep > 1:
                keep -= 1
                event("budget_window", action=f"缩小保护窗口 {keep+1} → {keep}", keep_turns=keep,
                      before_tokens=count, after_tokens=count)
            boundary = self.history_end(original, keep)
            early = original[2:boundary]
            systems = [m for m in early if m["role"] == "system"]
            tail_size = len(original) - boundary
            end = len(messages) - tail_size
            if early and end >= 2:
                if hasattr(self.strategy, "working_memory"):
                    def fits(note):
                        trial = messages[:2] + ([note] if note else []) + systems + messages[end:]
                        return self.count(dict(body, messages=trial)) <= self.tokens
                    summary = self.strategy.working_memory(early, self.count, self.tokens, fits)
                    action = "更新早期工作记忆"
                else:
                    summary = [dict(role="user", content=self.strategy.history(early))]
                    action = "摘要早期轮次"
                replace(2, end, summary + systems, action)
            for i in range(len(messages) - tail_size, len(messages)):
                if count <= self.tokens:
                    break
                msg = messages[i]
                if msg["role"] == "tool":
                    target = max(MIN_TOOL_TOKENS, self.tool_size(msg["content"]) - (count - self.tokens) - 8)
                    clipped = self.bounded_result(msg["content"], target)
                    if clipped != msg["content"]:
                        replace(i, i+1, [dict(msg, content=clipped)], "截断保护轮工具输出")
            if keep == 1:
                if count > self.tokens:
                    # Optional historical memory must never be the reason for stopping.
                    replace(2, len(messages)-tail_size, systems, "淘汰剩余早期记忆")
                # A soft excerpt target must not stop a request that fits with just
                # the original output's edges and its re-read notice.
                start = len(messages) - tail_size
                for offset, msg in enumerate(original[boundary:]):
                    if count <= self.tokens:
                        break
                    if msg["role"] == "tool":
                        minimal = self.bounded_result(msg["content"], 0, edges_only=True)
                        i = start + offset
                        replace(i, i+1, [dict(msg, content=minimal)], "工具输出仅留首尾与重读提示")
                break
        return body, count

    def stop(self, body, count, event):
        # Identify the first message that crosses the budget, including cumulative
        # overflow from several individually small messages and schema-only overflow.
        messages = body["messages"]
        previous = self.count(dict(body, messages=[]))
        culprit = "工具定义和请求封装"
        for i, msg in enumerate(messages):
            if previous > self.tokens:
                break
            total = self.count(dict(body, messages=messages[:i+1]))
            label = msg.get("tool_call_id") or ",".join(c["function"]["name"] for c in msg.get("tool_calls", []))
            culprit = f"消息 {i+1} ({msg['role']} {label})，累计 {previous} → {total} token"
            previous = total
        detail = f"{count} > {self.tokens}；越过上限的是{culprit}"
        event("budget_stop", action=detail, before_tokens=count, after_tokens=count)
        raise ContextLimit(detail)
