"""Single-writer append journal with durable records and read-only replay."""
import fcntl
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path

ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\Z")
SECRET = re.compile(r"(?i)(?:\bsk-[\w-]{12,}|\bBearer\s+[\w.+=/-]+)")


FIELD = re.compile(r"(?i)(?:[\w-]*(?:api[_-]?key|access[_-]?token|secret[_-]?key)|password|private_key|authorization)$")
ASSIGNMENT = re.compile(
    r"""(?ix)(\b[\w-]*(?:api[_-]?key|access[_-]?token|secret[_-]?key|password)\b["']?\s*[:=]\s*["']?)[^\s"',}]+"""
)
PRIVATE = re.compile(r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.*?-----END \1-----", re.S)


def safe(value, secrets=()):
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
        value = PRIVATE.sub("[redacted]", value)
        value = ASSIGNMENT.sub(r"\1[redacted]", value)
        return SECRET.sub("[redacted]", value)
    if isinstance(value, list):
        return [safe(v, secrets) for v in value]
    if isinstance(value, dict):
        return {safe(k, secrets): ("[redacted]" if FIELD.fullmatch(k)
            else safe(v, secrets)) for k, v in value.items()}
    return value


def path_for(root, sid):
    if not ID.fullmatch(sid):
        raise ValueError("Invalid session id")
    return Path(root) / (sid + ".jsonl")


def records(path):
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("event"), str):
                    raise ValueError()
            except (ValueError, UnicodeError):
                print(f"Skipping damaged journal line {number}", file=sys.stderr)
                continue
            yield row


class SessionInterrupted(KeyboardInterrupt):
    """Interactive interrupt already recorded in the session journal."""


class Journal:
    def __init__(self, fd, path, secrets):
        self.fd, self.name, self.secrets = fd, str(path), secrets

    def append(self, row):
        row = safe(row, self.secrets)
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        offset = os.lseek(self.fd, 0, os.SEEK_END)
        try:
            view = memoryview(data)
            while view:
                n = os.write(self.fd, view)
                if n <= 0:
                    raise OSError("Journal write failed")
                view = view[n:]
            os.fsync(self.fd)
        except BaseException:
            os.ftruncate(self.fd, offset)
            os.fsync(self.fd)
            raise

        if getattr(self, "interaction", None):
            self.interaction.observe(row)

    def write(self, line):
        self.append(json.loads(line))

    def flush(self):
        pass


@contextmanager
def writer(path, *, new, secrets=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT | os.O_EXCL if new else 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        size = os.lseek(fd, 0, os.SEEK_END)
        if size and os.pread(fd, 1, size-1) != b"\n":
            # Separate a torn tail before any new append. Replay skips malformed rows.
            os.write(fd, b"\n")
            os.fsync(fd)
        yield Journal(fd, path, secrets)
    finally:
        os.close(fd)
