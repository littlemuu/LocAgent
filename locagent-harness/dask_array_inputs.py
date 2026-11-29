"""Pinned non-Python resources for the two Loc-Bench Dask Array repair cases."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tarfile

# The archive digest pins every member to the selected upstream base.
ARCHIVES = {
    "dask__dask-11354": ("31d57d34c1c72c551200355a738bf6cf1b1aed78",
                         "2a15253c4ccba0b212b0ea6b7b2fa36d78c4d28cca01131df06bd4825a9893e0"),
    "dask__dask-11541": ("5b115c4360fec6a4aa6e0edf8ad1d89a87c986dd",
                         "5f84f23f05a18db61224673d4238563f0262ddc10b246196cb3523774a8d4319"),
}
RESOURCES = ("pyproject.toml", "dask/dask.yaml", "dask/widgets/templates/array.html.j2",
             "dask/widgets/templates/dataframe.html.j2", "dask/widgets/templates/highlevelgraph.html.j2",
             "dask/widgets/templates/highlevelgraph_layer.html.j2")


def archive_sha256(task):
    pinned = ARCHIVES.get(task["instance_id"])
    if not pinned or task["repo"] != "dask/dask" or task["base_commit"] != pinned[0]:
        raise ValueError("Dask Array inputs require a pinned Loc-Bench Array task and base")
    return pinned[1]


def install_resources(task, archive_path, dest):
    """dest is an unpublished private copy of the verified public Python manifest."""
    raw = Path(archive_path).read_bytes()
    if sha256(raw).hexdigest() != archive_sha256(task):
        raise ValueError("Dask Array source archive checksum mismatch")
    digests = {}
    with tarfile.open(fileobj=BytesIO(raw), mode="r:gz") as archive:
        for name in RESOURCES:
            member = archive.getmember(f"dask-{task['base_commit']}/{name}")
            if not member.isfile():
                raise ValueError("Expected a regular Dask Array resource")
            data = archive.extractfile(member).read()
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(data)
            digests[name] = sha256(data).hexdigest()
    return digests
