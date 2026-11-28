"""Interactive local repair uses the ordinary loop, transport and receipt ledger."""
import os
import re
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from context_budget import Budget, ContextLimit
from locagent_e2e.baseline import CurrentRetriever
from readonly_agent.core import Snapshot
from locbench_multistep import FlashCounter
from local_workspace import Workspace, compare, confined_shell, copy_source, make_capsule
from loop import SYSTEM, Tools, run
from phase6_ledger import Phase6Ledger
from retrieval import Locator
from session_store import SessionInterrupted, safe


def checkpoint_path(directory, state):
    name = state["local_snapshot"]
    if not re.fullmatch(r"step-[0-9a-f]{32}", name) or (directory/name).is_symlink():
        raise ValueError("Invalid local checkpoint")
    return directory/name


class LocalCheckpoint:
    def __init__(self, log, directory, box, state):
        self.log, self.directory, self.box, self.state = log, directory, box, state

    def save(self, step, messages):
        name = "step-" + uuid4().hex
        dest = self.directory / name
        # Publish the journal pointer only after a complete standalone copy exists.
        shutil.copytree(self.box.capsule, dest, symlinks=True)
        row = dict(event="checkpoint", step=step, messages=messages, local_snapshot=name)
        self.log.append(row)
        previous, self.state = self.state, row
        if previous:
            shutil.rmtree(checkpoint_path(self.directory, previous))


def execute_local(path, config, log, state, pending, resuming, interaction, key, transport_type):
    directory = path.with_suffix(".workspace")
    directory.mkdir(mode=0o700, exist_ok=True)
    base = directory / "base"
    if not base.exists():
        if state or pending:
            raise ValueError("Original local workspace missing")
        with TemporaryDirectory(dir=directory) as tmp:
            copied = Path(tmp)/"base"
            copy_source(Path(config["source"]), copied, config.get("source_hashes"), secrets=(key,),
                        runs_dir=directory.parent)
            os.replace(copied, base)
    ledger_path = path.with_suffix(".ledger.json")
    if resuming and not config["scripted"] and (state or pending) and not ledger_path.is_file():
        raise ValueError("Original session ledger missing")
    ledger = None if config["scripted"] else Phase6Ledger(ledger_path, config["limit_cny"], bound_by_request_bytes=True)
    step = state["step"] if state else 0
    wire = transport_type(log, config, key, ledger, step, pending)
    with TemporaryDirectory() as tmp:
        scratch = Path(tmp).resolve()
        capsule = scratch/"active"
        if state:
            shutil.copytree(checkpoint_path(directory, state), capsule, symlinks=True)
        else:
            make_capsule(base, capsule, config["sandbox"])
        probe = confined_shell(capsule, "true")
        if probe["exit_code"]:
            raise RuntimeError("OS sandbox preflight failed before the model request")
        box = Workspace(scratch, capsule)
        checkpoint = LocalCheckpoint(log, directory, box, state)
        if resuming:
            log.append(dict(event="resume", checkpoint_step=step))
        locator = Locator(config["task"], box, scratch)
        files = [p.relative_to(base).as_posix() for p in base.rglob("*.py") if p.is_file() and not p.is_symlink()
                 and not any(part.startswith(".") for part in p.relative_to(base).parts)]
        snapshot = Snapshot(base, files)
        snapshot.e2e_source_root = base
        locator.engine = CurrentRetriever(snapshot)
        tools = Tools(box, locator)
        interaction.guard_tools(tools, source=box.source, stage=box.stage)
        budget = Budget(FlashCounter(Path(config["tokenizer"])) if config.get("tokenizer") else FlashCounter(),
                        config["strategy"], config["context_tokens"], config["keep_turns"])
        try:
            status = run(config["task"], wire, tools, config["steps"], log, context_budget=budget,
                         continuation=checkpoint, system=SYSTEM.replace("in /testbed", "in the current working directory"))
        except KeyboardInterrupt:
            log.append(dict(event="interrupted", step=interaction.step, signal="SIGINT"))
            raise SessionInterrupted from None
        except ContextLimit:
            status = "context_limit"
        result = dict(event="result", status=status, patch=safe(compare(base, box.root), log.secrets))
        log.append(result)
        return result
