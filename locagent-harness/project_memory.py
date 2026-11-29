"""Reviewed, repository-scoped facts stored outside task source and candidate trees."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from project_memory_extract import NO_GIT, RELATIVE, REPEATED_SEARCH, WRITE_MODE, PACKAGES, extract_candidates
from session_store import ID, safe

HERE = Path(__file__).resolve().parent
CATALOGS = (
    (HERE.parent / "data/selection/verified-metadata.json", "9592c8699217138891f69dbd5a904744805d3cd855b6607d905a100c231ede7b"),
    (HERE / "locbench-memory-metadata.json", "32b16c7fb918553a0da3864ddc328a4826f58b2b0ba1c4ac1e56a755c851c4fe"),
)
REPO_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40}")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z")
SECTION = "## Project memory\nReviewed repository observations from prior sessions."
DEFAULT_TOKENS = 1024

# Use a finite vocabulary, including on manual edit and reload. Never pass
# arbitrary model, shell, operator or Markdown text into a system message.
_FACTS = {
    "env": {NO_GIT, "The test interpreter is available at $VIRTUAL_ENV/bin/python.",
            "The optional dask-expr package is unavailable in the test environment."}
           | {f"The {n} package is unavailable in the test environment." for n in PACKAGES.values() if n != "dask-expr"},
    "tool": {RELATIVE},
    "layout": {"Package sources live in src/.", "Tests live in tests/.",
               "Tests live alongside the package modules.", "Documentation lives in docs/."},
    "pitfall": {REPEATED_SEARCH, WRITE_MODE},
}
_PYTEST = re.compile(r"Use (?:python -m )?pytest(?: <test-selector>)?(?: -k <expression>)?(?: -q)?"
                     r"(?: \(about [1-9]\d{0,5} s\))?\.", re.I | re.ASCII)


def normalize_fact(category, text, *, secrets=()):
    if (not isinstance(category, str) or not isinstance(text, str) or not text.isascii() or len(text) > 300
            or any(c in text for c in "\r\n") or safe(text, secrets) != text):
        raise ValueError("Invalid project-memory fact")
    text = " ".join(text.split()).rstrip(".") + "."
    if category == "test" and _PYTEST.fullmatch(text):
        return text.lower().capitalize()
    for fact in _FACTS.get(category, ()):
        if fact.casefold() == text.casefold():
            return fact
    raise ValueError("Unsupported category or fact; use a general project-memory template")


def _dedup_key(entry):
    return entry.category, re.sub(r" \(about \d+ s\)\.$", ".", entry.text).casefold()


def _timestamp(value):
    if not isinstance(value, str) or not TIME.fullmatch(value):
        raise ValueError("Invalid project-memory timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


@lru_cache(maxsize=1)
def _catalog():
    rows = {}
    for path, expected in CATALOGS:
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise ValueError("Project-memory task metadata checksum mismatch")
        for row in json.loads(raw):
            key = row["repo"], row["instance_id"], row["base_commit"]
            if key in rows and rows[key] != row["created_at"]:
                raise ValueError("Conflicting project-memory task dates")
            _timestamp(row["created_at"])
            rows[key] = row["created_at"]
    return rows


def _task_key(task):
    return tuple(task.get(k) for k in ("repo", "instance_id", "base_commit"))


@lru_cache(maxsize=1)
def _local_counter():
    # Use only the harness's pinned local tokenizer, never a remote fallback.
    path = HERE / "runs/tokenizer-flash-1017/tokenizer.json"
    try:
        from tokenizers import Tokenizer
        raw = path.read_bytes()
    except (ImportError, FileNotFoundError):
        return lambda s: len(s.encode("utf-8")), "UTF-8 bytes (token upper bound)"
    if sha256(raw).hexdigest() != "c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b":
        raise ValueError("Project-memory tokenizer checksum mismatch")
    tokenizer = Tokenizer.from_buffer(raw)
    return lambda s: len(tokenizer.encode(s, add_special_tokens=False).ids), "DeepSeek Flash (local)"


@dataclass(frozen=True)
class Entry:
    category: str
    text: str
    session_id: str
    instance_id: str | None
    base_commit: str | None
    created_at: str | None
    written_at: str


@dataclass(frozen=True)
class Loaded:
    text: str
    entries: tuple
    tokens: int
    truncated: bool
    filtered: dict
    tokenizer: str


def _validate(entry, *, secrets=()):
    text = normalize_fact(entry.category, entry.text, secrets=secrets)
    if (not isinstance(entry.session_id, str) or not ID.fullmatch(entry.session_id)
            or safe(entry.session_id, secrets) != entry.session_id):
        raise ValueError("Invalid project-memory source session")
    if entry.instance_id is not None and (not isinstance(entry.instance_id, str)
            or not ID.fullmatch(entry.instance_id) or safe(entry.instance_id, secrets) != entry.instance_id):
        raise ValueError("Invalid project-memory source task")
    if entry.base_commit is not None and (not isinstance(entry.base_commit, str) or not COMMIT.fullmatch(entry.base_commit)
            or safe(entry.base_commit, secrets) != entry.base_commit):
        raise ValueError("Invalid project-memory source revision")
    if entry.created_at is not None:
        _timestamp(entry.created_at)
    _timestamp(entry.written_at)
    if text != entry.text or (entry.instance_id is None) != (entry.base_commit is None):
        raise ValueError("Invalid project-memory entry")
    return entry


def _open_regular(name, flags, *, dir_fd=None, mode=0o600):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=dir_fd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise ValueError("Project-memory storage requires regular, private files")
    return fd


class Store:
    def __init__(self, runs_dir, repo, option="auto", *, forbidden_roots=()):
        self.root = Path(runs_dir).resolve()
        parts = repo.split("/") if isinstance(repo, str) else []
        if len(parts) != 2 or not all(REPO_PART.fullmatch(p) for p in parts) or safe(repo) != repo:
            raise ValueError("Expected a project-memory repository in owner/name format")
        self.repo = repo
        self.path = None
        if option == "off":
            return
        directory = self.root / "project-memory"
        # Tilde cannot occur in an owner or repository component. Escaping
        # underscores keeps the double-underscore separator unambiguous.
        name = "__".join(part.replace("_", "~") for part in parts) + ".md"
        path = Path(name) if option == "auto" else Path(option)
        if not path.is_absolute():
            path = directory / path if len(path.parts) == 1 else path.absolute()
        if (path.parent != directory or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9~_.-]{0,205}\.md", path.name)
                or safe(path.name) != path.name or directory.is_symlink() or path.is_symlink()
                or any(part.casefold().endswith(".workspace") for part in directory.parts)
                or any(path.is_relative_to(Path(p).resolve()) for p in forbidden_roots if p)):
            raise ValueError("Project-memory PATH must be a Markdown file in the private project-memory directory")
        self.path = path

    @property
    def _header(self):
        return "# Project memory for " + self.repo

    @contextmanager
    def _directory(self, *, write=False):
        if self.path is None:
            raise ValueError("Project memory is off")
        directory = self.path.parent
        if write:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # Lock the stable directory inode: replacing a Markdown file must
            # never release the lock or give a concurrent writer a new lock.
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield fd
        finally:
            os.close(fd)

    def _read(self, directory):
        try:
            fd = _open_regular(self.path.name, os.O_RDONLY, dir_fd=directory)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, encoding="utf-8") as stream:
            if stream.readline().rstrip("\n") != self._header:
                raise ValueError("Project-memory file is bound to a different repository or format")
            entries = []
            for line in stream:
                if not line.strip():
                    continue
                match = re.fullmatch(r"- \[([a-z]+)\] ([^\n]+)\n", line)
                if not match:
                    raise ValueError("Malformed project-memory Markdown")
                source = stream.readline().strip()
                if not source.startswith("Source: "):
                    raise ValueError("Missing project-memory provenance")
                try:
                    entry = Entry(*match.groups(), **json.loads(source[8:]))
                except (TypeError, ValueError):
                    raise ValueError("Malformed project-memory provenance") from None
                entries.append(_validate(entry))
        return entries

    def entries(self):
        if self.path is None:
            return []
        try:
            with self._directory() as directory:
                return self._read(directory)
        except FileNotFoundError:
            return []

    def _write(self, directory, entries):
        name = ".pending-" + uuid4().hex
        fd = _open_regular(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(self._header + "\n")
                for entry in entries:
                    source = {k: v for k, v in vars(entry).items() if k not in {"category", "text"}}
                    stream.write(f"\n- [{entry.category}] {entry.text}\n  Source: {json.dumps(source)}\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path.name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass

    def _entry(self, category, text, session_id, task, secrets):
        text = normalize_fact(category, text, secrets=secrets)
        ident = base = date = None
        if task:
            if task.get("repo") != self.repo:
                raise ValueError("Project-memory task repository mismatch")
            _, ident, base = key = _task_key(task)
            date = _catalog().get(key)
        written = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return _validate(Entry(category, text, session_id, ident, base, date, written), secrets=secrets)

    def _journal_evidence(self, session_id):
        # Bind to the original session before its first result. Extract only
        # tool/review evidence. Never trust a source id/date edited in Markdown.
        try:
            fd = _open_regular(self.root / (session_id + ".jsonl"), os.O_RDONLY)
            with os.fdopen(fd, encoding="utf-8") as stream:
                header = json.loads(stream.readline())
                if (not isinstance(header, dict) or header.get("event") != "session"
                        or header.get("session_id") != session_id or not isinstance(header.get("task"), dict)):
                    return None
                completed = False

                def events():
                    nonlocal completed
                    yield header
                    for line in stream:
                        event = json.loads(line)
                        if not isinstance(event, dict):
                            raise ValueError("Invalid event")
                        if event.get("event") == "result":
                            completed = True
                            break
                        yield event

                facts = {(c.category, c.text) for c in extract_candidates(events())}
                if completed:
                    return _task_key(header["task"]), facts
        except (OSError, ValueError, TypeError, UnicodeError):
            pass
        return None

    def _proven(self, entry, evidence):
        sid = entry.session_id
        key = self.repo, entry.instance_id, entry.base_commit
        if entry.created_at is None or _catalog().get(key) != entry.created_at:
            return False
        if sid not in evidence:
            evidence[sid] = self._journal_evidence(sid)
        record = evidence[sid]
        return bool(record and record[0] == key and (entry.category, entry.text) in record[1])

    def _merge(self, entries, new):
        for index, old in enumerate(entries):
            if _dedup_key(old) != _dedup_key(new):
                continue
            # Later tasks may finish first. Keep the earliest independently
            # evidenced observation, including its own duration and timestamp.
            evidence = {}
            if (self._proven(new, evidence) and (not self._proven(old, evidence)
                    or _timestamp(new.created_at) < _timestamp(old.created_at))):
                entries[index] = new
                return new
            return None
        entries.append(new)
        return new

    def add(self, category, text, *, session_id, task=None, secrets=()):
        new = self._entry(category, text, session_id, task, secrets)
        with self._directory(write=True) as directory:
            entries = self._read(directory)
            result = self._merge(entries, new)
            if result:
                self._write(directory, entries)
            return result

    def replace(self, old, category, text, *, session_id, task=None, secrets=()):
        new = self._entry(category, text, session_id, task, secrets)
        with self._directory(write=True) as directory:
            entries = self._read(directory)
            if old not in entries:
                raise ValueError("Project-memory entry changed since it was selected")
            if (old.category, old.text) == (new.category, new.text):
                return None
            entries.remove(old)
            result = self._merge(entries, new)
            self._write(directory, entries)
            return result

    def remove(self, old):
        with self._directory(write=True) as directory:
            entries = self._read(directory)
            entries.remove(old)
            self._write(directory, entries)

    def clear(self):
        if self.path is None or not self.path.exists():
            return 0
        with self._directory(write=True) as directory:
            entries = self._read(directory)
            if entries:
                self._write(directory, [])
            return len(entries)

    def load(self, task, *, max_tokens=DEFAULT_TOKENS, count=None, evaluation=True):
        if type(max_tokens) is not int or max_tokens < 0:
            raise ValueError("Invalid project-memory token limit")
        if task and task.get("repo") != self.repo:
            raise ValueError("Project-memory task repository mismatch")
        entries = self.entries()
        current = _catalog().get(_task_key(task)) if evaluation and entries and task else None
        used, evidence, filtered = [], {}, Counter()
        tokens, text, truncated = 0, "", False
        tokenizer = "provided" if count else "unused"
        for item in entries:
            if evaluation:
                if not current:
                    reason = "unknown_current"
                elif item.instance_id == task["instance_id"]:
                    reason = "same_task"
                elif not item.created_at:
                    reason = "unknown_source"
                elif not self._proven(item, evidence):
                    reason = "invalid_provenance"
                elif _timestamp(item.created_at) >= _timestamp(current):
                    reason = "not_earlier"
                else:
                    reason = None
                if reason:
                    filtered[reason] += 1
                    continue
            if count is None:
                count, tokenizer = _local_counter()
            if truncated:
                continue
            candidate = (text or SECTION) + f"\n- [{item.category}] {item.text}"
            size = count(candidate)
            if size > max_tokens:
                truncated = True
                continue
            used.append(item)
            text, tokens = candidate, size
        return Loaded(text, tuple(used), tokens, truncated, dict(filtered), tokenizer)
