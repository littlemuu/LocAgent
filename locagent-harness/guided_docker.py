"""Opt-in shell environment for a repair container (including its review forks)."""
from bindings import DockerSandbox
from repair_guidance import cwd_hint


class GuidedDockerSandbox(DockerSandbox):
    def execute(self, command, **kwargs):
        prefix = 'export SCRATCH=/tmp/locagent-session-drafts && mkdir -p "$SCRATCH" && '
        return cwd_hint(super().execute(prefix + command, **kwargs))
