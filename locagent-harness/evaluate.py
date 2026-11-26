"""Validate the pinned SWE-bench install and delegate grading to its run_instance."""
import argparse
from importlib.metadata import distribution
import json
import os
from pathlib import Path
from uuid import uuid4

from bindings import HOME, CONFIG, image_name, inspect_image
from locagent_e2e.common import write_json
from locagent_e2e.evaluation import evaluate, spec_for
from run import development
from scope import PRIMARY, BACKUP, require_cloud, docker_socket

COMMIT = "d83e1001739f4d96add351d9ec0d56f4594a0d82"
SHA256 = "c5be730adf22e403f3e350e1ea81810576a1443eda76ec98f39896d26c1cdcdf"


def verify_install():
    dist = distribution("swebench")
    provenance = json.loads(dist.read_text("direct_url.json") or "{}")
    url = "https://codeload.github.com/SWE-bench/SWE-bench/tar.gz/" + COMMIT
    if not (CONFIG["harness_commit"] == COMMIT and dist.version == "3.0.0" and provenance.get("url") == url
            and provenance.get("archive_info", {}).get("hashes", {}).get("sha256") == SHA256):
        raise RuntimeError("Expected frozen SWE-bench archive; see docs/evaluation.md")
    from swebench.harness.run_evaluation import run_instance
    return run_instance.__module__


def verify_image(identifier):
    spec = spec_for(identifier)
    if spec.platform not in ("linux/x86_64", "linux/amd64") or spec.instance_image_key != image_name(identifier):
        raise RuntimeError("Frozen TestSpec/image mismatch")
    image = inspect_image("docker", spec.instance_image_key)
    return {"official_platform": spec.platform, "image": image}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", type=Path, nargs="?")
    parser.add_argument("--site", choices=["local", "local-pilot", "local-phase3", "cloud"], default="local")
    parser.add_argument("--check", action="store_true", help="Validate environment and primary image only")
    args = parser.parse_args()
    if args.site == "cloud":
        require_cloud()
    if not (args.check ^ bool(args.predictions)):
        parser.error("Select either --check or a predictions.jsonl")
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", DOCKER_DEFAULT_PLATFORM="linux/amd64")
    root = HOME / "runs/phase2" / ("local-amd64" if args.site != "cloud" else "cloud") / "evaluations" / uuid4().hex
    paired = args.site in ("local-pilot", "local-phase3")
    if args.site == "local-phase3" and args.check:
        parser.error("Supply a phase-three condition predictions.jsonl")
    if paired and args.predictions:
        pilot = HOME / "runs/phase2/local-amd64/pilot"
        arm_path = args.predictions.resolve().parent
        allowed_dirs = (pilot / "locagent", pilot / "no-locagent")
        if args.site == "local-phase3":
            from phase3_pilot import ROOT, CONDITIONS
            allowed_dirs = tuple(ROOT / condition for condition in CONDITIONS)
        if arm_path not in allowed_dirs:
            parser.error("Expected predictions in one of the two local pilot arm directories")
        root = arm_path / "evaluations" / root.name
    root.mkdir(parents=True)
    print(root, flush=True)
    try:
        module = verify_install()
        endpoint = docker_socket()
        import docker
        client = docker.DockerClient(base_url=endpoint, timeout=10)
        try:
            if not client.ping():
                raise RuntimeError("Docker SDK ping failed")
        finally:
            client.close()
        if args.check:
            write_json(root / "preflight.json", dict(commit=COMMIT, sha256=SHA256,
                       docker_sdk_ping=True, entrypoint=module + ".run_instance", **verify_image(PRIMARY)))
            return
        allowed = development()
        rows = [json.loads(line) for line in args.predictions.read_text().splitlines()]
        ids = [row["instance_id"] for row in rows]
        if not ids or len(ids) != len(set(ids)) or not set(ids) <= allowed.keys():
            raise ValueError("Expected unique dev24 predictions")
        if args.site == "local" and (len(ids) != 1 or ids[0] not in (PRIMARY, BACKUP)):
            raise ValueError("Local evaluation is limited to the fixed smoke case")
        if paired:
            from pilot import IDS
            if not set(ids) <= set(IDS):
                raise ValueError("Local pilot is limited to the five fixed cases")
        failures = []
        for row in rows:
            if row["model_name_or_path"] != "locagent-harness-deepseek-flash" or not isinstance(row["model_patch"], str):
                raise ValueError("Expected a live harness prediction")
            if paired:
                previous = root.parent.glob(f"*/{row['instance_id']}/evaluation.json")
                def reusable(path):
                    result = json.loads(path.read_text())
                    return (result.get("status") == "completed" and result.get("harness_commit") == COMMIT
                            and (path.parent / result["report_path"]).is_file()
                            and json.loads((path.parent / "prediction.json").read_text()) == row)
                if any(reusable(path) for path in previous):
                    continue
            case = root / row["instance_id"]
            case.mkdir()
            write_json(case / "image.json", verify_image(row["instance_id"]))
            path = case / "prediction.json"
            write_json(path, row)
            result = evaluate(row["instance_id"], path, case, docker_host=endpoint, formal=True)
            if result["status"] != "completed":
                if not paired:
                    raise RuntimeError(f"Official evaluator did not complete; inspect {case}")
                failures.append(row["instance_id"])
                continue
            print(case / result["report_path"], flush=True)
        if failures:
            raise RuntimeError("Missing official report: " + ", ".join(failures))
    except Exception as exc:
        write_json(root / "failure.json", dict(error=type(exc).__name__, detail=str(exc)))
        raise


if __name__ == "__main__":
    main()
