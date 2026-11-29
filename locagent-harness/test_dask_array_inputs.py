from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import tarfile
from types import SimpleNamespace

import pytest

import dask_array_inputs as inputs
import local_workspace as local
import session


def test_profile_copies_only_selected_resources_after_digest_verification(tmp_path, monkeypatch):
    archive = tmp_path / "archive.tar.gz"
    task = dict(instance_id="fixture", repo="dask/dask", base_commit="1" * 40)
    with tarfile.open(archive, "w:gz") as file:
        for name in (*inputs.RESOURCES, "extra.txt"):
            content = name.encode()
            member = tarfile.TarInfo(f"dask-{task['base_commit']}/{name}")
            member.size = len(content)
            file.addfile(member, BytesIO(content))
    digest = sha256(archive.read_bytes()).hexdigest()
    monkeypatch.setitem(inputs.ARCHIVES, "fixture", (task["base_commit"], digest))
    tree = tmp_path / "source"
    tree.mkdir()
    receipt = inputs.install_resources(task, archive, tree)
    assert set(receipt) == set(inputs.RESOURCES)
    assert all((tree / name).read_text() == name for name in receipt)
    assert not (tree / "extra.txt").exists()
    archive.write_bytes(b"modified")
    with pytest.raises(ValueError, match="checksum"):
        inputs.install_resources(task, archive, tree)
    with pytest.raises(ValueError, match="pinned"):
        inputs.archive_sha256(dict(task, base_commit="2" * 40))


@pytest.mark.parametrize("ident", list(inputs.ARCHIVES))
def test_local_configuration_selects_profile_explicitly(tmp_path, ident):
    archive = tmp_path / "pinned.tar.gz"
    archive.touch()
    args = SimpleNamespace(id=ident, source=None, sandbox="tempdir", strategy="memory",
                           steps=25, context_tokens=32768, keep_turns=3, session_id="setup",
                           scripted=True, limit_cny=1, tokenizer=None, instruction=None,
                           test_venv=Path(sys.prefix))
    default = session.interactive_configuration(args)
    assert "dask_array_archive" not in default
    args.dask_array_archive = archive
    config = session.interactive_configuration(args)
    assert config["dask_array_archive"] == str(archive.resolve())
    assert config["dask_array_sha256"] == inputs.ARCHIVES[ident][1]
    assert config["task"] == default["task"] and config["source_hashes"] == default["source_hashes"]


def test_profile_sets_identical_direct_and_reviewed_shell_environment(tmp_path, monkeypatch):
    base, capsule = tmp_path / "base", tmp_path / "active"
    base.mkdir()
    local.make_capsule(base, capsule, "tempdir")
    monkeypatch.setenv("DASK_DATAFRAME__QUERY_PLANNING", "outside")
    box = local.Workspace(tmp_path, capsule, dask_array=True)
    command = 'printf "%s" "$DASK_DATAFRAME__QUERY_PLANNING"'
    result = box.execute(command)
    assert result["exit_code"] == 0 and result["stdout"] == "False", result
    with box.stage(box, command) as (reviewed, diff, _):
        assert reviewed == result and not diff
    assert local.Workspace(tmp_path, capsule).execute(command)["stdout"] == ""
