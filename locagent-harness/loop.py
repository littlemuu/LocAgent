from hashlib import sha256
import json
from pathlib import Path
from time import monotonic
from progress import Signals, Guard, OpenObserver
from scope import file_kind
from context import Options, Context, estimate, repo_note
from locagent_e2e.ledger import BudgetStop
from datetime import datetime, timezone
from bindings import CONFIG
from locagent_e2e.completion import terminal_text

SYSTEM = ("Repair the reported issue in /testbed. Inspect, edit and verify the working tree. "
          "Retrieval tools inspect the immutable base revision. Call finish(message) when done.")
UNKNOWN = "【待确认】"


def schema(name, description, **fields):
    properties = {key: {"type": kind.rstrip("?")} for key, kind in fields.items()}
    required = [key for key, kind in fields.items() if not kind.endswith("?")]
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}}}


TOOLS = [
    schema("bash", "Run a command in the task container.", command="string"),
    schema("read", "Read numbered lines, inclusive and one-based.", path="string", start="integer?", end="integer?"),
    schema("edit", "Replace exactly one occurrence in a workspace file.", path="string", old="string", new="string"),
    schema("localize", "Rank base files and symbols for an issue.", issue="string"),
    schema("search_code", "Search base code. Result reports the retrieval backend.", query="string", k="integer?"),
    schema("get_symbol", "Look up a qualified symbol or path:symbol.", name_or_path="string"),
    schema("finish", "End this coding session.", message="string"),
]


class Tools:
    def __init__(self, box, locator=None):
        self.box = box
        self.locator = locator
        self.functions = {"bash": box.execute, "read": self.read, "edit": self.edit}
        if locator is not None:
            self.functions.update(localize=locator.localize, search_code=locator.search_code, get_symbol=locator.get_symbol)

    def read(self, path, start=1, end=None):
        if type(start) is not int or start < 1 or (end is not None and (type(end) is not int or end < start)):
            raise ValueError("Invalid line range")
        result = self.box.file("view", path)
        if result["exit_code"] == 0:
            result["stdout"] = "".join(result["stdout"].splitlines(True)[start-1:end])
        return result

    def edit(self, path, old, new):
        return self.box.file("replace", path, old=old, new=new)


def run(task, transport, tools, budget, log, options=Options(), *, observe_edits=False,
        observe_progress=False, observe_repeats=False, context_budget=None, continuation=None,
        system=SYSTEM, guidance=None, workspace_digest=None):
    if guidance:
        from repair_guidance import SCRATCH_NOTE, LEGACY_SCRATCH_NOTE, countdown, probe_key, STALL
        system = SCRATCH_NOTE + "\n" + system
        if workspace_digest is None:
            from repair_memory import diff_fingerprint
            workspace_digest = lambda: diff_fingerprint(tools.box)
    identifier = task["instance_id"]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": task["problem_statement"]}]
    first_edit_seen = False
    ctx = Context(Path(log.name).parent, options)
    functions = dict(tools.functions)
    memory = repeats = note = None
    if options.arm == "no-locagent":
        functions = {k: v for k, v in functions.items() if k in ("bash", "read", "edit")}
    schemas = [s for s in TOOLS if s["function"]["name"] in functions or s["function"]["name"] == "finish"]
    if options.clip_tool_results and not options.clip_immediately:
        functions["read_archive"] = ctx.read_archive
        schemas.append(schema("read_archive", "Read up to 4096 archived characters; continue at next_offset.",
                              id="string", offset="integer?"))
    if options.memory_interval is not None:
        from repair_memory import INSTRUCTION, NOTE_SCHEMA, RepairMemory
        memory = RepairMemory(options.memory_interval, options.memory_stall_threshold)
        messages[0]["content"] += INSTRUCTION
        functions["update_repair_notes"] = memory.update
        schemas.append(NOTE_SCHEMA)
    step = 0
    total_clips = 0
    signals = Signals() if observe_progress or options.no_progress_guard or memory else None
    guard = Guard(options.guard_threshold) if options.no_progress_guard else None
    observer = OpenObserver(tools.box) if observe_progress else None
    previous_state = {}
    recovery_used = recovery_pending = False
    account = getattr(transport, "context", None)

    def event(kind, **values):
        row = dict(time=datetime.now(timezone.utc).isoformat(), instance_id=identifier,
                   step=step, event=kind, **values)
        log.write(json.dumps(row, ensure_ascii=False) + "\n")
        log.flush()

    event.capture_changes = continuation is not None

    def fingerprint():
        try:
            return diff_fingerprint(tools.box)
        except Exception as error:
            event("diff_observation_error", error_type=type(error).__name__)
            return None

    try:
        if observe_repeats or memory:
            from repair_memory import CommandRepeats, diff_fingerprint
            repeats = CommandRepeats(fingerprint())
        config = options.config()
        if observe_progress:
            config.update(prelocalize=options.prelocalize, no_progress_guard=options.no_progress_guard,
                          guard_threshold=options.guard_threshold, truncation_recovery=options.truncation_recovery)
        event("config", **config, budget_remaining=budget)
        if options.repo_instructions:
            note = repo_note(tools.box)
            messages.append({"role": "user", "content": note})
            event("repository", note=note)
        if options.prelocalize:
            started = monotonic()
            candidates = tools.locator.localize(task["problem_statement"], opening=True)
            content = "Base revision locations: " + json.dumps(candidates, ensure_ascii=False)
            messages.append({"role": "user", "content": content})
            event("prelocalize", candidates=candidates, seconds=monotonic()-started,
                  estimated_tokens=estimate(messages[-1]), token_source="estimate:utf8_bytes/3")
        if signals:
            listed = tools.box.exec_raw(["git", "ls-tree", "-rz", "--name-only", "HEAD"])
            listed.check_returncode()
            tracked = set(listed.stdout.decode().split("\0"))
        prefix_size = len(messages)
        if continuation and continuation.state:
            step = continuation.state["step"]
            messages = continuation.state["messages"]

        def remind(kind, text, **details):
            messages.append(dict(role="user", content=text))
            event(kind, target_step=step + 1, content=text, **details)

        def current_digest():
            try:
                return workspace_digest()
            except Exception as error:
                event("diff_observation_error", error_type=type(error).__name__)
                return None

        def remaining_hint():
            if budget - step == 5:
                empty = None if guidance.digest is None else guidance.digest == sha256(b"").hexdigest()
                remind("repair_countdown", countdown(empty), diff_empty=empty)

        if guidance and not step:
            guidance.digest = current_digest()
            remaining_hint()
        interaction = getattr(log, "interaction", None)
        while step < budget:
            # Preserve the recorded input while consuming an already-paid pending reply.
            # The first fresh request after a legacy checkpoint describes the restored shell.
            if (guidance and not getattr(transport, "pending", None)
                    and messages[0]["content"].startswith(LEGACY_SCRATCH_NOTE + "\n")):
                updated = SCRATCH_NOTE + messages[0]["content"][len(LEGACY_SCRATCH_NOTE):]
                messages[0] = dict(messages[0], content=updated)
            if interaction:
                interaction.begin_round(messages, step + 1, replaying=bool(getattr(transport, "pending", None)))
            previously_clipped = len(ctx.clipped)
            ctx.clip_old(messages)
            total_clips += len(ctx.clipped) - previously_clipped
            current = messages if note is None else [*messages, {"role": "user", "content": note}]
            body = dict(messages=current, tools=schemas, model=CONFIG["model"], temperature=CONFIG["temperature"],
                        thinking=CONFIG["thinking"], stream=False, max_tokens=CONFIG["coding"]["max_output_tokens"],
                        tool_choice="auto")
            plan = None if recovery_pending else ctx.summary_plan(body, prefix_size)
            kind = "recovery" if recovery_pending else ("compact" if plan else "coding")
            recovery_pending = False
            if plan:
                end, body = plan
            step += 1
            if account is not None:
                transport.context = account + ":" + kind
            if context_budget:
                body, predicted = context_budget.prepare(body, event)
            else:
                predicted = estimate(body)
            event("request", request_kind=kind, body=body, input_estimate=predicted,
                  clips=total_clips, compactions=ctx.compactions)
            raw = transport.exchange(body)
            receipts = getattr(transport, "records", [])
            settled = receipts[-1].get("settled_nanocny") if receipts else None
            usage = raw.get("usage") or {}
            measured = isinstance(usage.get("prompt_tokens"), int)
            event("response", request_kind=kind, body=raw, usage=usage or UNKNOWN, cost=raw.get("cost", UNKNOWN),
                  settled_nanocny=settled,
                  input_tokens=usage["prompt_tokens"] if measured else predicted,
                  token_source="api" if measured else (context_budget.count.source if context_budget else "estimate:utf8_bytes/3"))
            if plan:
                ctx.install(raw, messages, prefix_size, end)
                event("compacted", count=ctx.compactions)
                if guidance:
                    guidance.observe((), guidance.digest)
                    remaining_hint()
                continue
            if len(raw["choices"]) == 1 and raw["choices"][0]["finish_reason"] == "length":
                recover = options.truncation_recovery and not recovery_used and step < budget
                event("truncation", recovery_scheduled=recover)
                if recover:
                    recovery_pending = recovery_used = True
                    if guidance:
                        guidance.observe((), guidance.digest)
                        remaining_hint()
                    messages.append({"role": "user", "content": "The response exceeded the output limit. Split the next step into one small operation."})
                    continue
            if terminal_text(raw):
                status = "plain_text_stop"
                break
            choices = raw["choices"]
            if len(choices) != 1 or choices[0]["finish_reason"] != "tool_calls":
                raise ValueError("Truncated or invalid model response")
            message = choices[0]["message"]
            calls = message["tool_calls"]
            if not calls:
                raise ValueError("Missing tool calls")
            messages.append(message)
            probes = set()
            done = False
            observations, changed_products = [], set()
            edited, changed_paths, tests, notes_updated = False, set(), [], False
            for call in calls:
                fn = call["function"]
                ref = None
                args = {}
                full = None
                try:
                    args = json.loads(fn["arguments"])
                    if interaction:
                        event("tool_start", name=fn["name"], arguments=args)
                    if fn["name"] == "finish":
                        if len(calls) != 1 or not isinstance(args.get("message"), str):
                            raise ValueError("finish requires one standalone call with a message")
                        done = True
                        result = "session ended"
                    else:
                        if observer and fn["name"] in ("bash", "read"):
                            result, opened = observer.call(functions[fn["name"]], args)
                            event("file_access", files=opened["files"], complete=opened["complete"])
                        else:
                            result = functions[fn["name"]](**args)
                        if interaction and fn["name"] in ("localize", "search_code"):
                            interaction.candidates(tools.locator.engine, args.get("issue") or args.get("query"), result)
                        full = json.dumps(result, ensure_ascii=False)
                        ref = ctx.record(full) if fn["name"] != "read_archive" else None
                        if isinstance(result, dict):
                            for key in ("stdout", "stderr", "source"):
                                if not context_budget and key in result and len(result[key]) > 16384:
                                    result[key] = result[key][:16384] + "\n[output truncated]"
                except Exception as error:
                    result = {"error": f"{type(error).__name__}: {error}"}
                content = json.dumps(result, ensure_ascii=False)
                event("tool", archive_id=ref, name=fn["name"], arguments=fn["arguments"], result=result)
                if guidance and fn["name"] == "bash" and isinstance(result, dict) and "exit_code" in result:
                    key = probe_key(args.get("command"), result.get("shell_cwd"))
                    if key:
                        probes.add(key)
                if options.clip_immediately:
                    original = content if full is None else full
                    content = ctx.clip_result(original)
                    if content != original:
                        total_clips += 1
                        detail = {"original_content": original, "replacement_content": content} if event.capture_changes else {}
                        event("tool_clipped", name=fn["name"], original_chars=len(original), sent_chars=len(content), **detail)
                if signals and fn["name"] != "update_repair_notes":
                    observations.append((fn["name"], args, result))
                    if fn["name"] in ("bash", "edit"):
                        state = tools.box.source_state()
                        changes = {p: file_kind(p, tracked) for p in previous_state.keys() | state.keys()
                                   if previous_state.get(p) != state.get(p)}
                        changed_products.update(p for p, category in changes.items() if category == "product")
                        event("workspace", changed=changes,
                              product_diff=sorted(p for p in state if file_kind(p, tracked) == "product"))
                        previous_state = state
                        changed_paths.update(changes)
                if repeats and fn["name"] in ("bash", "edit"):
                    changed, repeated = repeats.after(fn["name"], args, result, fingerprint())
                    edited |= changed
                    if repeated:
                        event("command_repeat", **repeated)
                        if memory:
                            content += ("\n[Unchanged workspace: exact command repetition "
                                        f"{repeated['repeat_number']} (execution {repeated['occurrence']}). "
                                        f"Previous result summary: {repeated['previous_result']}]")
                if memory:
                    from progress import normalized_result
                    from repair_memory import test_attempt
                    if fn["name"] == "bash" and isinstance(args.get("command"), str) and test_attempt(args["command"], result):
                        tests.append(normalized_result(result)[1])
                    notes_updated |= fn["name"] == "update_repair_notes" and result.get("notes_updated", False)
                tool_message = {"role": "tool", "tool_call_id": call["id"], "content": content}
                if hasattr(context_budget, "admit_tool"):
                    tool_message = context_budget.admit_tool(tool_message, event)
                messages.append(tool_message)
                if observe_edits and not first_edit_seen and fn["name"] in ("bash", "edit"):
                    state = tools.box.source_state()
                    if state:
                        first_edit_seen = True
                        event("first_source_edit", files=sorted(state))
                if ref:
                    ctx.refs[id(messages[-1])] = ref
            if signals:
                signal = signals.observe(observations, changed_products)
                event("progress", product_changes=sorted(changed_products), **signal)
                if memory and not done and step < budget:
                    update = memory.after(step, progress=signal["progress"], edited=edited or bool(changed_paths),
                                          changes=changed_paths, tests=tests, notes_updated=notes_updated)
                    if update:
                        reasons, note = update
                        event("memory_refresh", reasons=reasons, content=note)
                if guard and not done and step < budget:
                    feedback = guard.after(signal)
                    if feedback:
                        messages.append({"role": "user", "content": feedback})
                        event("guard_feedback", content=feedback)
            if not done and step < budget:
                if guidance:
                    match = guidance.observe_match(probes, current_digest())
                    if match:
                        remind("repair_stall", STALL, window=guidance.window, threshold=guidance.threshold,
                               pattern=match["pattern"], matching_rounds=[step + i for i in match["offsets"]])
                    remaining_hint()
                if continuation:
                    if guidance:
                        continuation.save(step, messages, guidance_state=guidance.snapshot())
                    else:
                        continuation.save(step, messages)
            if done:
                status = "finish_tool"
                break
        else:
            status = "budget_exhausted"
    except BudgetStop as error:
        event("ledger_stop", detail=str(error))
        status = "ledger_stop"
    except Exception as error:
        event("error", detail=f"{type(error).__name__}: {error}")
        if continuation:
            raise
        status = "error"
    event("end", status=status, clips=total_clips, compactions=ctx.compactions)
    return status
