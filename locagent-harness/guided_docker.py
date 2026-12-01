"""Opt-in shell environment for a repair container (including its review forks)."""
from bindings import DockerSandbox
from session_shell import prepare_command, shell_result


class GuidedDockerSandbox(DockerSandbox):
    def execute(self, command, **kwargs):
        script, marker = prepare_command(command, "/testbed", "/tmp/locagent-session-drafts",
                                         "/tmp/locagent-session-cwd")
        # The base adapter prefixes this script with "conda activate testbed &&".
        return shell_result(super().execute("(\n" + script + "\n)", **kwargs), marker)
