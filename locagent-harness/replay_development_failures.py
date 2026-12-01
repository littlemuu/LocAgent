"""Offline turn-level audit of the Dev24 repair and Loc-Bench localization cohorts."""
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import warnings

from repair_guidance import probe_key


MODES = ("repeat_probe", "delayed_edit_test", "over_retrieval", "cwd_scratch")
RETRIEVERS = {"read", "search_code", "localize", "read_file", "list_files",
              "locagent_retrieve", "search_text"}
EXCEPTION = re.compile(
    r"(?m)^\s*(?:E\s+)?((?:[\w.]+\.)?\w+(?:Error|Exception):[ \t]+[^\n]+)")
TEST = re.compile(
    r"(?:^|[;&|\n])\s*(?:[\w./-]*/)?(?:pytest|py\.test|tox|nosetests|runtests\.py)\b"
    r"|(?:^|[;&|\n])\s*(?:[\w./-]*/)?python[\d.]*\s+(?:-m\s+(?:pytest|unittest|tox)\b"
    r"|[\w./-]*(?:runtests|test_[\w-]+)\.py\b)|(?:^|[;&|\n])\s*(?:make\s+(?:test|check)|(?:\./)?bin/test)\b")
CWD_ERROR = re.compile(
    r"getcwd[^\n]*(?:No such file|cannot access)|cannot (?:get|determine|access) "
    r"(?:the )?current (?:working )?directory|\bcd:\s+[^\n]+No such file or directory", re.I)
TEMP_PATH = re.compile(r"(?<![\w/])(/(?:private/)?(?:var/)?tmp/[\w./-]+)")


def runtime_key(command):
    # Parsing historical snippets can emit SyntaxWarning with a source-code excerpt.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        return probe_key(command)


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def read_command(command):
    """Conservative literal shell reads; preserve all quotes, flags and paths in the key."""
    if any(token in command for token in ("\n", ">", "<", ";", "&", "`", "$(", "||")):
        return False
    for part in command.split("|"):
        try:
            words = shlex.split(part)
        except ValueError:
            return False
        if not words:
            return False
        name, *args = words
        if name == "sed":
            if "-n" not in args or not any(re.fullmatch(r"\d+(?:,\d+)?p", a) for a in args):
                return False
            if any(a.startswith(("-i", "--in-place", "-e", "-f")) for a in args):
                return False
        elif name not in ("cat", "grep", "egrep", "rg", "head", "tail", "nl", "wc", "ls"):
            return False
        if any(a.startswith("--pre") for a in args):
            return False
    return bool(command.strip())


def output(call):
    return "\n".join(str(call.result.get(k) or "") for k in ("stdout", "stderr"))


def exceptions(text):
    return {" ".join(x.split()) for x in EXCEPTION.findall(text)}


@dataclass
class Call:
    name: str
    args: dict
    result: dict

    @property
    def command(self):
        raw = self.args.get("command", "") if self.name == "bash" else ""
        # Phase 7 wraps every shell action in a fresh shell rooted at /testbed.
        return re.sub(r"^\s*cd\s+/testbed/?\s*&&\s*", "", raw, count=1)

    def retrieval(self):
        return self.name in RETRIEVERS or (self.name == "bash" and read_command(self.command))

    def key(self):
        if not self.result or "error" in self.result:
            return None
        if self.retrieval():
            return fingerprint([self.name, self.args])
        return runtime_key(self.command) if self.command else None

    def evidence(self):
        if not self.retrieval() or "error" in self.result or self.result.get("exit_code", 0) != 0:
            return None
        if not any(value and str(value).strip() for value in
                   (self.result.get(k) for k in ("stdout", "text", "files", "entities"))):
            return None
        # The measured duration has no bearing on retrieved source or pagination.
        result = {k: v for k, v in self.result.items() if k != "elapsed_seconds"}
        return fingerprint([self.name, self.args, result])


@dataclass
class Turn:
    calls: list = field(default_factory=list)
    changed: bool = False
    edit_test_change: bool = False


def parse_log(path, localization):
    turns = {}
    issue_signatures = set()
    raw = sha256()
    terminal = None
    responses = []
    pending = {}
    with path.open("rb") as stream:
        for line in stream:
            raw.update(line)
            row = json.loads(line)
            kind, step = row["event"], row.get("step")
            if kind in ("result", "end"):
                if terminal is not None:
                    raise ValueError("Duplicate terminal event")
                terminal = row
            if kind == "request" and not localization and step == 1:
                for msg in row["body"]["messages"]:
                    if msg["role"] == "user":
                        issue_signatures |= exceptions(msg["content"])
            if kind == "response":
                responses.append(step)
                if not localization:
                    turns[step] = Turn()
            if kind == "tool" and not localization:
                args = json.loads(row["arguments"])
                result = row["result"] if isinstance(row["result"], dict) else {}
                turns[step].calls.append(Call(row["name"], args, result))
            if kind == "workspace":
                turns[step].changed |= bool(row["changed"])
                turns[step].edit_test_change |= any(
                    kind in ("product", "test") for kind in row["changed"].values())
            if kind == "provider_reply" and localization:
                if step in turns or pending:
                    raise ValueError("Duplicate turn or missing tool result")
                turns[step] = Turn()
                for c in row["body"]["choices"][0]["message"]["tool_calls"]:
                    fn = c["function"]
                    call = Call(fn["name"], json.loads(fn["arguments"]), {})
                    turns[step].calls.append(call)
                    if fn["name"] != "finish":
                        if c["id"] in pending:
                            raise ValueError("Duplicate tool ID")
                        pending[c["id"]] = (step, call)
            if kind == "tool_result" and localization:
                msg = row["message"]
                expected_step, call = pending.pop(msg["tool_call_id"])
                if step != expected_step:
                    raise ValueError("Wrong turn for tool result")
                call.result = json.loads(msg["content"]) if msg["content"] else {}
    if (not terminal or pending or not turns or
            responses != list(range(1, len(turns) + 1)) or sorted(turns) != responses):
        raise ValueError("Incomplete session or turn sequence")
    expected = terminal["steps" if localization else "step"]
    if len(turns) != expected:
        raise ValueError("Terminal turn count mismatch")
    return turns, issue_signatures, terminal, raw.hexdigest()


def cwd_error(call, prior_temp):
    if call.name != "bash" or call.result.get("exit_code") in (None, 0):
        return False
    stderr = call.result.get("stderr", "")
    if CWD_ERROR.search(stderr):
        return True
    return any("No such file" in line and prior_temp.intersection(TEMP_PATH.findall(line))
               for line in stderr.splitlines())


def observed_temp(call):
    # Only successful direct reads/writes attest that the named temporary file existed.
    if call.name != "bash" or call.result.get("exit_code") != 0:
        return set()
    command = call.command.strip()
    match = re.fullmatch(r"(?:cat|touch)\s+(['\"]?)(/(?:private/)?(?:var/)?tmp/[\w./-]+)\1", command)
    return {match[2]} if match else set()


def measure(turns, signatures, gold=None):
    localization = gold is not None
    hits = {m: [] for m in MODES}
    previous, evidence, read_targets, prior_temp = {}, set(), set(), set()
    anchor = None
    gold_read_turn = None
    delay_steps = []
    waiting = False
    delay_opportunities = []
    for step, turn in turns.items():
        if turn.changed:
            previous.clear()
            evidence.clear()
        keys = {key for call in turn.calls if (key := call.key())}
        if not turn.changed and any(step - previous.get(k, -6) < 6 for k in keys):
            hits["repeat_probe"].append(step)
        if not turn.changed:
            previous.update(dict.fromkeys(keys, step))
        retrieved = [call.evidence() for call in turn.calls]
        # Each call in the turn must return an already available successful retrieval.
        anchored = not localization or (gold and gold <= read_targets)
        if (anchored and not turn.changed and retrieved and
                all(item and item in evidence for item in retrieved)):
            hits["over_retrieval"].append(step)
        if not turn.changed:
            evidence.update(item for item in retrieved if item)
        for call, item in zip(turn.calls, retrieved):
            if item and call.name == "read_file":
                read_targets.add(call.args["path"])
        if gold and gold_read_turn is None and gold <= read_targets:
            gold_read_turn = step
        if not localization:
            failed_dir = False
            for call in turn.calls:
                failed_dir |= cwd_error(call, prior_temp)
                prior_temp |= observed_temp(call)
            if failed_dir:
                hits["cwd_scratch"].append(step)
            enters = turn.edit_test_change or any(
                c.name == "edit" or TEST.search(c.command) for c in turn.calls)
            if waiting:
                delay_opportunities.append(step)
                if enters:
                    waiting = False
                elif not keys:
                    delay_steps.clear()
                else:
                    delay_steps.append(step)
                    if len(delay_steps) >= 3:
                        hits["delayed_edit_test"].append(step)
            if anchor is None and any(
                c.command and runtime_key(c.command) and
                (c.result.get("exit_code", 0) != 0 or "Traceback (most recent call last)" in output(c))
                and signatures.intersection(exceptions(output(c))) for c in turn.calls
            ):
                anchor = step
                waiting = not turn.edit_test_change and not any(c.name == "edit" for c in turn.calls)
    observable = dict.fromkeys(MODES, len(turns))
    if localization:
        observable["cwd_scratch"] = None
    observable["delayed_edit_test"] = len(delay_opportunities) if delay_opportunities else None
    return {"turns": len(turns), "reproduction_turn": anchor, "all_gold_read_turn": gold_read_turn, "hit_turns": hits,
            "observable_turns": observable}


def summarize(cases):
    summary = {}
    for mode in MODES:
        eligible = [case for case in cases if case["observable_turns"][mode] is not None]
        summary[mode] = dict(observable_sessions=len(eligible), hit_sessions=sum(
            bool(case["hit_turns"][mode]) for case in eligible),
            observable_turns=sum(case["observable_turns"][mode] for case in eligible),
            hit_turns=sum(len(case["hit_turns"][mode]) for case in eligible))
        if not eligible:
            summary[mode].update(hit_sessions=None, hit_turns=None)
    return summary


def analyze_development(runs: Path):
    """Read only the two named formal cohorts and the independent Loc-Bench localization labels."""
    runs = Path(runs)
    gold_path = runs.parent.parent / "locbench-task-independent-20261118/scoring-only/gold.json"
    gold_bytes = gold_path.read_bytes()
    labels = json.loads(gold_bytes)
    cohorts = {}
    for cohort, subdir, arms, n_tasks in [
        ("dev24", "phase7/dev24-formal-20261124", ("B0", "M", "T"), 24),
        ("locbench", "locbench-memory60-20261127", ("none", "truncate", "memory"), 20),
    ]:
        cases, members, digests = [], {}, set()
        loc = cohort == "locbench"
        for arm in arms:
            root = runs / subdir
            paths = sorted(root.glob(f"*__*/{arm}/session.jsonl" if loc else f"{arm}/*__*/session.jsonl"))
            members[arm] = set()
            for path in paths:
                task = path.parent.parent.name if loc else path.parent.name
                turns, signatures, end, digest = parse_log(path, loc)
                if (end["instance_id"] != task or (loc and end["strategy"] != arm) or
                        digest in digests or task in members[arm]):
                    raise ValueError(f"Duplicate or mismatched development session in {cohort}/{arm}")
                digests.add(digest)
                members[arm].add(task)
                gold = set(labels[task]["files"]) if loc else None
                if loc and not gold:
                    raise ValueError(f"Missing localization target for {task}")
                cases.append(dict(instance=task, arm=arm, sha256=digest,
                                  **measure(turns, signatures, gold)))
        if any(len(group) != n_tasks or group != members[arms[0]] for group in members.values()):
            raise ValueError(f"Incomplete {cohort} arm matrix")
        rules = {
            "repeat_probe": "六轮窗口（含当前轮）；排除空结果和工具拒绝；相同结构化检索名和参数、相同白名单只读 shell，或 repair_guidance.probe_key 保守归一的运行探查再次出现；轮内去重，工作区变更轮重置。",
            "delayed_edit_test": ("定位任务无编辑或测试工具。" if loc else
                "首轮问题与运行探查的异常类型和整条消息匹配且进程失败或有 traceback；自复现后至首次尝试编辑、测试或产品/测试文件改变（含该轮）为分母。连续探查从第三轮起记延迟；未锚定或无后续可观察轮记 NA。"),
            "over_retrieval": (("独立 Loc-Bench gold 的所有路径均已成功 read_file，此后" if loc else
                "同一已观测工作区状态下，") +
                "整轮每个工具均为检索，且成功返回与此前相同的工具、参数和非空完整结果（仅忽略 elapsed_seconds）。以此代理冗余检索；不能证明模型掌握了足够语义证据。"),
            "cwd_scratch": ("定位工具没有 shell/cwd/临时文件接口。" if loc else
                "失败 shell 调用的 stderr 直接报告 cd/getcwd 错误，或先前成功 cat/touch 的绝对临时路径随后报告不存在。错误归因到目录生命周期仍需人工判读。"),
        }
        cohorts[cohort] = dict(fields=("provider_reply/step、tool_result/tool_call_id、result/steps" if loc
            else "request/messages（首轮 issue）、response/step、tool/arguments/result、workspace/changed、end/step"),
            definitions=rules, denominator="同一实例和实验臂为一场；分母为记录的模型响应轮（含 finish）；复现延迟条件分母见定义。NA 表示不适用或无复现后可观测轮。",
            sessions=len(cases), unique_tasks=n_tasks, arms=arms,
                               turns=sum(c["turns"] for c in cases), source=subdir,
                               metrics=summarize(cases), cases=cases)
        if loc:
            cohorts[cohort].update(gold_path="locbench-task-independent-20261118/scoring-only/gold.json",
                                   gold_sha256=sha256(gold_bytes).hexdigest())
    return cohorts
