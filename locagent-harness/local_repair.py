"""Interactive local repair uses the ordinary loop, transport and receipt ledger."""
from hashlib import sha256
import os
import re
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from context_budget import ContextLimit
from repair_guidance import configured_guidance
from repair_budget import session_budget
from locagent_e2e.baseline import CurrentRetriever
from readonly_agent.core import Snapshot
from locbench_multistep import FlashCounter
from local_workspace import Workspace, compare, copy_source, enable_source_writes, make_capsule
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

    def save(self, step, messages, *, guidance_state=None):
        name = "step-" + uuid4().hex
        dest = self.directory / name
        # Publish the journal pointer only after a complete standalone copy exists.
        shutil.copytree(self.box.capsule, dest, symlinks=True)
        row = dict(event="checkpoint", step=step, messages=messages, local_snapshot=name, source_permissions_version=1)
        if guidance_state is not None:
            row["guidance_state"] = guidance_state
        self.log.append(row)
        previous, self.state = self.state, row
        if previous:
            shutil.rmtree(checkpoint_path(self.directory, previous))


def execute_local(path, config, log, state, pending, resuming, interaction, key, transport_type, *, section=""):
    directory = path.with_suffix(".workspace")
    directory.mkdir(mode=0o700, exist_ok=True)
    base = directory / "base"
    archive = config.get("dask_array_archive")
    if not base.exists():
        if state or pending:
            raise ValueError("Original local workspace missing")
        with TemporaryDirectory(dir=directory) as tmp:
            copied = Path(tmp)/"base"
            copy_source(Path(config["source"]), copied, config.get("source_hashes"), secrets=(key,),
                        runs_dir=directory.parent)
            if archive:
                from dask_array_inputs import install_resources
                hashes = install_resources(config["task"], archive, copied)
                log.append(dict(event="source_resources", archive_sha256=config["dask_array_sha256"],
                                files=hashes))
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
            if "source_permissions_version" not in state:
                enable_source_writes(capsule / "tree")
        else:
            make_capsule(base, capsule, config["sandbox"])
        venv = config.get("test_venv")
        guidance = configured_guidance(config, state)
        box = Workspace(scratch, capsule, venv, dask_array=bool(archive), session_drafts=bool(guidance))
        probe = box.execute("python -I -c 'import sys; print(sys.executable)'" if venv else "true")
        if probe["exit_code"]:
            raise RuntimeError("OS sandbox preflight failed before the model request")
        if venv:
            interpreter = probe["stdout"].strip()
            if interpreter != str(Path(venv) / "bin/python"):
                raise RuntimeError("Sandbox resolved a different Python interpreter")
            log.append(dict(event="isolation", sandbox=config["sandbox"], interpreter=interpreter))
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
        budget = session_budget(FlashCounter(Path(config["tokenizer"])) if config.get("tokenizer") else FlashCounter(),
                                config)
        stop_detail = {}
        system = SYSTEM.replace("in /testbed", "in the current working directory")
        if section:
            system += "\n\n" + section
        try:
            status = run(config["task"], wire, tools, config["steps"], log, context_budget=budget,
                         continuation=checkpoint, system=system, guidance=guidance,
                         workspace_digest=lambda: sha256(compare(base, box.root).encode()).hexdigest())
        except KeyboardInterrupt:
            log.append(dict(event="interrupted", step=interaction.step, signal="SIGINT"))
            raise SessionInterrupted from None
        except ContextLimit as error:
            status = "context_limit"
            stop_detail["detail"] = str(error)
        result = dict(event="result", status=status, patch=safe(compare(base, box.root), log.secrets), **stop_detail)
        log.append(result)
        return result
