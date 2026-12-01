"""Private source copies for interactive repair sessions without a Docker daemon."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import hashlib
import os
import shutil
import signal
import stat
import subprocess
import sys

SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def docker_available():
    try:
        return subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                              capture_output=True, timeout=4).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def isolation(requested, source):
    if requested in ("auto", "docker"):
        if docker_available():
            return "docker"
        if requested == "docker":
            raise ValueError("指定了 docker，但守护进程不可用")
    if source is None:
        raise ValueError("本机没有该任务的源码缓存，请使用 --source 指定任务仓库")
    if requested == "auto":
        return "worktree" if (source / ".git").exists() else "tempdir"
    return requested


def git(*args, cwd=None, check=True):
    env = dict(PATH=SYSTEM_PATH, HOME="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                          env=env, capture_output=True, check=check)


def copy_source(source, destination, hashes=None, *, secrets=(), runs_dir=None):
    """Use only the public manifest when available. Never import git metadata or dotenv files."""
    from session_store import SECRET
    source = source.resolve()
    excluded = Path(runs_dir).resolve() if runs_dir else destination.resolve()
    if excluded == source:
        raise ValueError("The task source and the session log directory must be distinct")

    def copy_file(src, dst, digest=None):
        data = src.read_bytes()
        if any(k and k.encode() in data for k in secrets) or SECRET.search(data.decode(errors="ignore")):
            raise ValueError("Source contains credential-like material")
        if digest is not None and hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Cached task source hash mismatch")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        dst.chmod(stat.S_IMODE(src.stat().st_mode) & 0o777)
    destination.mkdir()
    if hashes is None:
        for root, dirs, files in os.walk(source):
            dirs[:] = [d for d in dirs if d not in (".git", ".ssh", ".aws", ".venv", "__pycache__")
                       and Path(root)/d != excluded]
            for name in dirs[:]:
                child = Path(root)/name
                if child.is_symlink():
                    dirs.remove(name)
                    files.append(name)
            rel = Path(root).relative_to(source)
            target = destination / rel
            target.mkdir(exist_ok=True)
            for name in files:
                if name == ".git" or name.startswith(".env") or name.endswith((".env", ".pem", ".key")):
                    continue
                f = Path(root) / name
                if f.is_symlink():
                    if f.resolve().is_relative_to(source) and not os.path.isabs(os.readlink(f)):
                        (target / name).symlink_to(os.readlink(f))
                    continue
                if f.is_file():
                    copy_file(f, target / name)
        return
    for name, digest in hashes.items():
        src = (source / name).resolve()
        if Path(name).is_absolute() or any(part in (".git", "..") for part in Path(name).parts) or not src.is_relative_to(source):
            raise ValueError("Invalid source manifest path")
        copy_file(src, destination/name, digest)



def enable_source_writes(tree):
    """Give the owner write access inside an inactive private copy of the task tree."""
    if tree.is_symlink() or not tree.is_dir():
        raise ValueError("Invalid task tree")
    for root, dirs, files in os.walk(tree):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files:
            if name == ".git":
                continue
            path = Path(root) / name
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode) and not mode & stat.S_IWUSR:
                path.chmod(stat.S_IMODE(mode) | stat.S_IWUSR)


def make_capsule(base, dest, mode):
    dest.mkdir(mode=0o700)
    tree = dest / "tree"
    if mode == "worktree":
        # Private refs and object store. A proposed git operation cannot move the user's HEAD.
        repo = dest / "repo.git"
        git("init", "--bare", "-q", str(repo))
        ref = ["--git-dir", str(repo), "--work-tree", str(base)]
        git(*ref, "add", "-f", "-A", "--", ".", cwd=base)
        git(*ref, "-c", "user.name=harness", "-c", "user.email=offline@localhost",
            "commit", "--allow-empty", "-qm", "Task source")
        git("--git-dir", str(repo), "worktree", "add", "--relative-paths", "--detach",
            "--no-checkout", str(tree), "HEAD")
        git("reset", "--mixed", "-q", "HEAD", cwd=tree)
    shutil.copytree(base, tree, symlinks=True, dirs_exist_ok=True)
    enable_source_writes(tree)


def compare(left, right):
    # Compare files, modes and symlinks using Git's native patch format. Both inputs
    # are copies: the host Git process never opens an agent-controlled .git directory.
    with TemporaryDirectory() as temp:
        for label, tree in (("a", left), ("b", right)):
            if tree.is_symlink() or not tree.is_dir():
                raise ValueError("Task root was removed or replaced")
            shutil.copytree(tree, Path(temp)/label, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        result = git("diff", "--no-index", "--no-prefix", "--no-ext-diff", "--no-textconv",
                     "--binary", "--", "a", "b", cwd=temp, check=False)
        if result.returncode not in (0, 1):
            raise ValueError("Cannot generate local workspace diff")
        return result.stdout.decode(errors="replace")


MAC_PROFILE = """(version 1)(deny default)(import "system.sb")
(allow process-exec process-fork sysctl-read file-read-metadata)
(allow file-read* file-map-executable (subpath "/usr/bin")(subpath "/bin")(subpath "/usr/sbin")
    (subpath "/Library/Developer")(subpath "/Applications/Xcode.app/Contents/Developer"))
(allow file-read* file-write* (literal "/dev/null"))
(allow file-read* (literal "/dev/urandom"))
(allow file-read* file-write* file-map-executable (subpath (param "CAPSULE")))
(deny network*)
"""


def venv_runtime(venv):
    root = Path(venv).resolve(strict=True)
    python = root / "bin/python"
    if not (root / "pyvenv.cfg").is_file() or not os.access(python, os.X_OK):
        raise ValueError("Expected a virtual environment with bin/python")
    binary = python.resolve(strict=True)
    runtime_lib = binary.parent.parent / "lib"
    if not runtime_lib.is_dir():
        raise ValueError("Cannot locate the interpreter runtime library directory")
    return root, binary, runtime_lib


def confined_shell(capsule, command, timeout_seconds=120, *, venv=None, dask_array=False, session_drafts=False):
    """Pass no provider environment to the shell; permit writes only in this capsule."""
    capsule = capsule.resolve()
    home = capsule / "home"
    home.mkdir(exist_ok=True)
    env = dict(PATH=SYSTEM_PATH, HOME=str(home), TMPDIR=str(home), LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CEILING_DIRECTORIES=str(capsule), GIT_TERMINAL_PROMPT="0")
    if session_drafts:
        drafts = capsule / "drafts"
        if drafts.is_symlink():
            raise ValueError("Session scratch directory was replaced")
        drafts.mkdir(mode=0o700, exist_ok=True)
        from session_shell import prepare_command, shell_result
        root = capsule if sys.platform == "darwin" else Path("/task")
        command, cwd_marker = prepare_command(command, root/"tree", root/"drafts", root/"shell-cwd")
    shell = ["/bin/bash", "--noprofile", "--norc", "-c", command]
    if dask_array:
        env["DASK_DATAFRAME__QUERY_PLANNING"] = "False"
    runtime = venv_runtime(venv) if venv else None
    if runtime:
        root, binary, lib = runtime
        env.update(PATH=str(root / "bin") + ":" + SYSTEM_PATH, VIRTUAL_ENV=str(root),
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   PYTEST_ADDOPTS="-p no:cacheprovider")
    if sys.platform == "darwin":
        profile = MAC_PROFILE
        argv = ["/usr/bin/sandbox-exec", "-D", "CAPSULE="+str(capsule)]
        if runtime:
            argv += ["-D", "VENV="+str(root), "-D", "BINARY="+str(binary), "-D", "LIB="+str(lib)]
            profile += ('(allow file-read* file-map-executable (subpath (param "VENV"))'
                        '(literal (param "BINARY"))(subpath (param "LIB")))\n')
        argv += ["-p", profile, *shell]
    elif sys.platform.startswith("linux") and shutil.which("bwrap"):
        argv = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
                "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        for path in ("/usr", "/bin", "/lib", "/lib64", "/sbin"):
            if Path(path).exists():
                argv.extend(["--ro-bind", path, path])
        if runtime:
            argv.extend(["--ro-bind", str(root), str(root)])
            # Preserve the path recorded in the venv, including a managed
            # installation prefix that is itself a symlink on the host.
            entry = root / "bin/python"
            while entry.is_relative_to(root) and entry.is_symlink():
                entry = Path(os.path.abspath(entry.parent / os.readlink(entry)))
            if not entry.is_relative_to(Path("/usr")):
                argv.extend(["--ro-bind", str(binary), str(entry),
                             "--ro-bind", str(lib), str(entry.parent.parent / "lib")])
        argv.extend(["--bind", str(capsule), "/task", "--chdir", "/task/tree", *shell])
        env.update(HOME="/task/home", TMPDIR="/task/home", GIT_CEILING_DIRECTORIES="/task")
    else:
        raise RuntimeError("Local sandbox requires macOS sandbox-exec or Linux bubblewrap")
    with subprocess.Popen(argv, cwd=capsule/"tree", env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=min(120, timeout_seconds))
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    result = dict(exit_code=process.returncode, stdout=stdout.decode(errors="replace"),
                  stderr=stderr.decode(errors="replace"))
    if session_drafts:
        return shell_result(result, cwd_marker)
    return result


class Workspace:
    def __init__(self, scratch, capsule, venv=None, *, dask_array=False, session_drafts=False):
        self.scratch, self.capsule = scratch, capsule
        self.shell_options = {"venv": venv} if venv else {}
        if session_drafts:
            self.shell_options["session_drafts"] = True
        if dask_array:
            self.shell_options["dask_array"] = True

    @property
    def root(self):
        return self.capsule / "tree"

    def checked_path(self, path):
        rel = path.removeprefix("/testbed/")
        target = (self.root / rel).resolve()
        if not target.is_relative_to(self.root) or ".git" in target.relative_to(self.root).parts:
            raise ValueError("Path outside task tree")
        return target

    def source(self, path):
        return self.checked_path(path).read_bytes().decode()

    def file(self, operation, path, old=None, new=None):
        f = self.checked_path(path)
        text = f.read_text()
        if operation == "view":
            return dict(exit_code=0, stdout="".join(f"{i}: {line}" for i,line in enumerate(text.splitlines(True),1)))
        if operation != "replace" or not old or text.count(old) != 1:
            raise ValueError("replacement_must_match_exactly_once")
        try:
            f.write_text(text.replace(old, new, 1))
        except OSError as exc:
            try:
                mode = f"{stat.S_IMODE(f.stat().st_mode):04o}"
            except OSError:
                mode = "unknown"
            rel = str(f.relative_to(self.root))
            reason = exc.strerror or type(exc).__name__
            return dict(exit_code=1, path=rel, mode=mode, errno=exc.errno, error=reason,
                        stderr=f"edit {rel} (mode {mode}): {reason}")

        return dict(exit_code=0, stdout="replaced")

    def execute(self, command, **kwargs):
        return confined_shell(self.capsule, command, **self.shell_options, **kwargs)

    @contextmanager
    def stage(self, _box, command, **kwargs):
        with TemporaryDirectory(dir=self.scratch) as tmp:
            candidate = Path(tmp)/"candidate"
            shutil.copytree(self.capsule, candidate, symlinks=True)
            result = confined_shell(candidate, command, **self.shell_options, **kwargs)
            if (candidate/"tree").is_symlink() or not (candidate/"tree").is_dir():
                raise ValueError("Task root was removed or replaced")
            # Freeze the reviewed copy outside the command's writable directory.
            reviewed = self.scratch/uuid4().hex
            try:
                shutil.copytree(candidate, reviewed, symlinks=True)
                diff = compare(self.root, reviewed/"tree")
                def adopt():
                    if compare(self.root, reviewed/"tree") != diff:
                        raise ValueError("Workspace changed since the diff was previewed")
                    old, self.capsule = self.capsule, reviewed
                    shutil.rmtree(old)
                yield result, diff, adopt
            finally:
                if self.capsule != reviewed:
                    shutil.rmtree(reviewed, ignore_errors=True)
