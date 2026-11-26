import os
import subprocess
import platform
import stat
from pathlib import Path

PRIMARY = "astropy__astropy-14182"
# The other locally cached official amd64 image is smaller (docker image ls).
BACKUP = "sympy__sympy-21379"


def require_cloud():
    if platform.system() != "Linux" or platform.machine().lower() not in ("amd64", "x86_64"):
        raise SystemExit("Formal and multi-case runs require a native x86_64 Linux cloud host")


def check_credentials(path):
    mode = Path(path).lstat().st_mode
    if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
        raise SystemExit("Supply a regular 0600 dotenv file")


def docker_socket():
    """Keep the CLI and the evaluator SDK on the same local Docker daemon."""
    if os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT"):
        endpoint = os.environ["DOCKER_HOST"]
    else:
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True).strip()
    if not endpoint.startswith("unix:///"):
        raise RuntimeError("Expected a local Unix Docker socket")
    return endpoint


SOURCE_SUFFIXES = frozenset(".py .pyx .pxd .c .h .cc .cpp .cxx .hpp .js .jsx .ts .tsx .java .go .rs .rb .php .f .f90 .f95 .sh".split())


def file_kind(name, tracked=None):
    """Path-based source categories, shared by observation, replay and post-run scoring."""
    path = Path(name)
    parts = tuple(p.lower() for p in path.parts)
    stem = path.stem.lower()
    if path.suffix.lower() not in SOURCE_SUFFIXES:
        return "other"
    if any(p in {"tmp", "temp", "scratch"} for p in parts) or stem.startswith(("repro", "scratch", "tmp_", "probe_")):
        return "temporary"
    if any(p in {"tests", "test", "testing"} for p in parts[:-1]) or stem.startswith("test_") or stem.endswith("_test") or stem == "conftest":
        return "test"
    if len(parts) == 1 and tracked is not None and name not in tracked:
        return "temporary"
    if any(p in {"docs", "doc", "examples", "benchmarks"} for p in parts[:-1]):
        return "other"
    return "product"
