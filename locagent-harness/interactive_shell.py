"""Run approved shell side effects once in a disposable fork of the task container."""
from contextlib import contextmanager
import json
from copy import copy
from uuid import uuid4


def checked(process):
    process.check_returncode()
    return process.stdout.decode()


@contextmanager
def staged_shell(box, command, **kwargs):
    """Adopt the fork only after the human approved its actual workspace diff."""
    token = uuid4().hex
    image = "locagent-review-" + token
    fork = copy(box)
    fork.name = image
    fork.started = False
    try:
        mounts = json.loads(checked(box.cli(["inspect", "--format", "{{json .Mounts}}", box.name])))
        if mounts:
            raise ValueError("Cannot stage shell changes from a container with mounted volumes")
        checked(box.cli(["commit", box.name, image], timeout=600))
        checked(fork.cli(["run", "-d", "--name", fork.name, "--platform", "linux/amd64",
                          "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                          "--pids-limit", "512", "--memory", "6g", "--cpus", "2", "--entrypoint",
                          "/bin/bash", image, "-c", "sleep infinity"]))
        fork.started = True
        scratch = "/tmp/locagent-review-" + token
        checked(fork.exec_raw(["git", "init", "--bare", "-q", scratch]))
        git = ["git", "--git-dir=" + scratch, "--work-tree=/testbed", "-c", "core.filemode=true"]

        def tree():
            checked(fork.exec_raw([*git, "add", "-f", "-A", "--", "."]))
            return checked(fork.exec_raw([*git, "write-tree"])).strip()

        before = tree()
        result = fork.execute(command=command, **kwargs)
        after = tree()
        diff = checked(fork.exec_raw([*git, "diff", "--no-ext-diff", "--no-textconv", before, after]))

        def adopt():
            if tree() != after:
                raise ValueError("工作区在预览后发生了变化，已丢弃预演")
            checked(fork.exec_raw(["rm", "-rf", "--", scratch]))
            # Keep the same Python sandbox object for tools, checkpoints and cleanup.
            box.name, fork.name = fork.name, box.name

        yield result, diff, adopt
    finally:
        if fork.started:
            fork.close()
        else:
            # docker run can be interrupted after daemon-side container creation.
            box.cli(["container", "rm", "-f", image])
        box.cli(["image", "rm", "-f", image])
