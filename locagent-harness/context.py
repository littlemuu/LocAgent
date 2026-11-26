"""Per-session context. The transcript and archived tool results stay on disk."""
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
import json
import re

from bindings import CONFIG
from locagent_e2e.common import encoded

WINDOW = 1_048_576  # frozen readonly_agent/deepseek_wire.py:CONTEXT
SUMMARY_FIELDS = ("goal", "changed_files", "verified_facts", "failed_attempts", "next_step")
TOOL_RESULT_LIMIT = 5120


@dataclass(frozen=True)
class Options:
    arm: str = "locagent"
    clip_tool_results: bool = False
    compact: bool = False
    repo_instructions: bool = False
    compact_threshold: int = int(WINDOW * .6)
    keep_turns: int = 3
    phase1_smoke: bool = False

    no_progress_guard: bool = False
    guard_threshold: int | None = None
    prelocalize: bool = False
    truncation_recovery: bool = False
    clip_immediately: bool = False
    memory_interval: int | None = None
    memory_stall_threshold: int | None = None

    def __post_init__(self):
        if self.clip_immediately and not self.clip_tool_results:
            raise ValueError("Immediate clipping requires tool result clipping")
        if (self.memory_interval is None) != (self.memory_stall_threshold is None):
            raise ValueError("Memory requires both refresh and stall intervals")
        if self.memory_interval is not None and min(self.memory_interval, self.memory_stall_threshold) < 1:
            raise ValueError("Memory intervals must be positive")
        if self.guard_threshold is not None and not self.no_progress_guard:
            raise ValueError("--guard-threshold requires --no-progress-guard")
        if self.no_progress_guard and (self.guard_threshold is None or self.guard_threshold < 1):
            raise ValueError("Specify a positive --guard-threshold with --no-progress-guard")
        if self.prelocalize and self.arm != "locagent":
            raise ValueError("Prelocalization requires the frozen BM25 arm")
        if self.phase1_smoke and (self.no_progress_guard or self.prelocalize or self.truncation_recovery):
            raise ValueError("Phase 1 smoke requires original behaviour")
        if self.arm not in ("locagent", "no-locagent") or self.keep_turns < 1 or self.compact_threshold < 1:
            raise ValueError("Invalid session options")
        if self.phase1_smoke and (self.arm != "locagent" or self.clip_tool_results or self.compact
                                  or self.repo_instructions or self.memory_interval is not None):
            raise ValueError("Phase 1 smoke requires the original arm with all switches off")

    def config(self):
        mode = "bm25" if self.arm == "locagent" else "none"
        values = asdict(self)
        if not self.clip_immediately:
            del values["clip_immediately"]
        if self.memory_interval is None:
            del values["memory_interval"], values["memory_stall_threshold"]
        if not any((self.no_progress_guard, self.prelocalize, self.truncation_recovery, self.guard_threshold)):
            for key in ("no_progress_guard", "prelocalize", "truncation_recovery", "guard_threshold"):
                del values[key]  # Preserve existing configuration hashes for old sessions.
        return dict(values, retrieval_mode="phase1-auto" if self.phase1_smoke else mode,
                    window_tokens=WINDOW, loop_health=self.no_progress_guard)


def estimate(body):
    # Deliberately labelled heuristic. Count wire UTF-8 bytes, including tool schema.
    return (len(encoded(body)) + 2) // 3


def repo_note(box):
    result = box.exec_raw(["git", "ls-tree", "--name-only", "HEAD"])
    if result.returncode:
        raise RuntimeError("Could not list the task repository")
    names = result.stdout.decode(errors="replace").splitlines()
    return "Repository top-level entries (base revision): " + json.dumps(names[:50], ensure_ascii=False)[:2800]


class Context:
    def __init__(self, root, options):
        self.options = options
        self.archive = Path(root) / "archive"
        self.refs = {}
        self.clipped = set()
        self.compactions = 0

    def record(self, content):
        if not self.options.clip_tool_results or len(content) <= TOOL_RESULT_LIMIT:
            return None
        key = sha256(content.encode()).hexdigest()
        self.archive.mkdir(exist_ok=True)
        path = self.archive / key
        if not path.exists():
            path.write_text(content, encoding="utf8")
        return key

    def read_archive(self, id, offset=0):
        if not re.fullmatch("[0-9a-f]{64}", id) or type(offset) is not int or offset < 0:
            raise ValueError("Invalid archive id or character offset")
        with (self.archive / id).open(encoding="utf8") as stream:
            # Character offsets may differ from UTF-8 byte offsets.
            data = stream.read()
        end = min(offset + 4096, len(data))
        return dict(id=id, text=data[offset:end], total_chars=len(data),
                    truncated=end < len(data), next_offset=end if end < len(data) else None)

    def clip_result(self, content):
        if not self.options.clip_immediately or len(content) <= TOOL_RESULT_LIMIT:
            return content
        head = 4096

        def marker(omitted):
            return f"\n[tool output clipped: original {len(content)} chars; omitted {omitted} chars]\n"

        tail = TOOL_RESULT_LIMIT - head - len(marker(len(content)))
        return content[:head] + marker(len(content) - head - tail) + content[-tail:]

    def clip_old(self, messages):
        if not self.options.clip_tool_results or self.options.clip_immediately:
            return
        turns = [i for i, m in enumerate(messages) if m["role"] == "assistant"]
        if not turns:
            return
        for m in messages[:turns[-1]]:
            ref = self.refs.get(id(m))
            if not ref or id(m) in self.clipped:
                continue
            data = (self.archive / ref).read_text(encoding="utf8")
            m["content"] = data[:4096] + f"\n[clipped; read_archive id={ref}]\n" + data[-1024:]
            self.clipped.add(id(m))

    def summary_plan(self, body, prefix_size):
        if not self.options.compact:
            return None
        if estimate(body) <= self.options.compact_threshold and len(encoded(body)) <= CONFIG["max_serialized_request_bytes"]:
            return None
        messages = body["messages"]
        starts = [i for i, msg in enumerate(messages) if msg["role"] == "assistant"]
        if len(starts) <= self.options.keep_turns:
            return None
        cut = starts[-self.options.keep_turns]
        instruction = ("Summarize the earlier repair history using only evidence in it. "
                       "Return a JSON object with fields " + ", ".join(SUMMARY_FIELDS) +
                       ". Use empty lists for unknown facts. Preserve archive IDs when relevant.")
        # Summarize whole old turns; the summarizer receives text, never unmatched tool calls.
        request = {k: v for k, v in body.items() if k not in ("tools", "tool_choice", "messages")}
        request["response_format"] = {"type": "json_object"}
        for end in reversed([i for i in starts if starts[0] < i <= cut]):
            history = json.dumps(messages[prefix_size:end], ensure_ascii=False)
            request["messages"] = [{"role": "system", "content": instruction},
                                   {"role": "user", "content": messages[1]["content"] + "\n" + history}]
            if len(encoded(request)) <= CONFIG["max_serialized_request_bytes"]:
                return end, request
        raise ValueError("One old turn exceeds the compaction request wire limit")

    def install(self, raw, messages, prefix_size, end):
        choice, = raw["choices"]
        if choice["finish_reason"] != "stop":
            raise ValueError("Incomplete context summary")
        summary = json.loads(choice["message"]["content"])
        if not isinstance(summary, dict) or not set(SUMMARY_FIELDS) <= summary.keys():
            raise ValueError("Incomplete context summary fields")
        for m in messages[prefix_size:end]:
            self.refs.pop(id(m), None)
            self.clipped.discard(id(m))
        messages[prefix_size:end] = [{"role": "user", "content": "Earlier history summary: " + json.dumps(summary, ensure_ascii=False)}]
        self.compactions += 1
