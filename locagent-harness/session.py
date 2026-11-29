"""Start, resume or replay a durable self-written harness session."""
import argparse
import json
import math
import signal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from bindings import CONFIG, HOME, DockerSandbox, image_name, inspect_image
from context import WINDOW
from context_budget import Counter, STRATEGIES, ContextLimit
from guided_docker import GuidedDockerSandbox
from repair_guidance import configured_guidance
from repair_budget import DEFAULT_TOOL_TOKENS, MIN_TOOL_TOKENS, session_budget
from locagent_e2e.common import encoded
from loop import SYSTEM, Tools, run
from phase6_ledger import Phase6Ledger
from retrieval import Locator
from run import development, scripted
from scope import PRIMARY, BACKUP, check_credentials, require_cloud
from project_memory_session import finish_review, load_at_start, manage_memory, memory_commands, session_store
from session_store import SessionInterrupted, path_for, records, safe, writer

RUNS = HOME / "runs"


class Transport:
    """Persist a provider reply before settlement, recover it without another POST."""
    def __init__(self, journal, config, key, ledger, step, pending):
        self.log, self.config, self.key, self.ledger = journal, config, key, ledger
        self.records = []
        self.step, self.pending = step, pending
        self.probe = scripted() if config["scripted"] else None
        if self.probe:
            for _ in range(step):
                next(self.probe.responses)

    def exchange(self, body):
        self.step += 1
        if self.probe:
            raw = self.probe.exchange(body)
            self.records.append({"settled_nanocny": 0})
            return raw
        # Deliver Ctrl-C after the reply and its charge are durable. Abrupt
        # process death or a network failure can still leave an unknown charge.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            return self._paid_exchange(body)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    def _paid_exchange(self, body):
        account = self.config["session_id"]
        calls = self.ledger.read()["calls"]
        tag = f"{account}:{self.step}"
        prior = next((c for c in calls if c["context"] == tag and c["status"] != "not_sent"), None)
        audited = self.config.get("mode") == "locbench" or getattr(self.log, "interaction", None)
        if self.pending and not prior:
            raise RuntimeError("Saved receipt has no matching ledger entry")
        if prior:
            if not self.pending or self.pending["sequence"] != prior["sequence"]:
                raise RuntimeError("Missing confirmed reply. Reconcile the reserved request before continuing.")
            raw = self.pending["body"]
            if audited:
                if prior["status"] == "received" and prior.get("response_id") != raw.get("id"):
                    raise ValueError("ledger_reply_id_mismatch")
                self.log.append(dict(event="provider_reuse", step=self.step, sequence=prior["sequence"],
                                     response_id=raw.get("id")))
            elapsed = self.pending["elapsed"]
            self.pending = None
        else:
            import httpx
            data = encoded(body)
            if len(data) > CONFIG["max_serialized_request_bytes"]:
                raise ContextLimit("Serialized request exceeds transport limit")
            prior = self.ledger.reserve(len(data), body["max_tokens"], tag)
            start = monotonic()
            with httpx.Client(trust_env=False, timeout=120) as client:
                if audited:
                    self.log.append(dict(event="provider_dispatch", step=self.step, sequence=prior["sequence"]))
                response = client.post(CONFIG["endpoint"], content=data, headers={
                    "Content-Type": "application/json", "Authorization": "Bearer " + self.key})
                if response.status_code != 200:
                    raise RuntimeError(f"Provider returned HTTP {response.status_code}")
                raw = safe(response.json(), self.log.secrets)
            elapsed = monotonic() - start
            self.log.append(dict(event="provider_reply", step=self.step, sequence=prior["sequence"],
                                 body=raw, elapsed=elapsed))
        receipt = (prior if prior["status"] == "received" else
                   self.ledger.settle(prior["sequence"], raw, elapsed))
        self.records.append(receipt)
        if self.ledger.read()["stopped"]:
            raise RuntimeError("Shared ledger stopped")
        return raw


class Continuation:
    def __init__(self, journal, box, sid, state):
        self.log, self.box, self.sid, self.state = journal, box, sid, state

    def save(self, step, messages, *, guidance_state=None):
        # A distinct tag keeps the last committed checkpoint usable during a snapshot.
        tag = f"locagent-session-{self.sid.lower()}-{self.box.name[-14:]}:{step}"
        self.box.cli(["commit", self.box.name, tag], timeout=600).check_returncode()
        previous = self.state
        checkpoint = dict(event="checkpoint", step=step, messages=messages, image=tag,
                          base=self.box.base)
        if guidance_state is not None:
            checkpoint["guidance_state"] = guidance_state
        self.log.append(checkpoint)
        self.state = checkpoint
        if previous:
            self.box.cli(["image", "rm", previous["image"]])

    def restore(self):
        box = self.box
        box.cli(["run", "-d", "--name", box.name, "--platform", "linux/amd64", "--network", "none",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
                 "--memory", "6g", "--cpus", "6", "--entrypoint", "/bin/bash", self.state["image"],
                 "-c", "sleep infinity"]).check_returncode()
        box.started = True
        box.base = self.state["base"]
        archive = box.exec_raw(["git", "archive", box.base])
        archive.check_returncode()
        box.clean_archive = archive.stdout


def restore_point(rows):
    config = state = pending = result = None
    for row in rows:
        kind = row["event"]
        if kind == "session":
            config = row
        elif kind == "terminal_mode" and config:
            config = dict(config, interactive=True, command_rules=row["command_rules"])
        elif kind == "provider_reply":
            pending = row
        elif kind == "checkpoint":
            state, pending = row, None
        elif kind == "result":
            result = row
    return config, state, pending, result


def execute(path, config=None, *, credentials=None, ledger=None, interactive=False, auto_approve=False, command_rules=None,
            memory_auto_write=False):
    key = None
    if credentials:
        from dotenv import dotenv_values
        check_credentials(credentials)
        key = dotenv_values(credentials, interpolate=False).get("DEEPSEEK_API_KEY")
        if not key or any(c.isspace() for c in key):
            raise ValueError("Invalid credential file")
    resuming = config is None
    if config is not None and interactive:
        config = dict(config, interactive=True)
        if command_rules:
            config["command_rules"] = json.loads(command_rules.read_text())
    store = None
    if config is not None and "project_memory" in config:
        store = session_store(path, config)
        if config["project_memory"] not in ("auto", "off"):
            # Store a portable, already validated selection alongside the journal.
            config = dict(config, project_memory=store.path.name)
    with writer(path, new=config is not None, secrets=(key,)) as log:
        result = saved_memory = None
        if config is None:
            config, state, pending, result = restore_point(records(path))
            if not config:
                raise ValueError("Missing session header")
            if config.get("project_memory") is not None:
                store = session_store(path, config)
                saved_memory = next((r for r in records(path) if r["event"] == "project_memory_load"), None)
            if result and (not config.get("project_memory") or config["project_memory"] == "off"):
                return result
        else:
            state = pending = None
            log.append(dict(event="session", **config))
        if not result and not config["scripted"] and not key:
            raise ValueError("Resume requires --credentials")
        interaction = None
        if interactive or config.get("interactive"):
            from terminal_ui import Terminal, CommandPolicy
            rules = json.loads(command_rules.read_text()) if command_rules else config.get("command_rules")
            if resuming and (not config.get("interactive") or command_rules):
                log.append(dict(event="terminal_mode", command_rules=rules))
            interaction = Terminal(log, config["strategy"], auto=auto_approve,
                                   policy=CommandPolicy(rules) if rules is not None else None,
                                   rows=records(path) if resuming else ())
        if not result:
            section = load_at_start(store, config, log, saved_memory, interaction) if store else ""
            if interaction and config.get("mode") != "locbench" and not config.get("test_venv"):
                default_backend = "tempdir" if config.get("mode") == "interactive-demo" else "docker"
                log.append(dict(event="isolation", sandbox=config.get("sandbox", default_backend)))
            if config.get("mode") == "local-repair":
                from local_repair import execute_local
                result = execute_local(path, config, log, state, pending, resuming, interaction, key, Transport,
                                       section=section)
            elif config.get("mode") == "interactive-demo":
                from interactive_demo import execute_demo
                result = execute_demo(config, log, state, interaction)
            elif config.get("mode") == "locbench":
                from locbench_continuation import execute_locator
                result = execute_locator(path, config, log, state, pending, resuming, key, Transport, section=section)
            else:
                result = execute_docker(path, config, log, state, pending, resuming, interaction, key, ledger, section)
        if store:
            finish_review(path, config, store, log, interaction, auto_approve=auto_approve, auto_write=memory_auto_write)
        return result


def execute_docker(path, config, log, state, pending, resuming, interaction, key, ledger, section):
    if not ledger and not config["scripted"]:
        ledger = Phase6Ledger(Path(config.get("ledger_path", path.with_suffix(".ledger.json"))), config["limit_cny"],
                             bound_by_request_bytes=bool(config.get("sandbox")))
    task = config["task"]
    budget = session_budget(Counter(CONFIG["model"], config["tokenizer"]), config)
    guidance = configured_guidance(config, state)
    sandbox_type = GuidedDockerSandbox if guidance else DockerSandbox
    box = sandbox_type(config["image"], task["base_commit"])
    continuation = Continuation(log, box, config["session_id"], state)
    transport = Transport(log, config, key, ledger, state["step"] if state else 0, pending)
    result = None
    try:
        if state:
            continuation.restore()
        else:
            box.start()
        if resuming:
            log.append(dict(event="resume", checkpoint_step=state["step"] if state else 0))
        with TemporaryDirectory() as scratch:
            tools = Tools(box, Locator(task, box, Path(scratch)))
            if interaction:
                interaction.guard_tools(tools)
            stop_detail = {}
            try:
                status = run(task, transport, tools, config["steps"], log,
                             context_budget=budget, continuation=continuation,
                             system=SYSTEM + ("\n\n" + section if section else ""), guidance=guidance)
            except ContextLimit as error:
                status = "context_limit"
                if "tool_result_tokens" in config:
                    stop_detail["detail"] = str(error)
        completed = dict(event="result", status=status, patch=safe(box.patch(), log.secrets), **stop_detail)
        log.append(completed)
        result = completed
        return result
    except KeyboardInterrupt:
        if interaction:
            log.append(dict(event="interrupted", step=interaction.step, signal="SIGINT"))
            raise SessionInterrupted from None
        raise
    finally:
        box.close()
        # A restored container pins its source image until close().
        if state and state != continuation.state:
            box.cli(["image", "rm", state["image"]])
        if result is not None and continuation.state:
            box.cli(["image", "rm", continuation.state["image"]])


def budget_flags(parser):
    parser.add_argument("--tokenizer", help="Matching local Hugging Face tokenizer directory with chat template")
    parser.add_argument("--context-tokens", type=int, default=WINDOW * 3 // 4)
    parser.add_argument("--keep-turns", type=int, default=3)


def configuration(args, sid, task, image, strategy):
    if not 0 < args.context_tokens <= WINDOW or args.keep_turns < 1 or not 1 <= args.steps <= 40:
        raise ValueError("Invalid token, turn or step budget")
    return dict(session_id=sid, task=task, image=image, strategy=strategy, steps=args.steps,
                tokenizer=str(Path(args.tokenizer).resolve()) if args.tokenizer else None,
                context_tokens=args.context_tokens, keep_turns=args.keep_turns,
                scripted=args.scripted, limit_cny=args.limit_cny)


def locbench_row(ident):
    from eval_context_memory import LOCBENCH, LOC_PUBLIC, verified_bytes
    rows = json.loads(verified_bytes(LOCBENCH / "public/tasks.json", LOC_PUBLIC))
    row = next((r for r in rows if r["instance_id"] == ident), None)
    if row is None:
        raise ValueError("Unknown public task")
    return row


def interactive_configuration(args):
    from local_workspace import isolation
    task = development().get(args.id)
    source = args.source.resolve() if args.source else None
    hashes = None
    if task is None:
        from eval_context_memory import ROOT
        row = locbench_row(args.id)
        task = {k: row[k] for k in ("instance_id", "repo", "base_commit", "problem_statement")}
        source = source or (ROOT/row["source_root"]).resolve()
        hashes = row["files"]
    elif source is None:
        cache = RUNS/"phase4/retrieval/sources"/args.id
        if (cache/"source.json").is_file():
            receipt = json.loads((cache/"source.json").read_bytes())
            if receipt["base_commit"] != task["base_commit"] or receipt["repo"] != task["repo"]:
                raise ValueError("Cached task revision mismatch")
            source, hashes = cache/"source", receipt["files"]
    backend = isolation(args.sandbox, source)
    image = inspect_image("docker", image_name(args.id))["id"] if backend == "docker" else None
    if args.instruction:
        task = dict(task, problem_statement=task["problem_statement"] + "\n\nOperator briefing: " + args.instruction)
    config = configuration(args, args.session_id, task, image, args.strategy)
    cap = getattr(args, "tool_result_tokens", None)
    if cap is not None and cap < MIN_TOOL_TOKENS:
        raise ValueError(f"--tool-result-tokens must be at least {MIN_TOOL_TOKENS}")
    config["tool_result_tokens"] = cap if cap is not None else DEFAULT_TOOL_TOKENS
    config["sandbox"] = backend
    venv = getattr(args, "test_venv", None)
    archive = getattr(args, "dask_array_archive", None)
    if archive:
        from dask_array_inputs import archive_sha256
        from dask_preflight import VENV
        if backend == "docker":
            raise ValueError("--dask-array-archive requires local isolation")
        config.update(dask_array_archive=str(archive.resolve(strict=True)),
                      dask_array_sha256=archive_sha256(task))
        venv = venv or VENV
    if backend != "docker" and args.id == "dask__dask-10796":
        from dask_preflight import EXTRA, SOURCE, VENV
        if args.source is None and SOURCE.is_dir() and VENV.is_dir():
            venv = venv or VENV
        if venv:
            source = args.source.resolve() if args.source else SOURCE
            hashes = {**hashes, **EXTRA}
    if venv:
        from local_workspace import venv_runtime
        if backend == "docker":
            raise ValueError("--test-venv requires local isolation")
        config["test_venv"] = str(venv_runtime(venv)[0])
    if backend != "docker":
        if not source.is_dir():
            raise ValueError("Missing local source directory")
        config.update(mode="local-repair", source=str(source), source_hashes=hashes)
    return config


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runs-dir", type=Path, default=RUNS)
    commands = p.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--id", required=True, help="Public dev24 task id; interactive start also accepts cached Loc-Bench IDs")
    start.add_argument("--session-id", default=uuid4().hex)
    start.add_argument("--steps", type=int, default=40)
    start.add_argument("--strategy", choices=["none", *STRATEGIES], default="truncate")
    start.add_argument("--limit-cny", type=float, default=CONFIG["smoke_max_cny"])
    mode = start.add_mutually_exclusive_group(required=True)
    mode.add_argument("--scripted", action="store_true")
    mode.add_argument("--credentials", type=Path)
    budget_flags(start)
    start.add_argument("--tool-result-tokens", type=int, help="Interactive tool output token limit (default 2048)")
    start.add_argument("--test-venv", type=Path, help="Read-only local test virtual environment")
    start.add_argument("--repair-guidance", action=argparse.BooleanOptionalAction, default=None,
                       help="Enable probe reminders, countdown and session scratch (default for interactive repair)")
    start.add_argument("--probe-window", type=int, default=6)
    start.add_argument("--probe-threshold", type=int, default=3)
    start.add_argument("--dask-array-archive", type=Path, help="Pinned upstream source archive for the local Dask Array pair")
    start.add_argument("--sandbox", choices=["auto", "docker", "worktree", "tempdir"], default="auto")
    start.add_argument("--source", type=Path, help="Local task source for interactive repair")
    start.add_argument("--instruction", help="Operator briefing appended to the original task")
    locate = commands.add_parser("locate", help="Start a checkpointed read-only Loc-Bench 20 session")
    locate.add_argument("--id", required=True)
    locate.add_argument("--session-id", default=uuid4().hex)
    locate.add_argument("--credentials", type=Path, required=True)
    locate.add_argument("--strategy", choices=["none", *STRATEGIES], default="memory")
    locate.add_argument("--limit-cny", type=float, required=True)
    locate.add_argument("--context-tokens", type=int, default=8192)
    locate.add_argument("--demo-sigint", action="store_true",
                        help="Send SIGINT to this process after settling a compressed working-memory request")
    resume = commands.add_parser("resume")
    resume.add_argument("session_id")
    resume.add_argument("--credentials", type=Path)
    demo = commands.add_parser("demo", help="Local terminal fixture with scripted model and no network")
    demo.add_argument("--session-id", default=uuid4().hex)
    for command in (start, locate, resume, demo):
        command.add_argument("--interactive", action="store_true", help="Show terminal events and review tool actions")
        command.add_argument("--auto-approve", action="store_true", help="Approve interactive tool prompts automatically")
        command.add_argument("--command-rules", type=Path, help="Override the interactive shell policy JSON")
    for command in (start, locate):
        command.add_argument("--project-memory", default="auto", metavar="auto|off|PATH",
                             help="Read reviewed facts from the harness project-memory directory")
        command.add_argument("--project-memory-tokens", type=int, default=1024, metavar="N")
    for command in (start, locate, resume):
        command.add_argument("--memory-auto-write", action="store_true",
                             help="Also approve project-memory writes when using --auto-approve")
    memory_commands(commands)
    commands.add_parser("replay").add_argument("session_id")
    args = p.parse_args()
    if args.command == "memory":
        try:
            manage_memory(args)
        except ValueError as error:
            p.error(str(error))
        except KeyboardInterrupt:
            raise SystemExit(130) from None
        return
    if getattr(args, "memory_auto_write", False) and not args.auto_approve:
        p.error("--memory-auto-write requires --auto-approve")
    if getattr(args, "project_memory_tokens", 1) < 1:
        p.error("--project-memory-tokens must be positive")
    path = path_for(args.runs_dir, args.session_id)
    if args.command == "replay":
        for row in records(path):
            print(json.dumps(safe(row), ensure_ascii=False))
        return
    config = None
    if args.command == "start":
        if not math.isfinite(args.limit_cny) or args.limit_cny <= 0:
            p.error("Expected a finite positive spending limit")
        if args.interactive:
            config = interactive_configuration(args)
        else:
            if (args.sandbox != "auto" or args.source or args.instruction or args.test_venv or
                    args.dask_array_archive or args.tool_result_tokens is not None):
                p.error("Sandbox selection and operator briefing require --interactive")
            task = development()[args.id]
            if args.id not in (PRIMARY, BACKUP):
                require_cloud()
            config = configuration(args, args.session_id, task, inspect_image("docker", image_name(args.id))["id"],
                                   args.strategy)
        if not 2 <= args.probe_threshold <= args.probe_window:
            p.error("Require 2 <= --probe-threshold <= --probe-window")
        config.update(repair_guidance=args.interactive if args.repair_guidance is None else args.repair_guidance,
                      probe_window=args.probe_window, probe_threshold=args.probe_threshold)
    if args.command == "locate":
        if not math.isfinite(args.limit_cny) or args.limit_cny <= 0 or not 0 < args.context_tokens <= 8192:
            p.error("Expected a positive cost ceiling and at most 8192 input tokens")
        config = dict(mode="locbench", scripted=False, session_id=args.session_id, instance_id=args.id,
                      strategy=args.strategy, context_tokens=args.context_tokens, keep_turns=3,
                      limit_cny=args.limit_cny, demo_sigint=args.demo_sigint)
        row = locbench_row(args.id)
        config["task"] = {k: row[k] for k in ("instance_id", "repo", "base_commit")}
    if args.command in ("start", "locate"):
        config.update(project_memory=args.project_memory, project_memory_tokens=args.project_memory_tokens)
    if args.command == "demo":
        config = dict(mode="interactive-demo", session_id=args.session_id, scripted=True, strategy="truncate")
    print(path, flush=True)
    try:
        result = execute(path, config, credentials=getattr(args, "credentials", None),
                         interactive=args.interactive, auto_approve=args.auto_approve,
                         command_rules=args.command_rules, memory_auto_write=getattr(args, "memory_auto_write", False))
    except SessionInterrupted:
        raise SystemExit(130) from None
    print(result["status"])


if __name__ == "__main__":
    main()
