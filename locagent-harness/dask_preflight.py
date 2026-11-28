"""Prepare the pinned Dask test inputs, or verify them in a disposable local workspace."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory

from eval_context_memory import LOCBENCH, LOC_PUBLIC, ROOT, verified_bytes
from local_workspace import Workspace, copy_source, make_capsule

TASK = "dask__dask-10796"
RUNS = Path(__file__).resolve().parent / "runs"
SOURCE = RUNS / "dask-10796-source"
VENV = RUNS / "dask-10796-env"
COMMAND = 'python -m pytest dask/dataframe/tests/test_groupby.py -k "cumulative or cumsum or cumprod or cumcount" -q'
# Non-Python files from the task's base commit. Test configuration and package
# data are absent from the frozen localization export.
EXTRA = {
    "pyproject.toml": "fc118c4271c5c34f982946e35a4863306c0604c3ec04db79aa45c53b99cf4553",
    "dask/dask.yaml": "94f75e355745cb527145ca19f06b7b71323232414a4a8aa9eb78de4015ba8cbd",
    "dask/widgets/templates/array.html.j2": "7666ad8d339ad464058de86d80f7f9ec1a72ee9f9311102555b82fe703765987",
    "dask/widgets/templates/dataframe.html.j2": "25da22389e69de94e2ac8d625bb6e5e6cd103bb5d65922af1b2b90985148362c",
    "dask/widgets/templates/highlevelgraph.html.j2": "a589349cdb5336c37575f755503fb15cca0ffdbf8224fb12d18ca31d1b9fcafa",
    "dask/widgets/templates/highlevelgraph_layer.html.j2": "f961c1b06efd3aeb566435c2ba57bff5f48e08efe24b70bb4c67ecfccedef696",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-from", type=Path, help="Upstream tarball of the public base commit")
    args = parser.parse_args()
    rows = json.loads(verified_bytes(LOCBENCH / "public/tasks.json", LOC_PUBLIC))
    row = next(r for r in rows if r["instance_id"] == TASK)
    if args.prepare_from:
        with TemporaryDirectory(dir=RUNS) as temp, tarfile.open(args.prepare_from) as archive:
            dest = Path(temp) / "base"
            copy_source(ROOT / row["source_root"], dest, row["files"])
            for name, digest in EXTRA.items():
                data = archive.extractfile(f"dask-{row['base_commit']}/{name}").read()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError(f"Base resource hash mismatch: {name}")
                (dest/name).parent.mkdir(parents=True, exist_ok=True)
                (dest/name).write_bytes(data)
            if SOURCE.exists():
                raise FileExistsError(SOURCE)
            dest.rename(SOURCE)
        return
    with TemporaryDirectory() as temp:
        scratch = Path(temp).resolve()
        base, capsule = scratch/"base", scratch/"active"
        copy_source(SOURCE, base, {**row["files"], **EXTRA})
        make_capsule(base, capsule, "tempdir")
        box = Workspace(scratch, capsule, VENV)
        probe = box.execute("python -c 'from pathlib import Path; import dask,sys; "
                            "print(sys.executable); assert Path(dask.__file__).resolve() == "
                            "Path.cwd()/\"dask/__init__.py\"'")
        print("tempdir", probe["stdout"].strip(), flush=True)
        if probe["exit_code"]:
            sys.exit(probe["stderr"])
        print(COMMAND, flush=True)
        result = box.execute(COMMAND)
        print(result["stdout"], end="")
        print(result["stderr"], end="", file=sys.stderr)
        sys.exit(result["exit_code"])


if __name__ == "__main__":
    main()
