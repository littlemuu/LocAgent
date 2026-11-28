"""Default to confirmation outside a simple, explicitly allowed command grammar."""
import json
import re
import shlex
from difflib import unified_diff
from pathlib import Path

DEFAULT_RULES = Path(__file__).with_name("interactive_rules.json")


class CommandPolicy:
    def __init__(self, rules):
        self.confirm = [tuple(name.split()) for name in rules["confirm"]]
        self.read_only = {tuple(name.split()): [re.compile(p) for p in flags]
                          for name, flags in rules["read_only"].items()}

    @classmethod
    def load(cls, path=DEFAULT_RULES):
        return cls(json.loads(Path(path).read_text()))

    def needs_confirmation(self, command):
        # Reject shell control syntax before tokenization (including embedded newlines).
        if not isinstance(command, str) or re.search(r"[\x00-\x1f;&|<>$`\\(){}!~#]", command):
            return True
        # Unquoted globs may expand to filenames beginning with option prefixes.
        unquoted = re.sub(r"'[^']*'|\"[^\"]*\"", "", command)
        if any(char in unquoted for char in "*?["):
            return True
        try:
            words = tuple(shlex.split(command))
        except ValueError:
            return True
        if not words or any(words[:len(prefix)] == prefix for prefix in self.confirm):
            return True
        for prefix, flags in self.read_only.items():
            if words[:len(prefix)] != prefix:
                continue
            for word in words[len(prefix):]:
                if word.startswith("-"):
                    if not any(flag.fullmatch(word) for flag in flags):
                        return True
                elif not re.fullmatch(r"[\w./:*? +,@=-]+", word) or word == "+":
                    return True
            return False
        return True


def edit_diff(source, path, old, new):
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    if not old or normalized.count(old) != 1:
        raise ValueError("replacement_must_match_exactly_once")
    after = normalized.replace(old, new, 1)
    lines = unified_diff(source.splitlines(keepends=True), after.splitlines(keepends=True),
                         fromfile="a/" + path, tofile="b/" + path)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


def read_source(box, path):
    # DockerSandbox.file("view") formats and numbers the lines. Read exact bytes so the diff
    # can show newline normalization performed by its text-mode replace operation.
    result = box.exec_raw(["/opt/miniconda3/bin/python", "-c",
        "import pathlib,sys; root=pathlib.Path('/testbed'); p=(root/sys.argv[1]).resolve(); "
        "rel=p.relative_to(root); "
        "sys.exit(1) if '.git' in rel.parts else sys.stdout.buffer.write(p.read_bytes())", path])
    result.check_returncode()
    return result.stdout.decode()
