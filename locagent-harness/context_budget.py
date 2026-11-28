"""Count the outgoing chat, then compact whole historical tool-call groups."""
import json
import re

from context import WINDOW
from diagnostics import DIAGNOSTIC, strings
from working_memory import compact_history


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Counter:
    def __init__(self, model, tokenizer=None):
        self.model = model
        # Use locally provisioned model assets. Never download model code.
        try:
            from transformers import AutoTokenizer
            native = AutoTokenizer.from_pretrained(tokenizer or model, local_files_only=True,
                                                   trust_remote_code=False)
            if native.chat_template and "tools" in native.get_chat_template(tools=[{}]):
                self.native = native
                self.source = f"model_chat_template:{tokenizer or model}"
                return
        except (ImportError, ValueError, OSError):
            pass
        self._fallback(model)

    def _fallback(self, model):
        import tiktoken
        self.native = None
        try:
            self.encoding = tiktoken.encoding_for_model(model)
        except KeyError:
            self.encoding = tiktoken.get_encoding("cl100k_base")
        self.source = f"approx:tiktoken:{self.encoding.name}"

    def __call__(self, body):
        if self.native is not None:
            from jinja2 import TemplateError
            try:
                messages = []
                for message in body["messages"]:
                    if message.get("tool_calls"):
                        calls = []
                        for call in message["tool_calls"]:
                            fn = dict(call["function"])
                            if isinstance(fn["arguments"], str):
                                fn["arguments"] = json.loads(fn["arguments"])
                            calls.append(dict(call, function=fn))
                        message = dict(message, tool_calls=calls)
                    messages.append(message)
                ids = self.native.apply_chat_template(messages, tools=body["tools"],
                                                      add_generation_prompt=True, tokenize=True,
                                                      return_dict=False)
                return len(ids)
            except (TemplateError, ValueError, TypeError, KeyError):
                self._fallback(self.model)
        return len(self.encoding.encode_ordinary(packed([body["messages"], body["tools"]])))


KEY = re.compile(r'error|fail|exception|traceback|assert|warning|\b(?:def|class)\s|\.py:\d', re.I)


def excerpt(text, size):
    # Tool messages often contain JSON-escaped multiline stdout.
    lines = text.replace("\\n", "\n").splitlines()
    keys = [line.strip()[:140] for line in lines if KEY.search(line)][:3]
    return "\n".join([text[:size], "[truncated]", *keys, text[-size:]])


class Truncate:
    def tool(self, content):
        return excerpt(content, 256)

    def history(self, messages):
        return "[Earlier turns truncated]\n" + excerpt(packed(messages), 160)


class Summarize:
    """Local extractive summary. No extra model request or accounting ambiguity."""
    def tool(self, content):
        return "[Extractive tool summary]\n" + excerpt(content, 100)

    def history(self, messages):
        facts = []
        for msg in messages:
            for call in msg.get("tool_calls", []):
                fn = call["function"]
                facts.append(fn["name"] + " " + fn["arguments"][:100])
            if msg.get("content"):
                lines = msg["content"].replace("\\n", "\n").splitlines()
                facts.append(next((line for line in lines if KEY.search(line)), lines[0])[:140])
        return "[Earlier turns summarized]\n" + "\n".join(facts[:3] + facts[3:][-4:])


class Diagnostic(Truncate):
    """Protect diagnostic lines, even when the surrounding excerpt is clipped."""
    line_limit = 32

    def tool(self, content):
        lines = []
        diagnostics = []
        exceptions = set()
        last_stack = []
        for part in strings(content, scalars=True):
            in_stack = False
            for line in part.splitlines():
                index = len(lines)
                lines.append(line)
                match = DIAGNOSTIC.search(line.strip())
                if match and match.lastgroup == "trace":
                    last_stack = []
                    in_stack = True
                if in_stack:
                    # Python prints indented frames, source and caret lines, then
                    # an unindented exception header. Never cross a JSON field.
                    if match or line[:1].isspace() or not line or line.startswith("[Previous line repeated"):
                        last_stack.append(index)
                    elif re.fullmatch(r"[\w.]+(?::.*)?", line):
                        exceptions.add(index)
                        last_stack.append(index)
                        in_stack = False
                    else:
                        in_stack = False
                if match and match.lastgroup == "exception":
                    exceptions.add(index)
                    in_stack = False
                if match or (last_stack and last_stack[-1] == index):
                    diagnostics.append(index)

        if not diagnostics:
            return super().tool(content)
        protected = set(last_stack) | exceptions
        for i in reversed(diagnostics):
            if len(protected) >= self.line_limit:
                break
            protected.add(i)

        diagnostic_set = set(diagnostics)
        rest = "\n".join(line for i, line in enumerate(lines) if i not in diagnostic_set)
        excerpted = super().tool(rest) if len(rest) > 512 else rest
        preserved = "\n".join(lines[i] for i in sorted(protected))
        return excerpted + "\n[diagnostics]\n" + preserved


class Memory(Diagnostic):
    working_memory = staticmethod(compact_history)


STRATEGIES = {"truncate": Truncate, "summarize": Summarize, "diagnostic": Diagnostic, "memory": Memory}


class ContextLimit(ValueError):
    pass


class Budget:
    def __init__(self, counter, strategy="truncate", tokens=WINDOW * 3 // 4, keep=3):
        if not 0 < tokens <= WINDOW or keep < 1:
            raise ValueError("Expected positive context budget and keep-turns")
        self.count, self.tokens, self.keep = counter, tokens, keep
        self.strategy = None if strategy == "none" else STRATEGIES[strategy]()

    def history_end(self, messages, keep):
        turns = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
        return turns[-keep] if len(turns) >= keep else 0

    def preview(self, body, event, after_tools=None):
        """Return the candidate input, including candidates that cannot fit."""
        original = body["messages"]
        messages = list(original)
        body = dict(body, messages=messages)
        count = self.count(body)
        if self.strategy and count > self.tokens:
            end = self.history_end(messages, self.keep)
            def replace(start, stop, replacement):
                nonlocal count
                old = messages[start:stop]
                messages[start:stop] = replacement
                after = self.count(body)
                if after >= count:
                    messages[start:start + len(replacement)] = old
                    return
                detail = {"original_messages": old, "replacement_messages": replacement} if getattr(
                    event, "capture_changes", False) else {}
                event("compression", before_tokens=count, after_tokens=after, **detail,
                      message_types=sorted({m["role"] for m in old}),
                      tokenizer=self.count.source)
                count = after

            for i in range(2, end):
                msg = messages[i]
                if msg["role"] == "tool":
                    replace(i, i+1, [dict(msg, content=self.strategy.tool(msg["content"]))])
                if count <= self.tokens:
                    break
            if after_tools is not None:
                after_tools(dict(body, messages=list(messages)))
            if count > self.tokens and end > 2 and hasattr(self.strategy, "working_memory"):
                systems = [m for m in original[2:end] if m["role"] == "system"]
                tail = systems + messages[end:]
                def fits(note):
                    return self.count(dict(body, messages=messages[:2] + ([note] if note else []) + tail)) <= self.tokens
                notes = self.strategy.working_memory(original[2:end], self.count, self.tokens, fits)
                replace(2, end, notes + systems)
            elif count > self.tokens and end > 2:
                # Protect any additional system instructions as well as the initial task.
                start = end
                for i in reversed(range(2, end)):
                    if messages[i]["role"] == "system":
                        start = i
                    elif i == 2 or messages[i-1]["role"] == "system":
                        group = messages[i:start]
                        replace(i, start, [dict(role="user", content=self.strategy.history(group))])
                        if count <= self.tokens:
                            break
        snapshot = {}
        if getattr(event, "capture_changes", False):
            snapshot["working_memory"] = next((m["content"] for m in messages if m.get("name") == "working_memory"), None)
        event("token_count", input_tokens=count, budget=self.tokens, tokenizer=self.count.source, **snapshot)
        return body, count

    def prepare(self, body, event):
        body, count = self.preview(body, event)
        if self.strategy and count > self.tokens:
            raise ContextLimit("Protected context exceeds token budget")
        return body, count
