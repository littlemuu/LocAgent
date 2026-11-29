"""Run the frozen holdout50 R0/R1 pair with the self-developed repair harness."""

import argparse
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from bindings import CONFIG, HOME, DockerSandbox, image_name, inspect_image
from context import Options
from guided_docker import GuidedDockerSandbox
from repair_guidance import RepairGuidance
from locagent_e2e.common import encoded, write_json
from locagent_e2e.ledger import BudgetStop
from locagent_e2e.transport import LiveTransport
from loop import Tools, run
from phase6_ledger import NANO, Phase6Ledger, confirmed_cost
from retrieval import Locator
from scope import check_credentials, docker_socket, require_cloud


REPO = HOME.parent
HOLDOUT = HOME / "runs/phase5/holdout50"
HISTORY = REPO / "holdout50-final-run-20261117"
RULES_SHA = "342c0fbe0f3a91f85d3ce4ca78c4cee53119d29f9d52d7bf285f548847c189ba"
IDS_SHA = "5226d5870987a2f9d161b98077aa64788f6e3426d1cea326385694c47922acd6"
PUBLIC_SHA = "2147a2bec5638c37901beae64ca9ba3c534398bc924b22dcae8b7bdf5897b7dc"
CANDIDATES_SHA = "af9adc2b5dee5859ed6c38201c2104236a3857bd903bfb24bb8ac8b50a6d0751"
IMAGES_SHA = "6bcc46f8280166ebc514add21e4ffddb540b9fb2dc1f3ad719a1dcb19264abe5"
ARMS = ("R0", "R1")
BUDGET = CONFIG["coding"]
MISMATCH = {
    "matplotlib__matplotlib-24637",
    "matplotlib__matplotlib-26342",
    "sympy__sympy-13877",
}


def verified_bytes(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"Frozen input changed: {path}")
    return raw


def frozen_inputs():
    rules = json.loads(verified_bytes(HOLDOUT.parent / "holdout-rules.json", RULES_SHA))
    for relative, expected in rules["files"].items():
        verified_bytes(REPO / relative, expected)

    ids = verified_bytes(HISTORY / "data/ids.txt", IDS_SHA).decode().splitlines()
    public = json.loads(verified_bytes(HOLDOUT / "public.json", PUBLIC_SHA))
    candidate_path = HOLDOUT / f"candidates-{CANDIDATES_SHA}.json"
    rankings = json.loads(verified_bytes(candidate_path, CANDIDATES_SHA))
    records = json.loads(verified_bytes(HISTORY / "delivery/image-digests-and-cleanup.json", IMAGES_SHA))
    images = {row["instance_id"]: row for row in records}
    if not (len(ids) == len(set(ids)) == len(records) == 50 and
            ids == [row["instance_id"] for row in public] == list(rankings) and set(ids) == set(images)):
        raise ValueError("Frozen holdout50 membership mismatch")

    candidates = {}
    for identifier, row in zip(ids, public):
        if set(row) != {"instance_id", "repo", "base_commit", "problem_statement"}:
            raise ValueError(f"Unexpected public fields for {identifier}")
        d = rankings[identifier]["D"]
        if d["status"] != "completed" or not d["files"]:
            raise ValueError(f"Missing frozen D candidates for {identifier}")
        candidates[identifier] = {key: d[key] for key in ("files", "functions")}
    return public, candidates, images


def check_images(history):
    docker_socket()
    images = {}
    for identifier, expected in history.items():
        image = inspect_image("docker", image_name(identifier))
        digest_match = set(image["repo_digests"]).intersection(expected["repo_digests"])
        if image["id"] != expected["id"] and not digest_match:
            raise ValueError(f"Unexpected official image digest for {identifier}")
        images[identifier] = image
    return images


class OpeningLocator(Locator):
    def __init__(self, task, box, scratch, candidates):
        super().__init__(task, box, scratch)
        self.candidates = candidates

    def localize(self, issue, *, opening=False):
        if opening:
            return self.candidates
        return super().localize(issue)


class CodingTransport(LiveTransport):
    episode_token_stop = False

    def exchange(self, payload):
        prompt = sum(record["usage"]["prompt_tokens"] for record in self.records)
        completion = sum(record["usage"]["completion_tokens"] for record in self.records)
        input_bound = len(encoded(payload)) + 4096
        if (prompt + input_bound > BUDGET["input_tokens"] or
                completion + payload["max_tokens"] > BUDGET["output_tokens"]):
            self.episode_token_stop = True
            raise BudgetStop("episode_token_budget")
        return super().exchange(payload)


def run_episode(task, arm, candidate, image, out, credentials, ledger, *, options=None,
                observe_repeats=False, repair_guidance=False):
    identifier = task["instance_id"]
    episode = out / arm / identifier
    episode.mkdir(parents=True, exist_ok=False)
    first_call = len(ledger.read()["calls"])
    transport = CodingTransport(credentials, ledger, episode / "wire", f"{identifier}:{arm}")
    box_type = GuidedDockerSandbox if repair_guidance else DockerSandbox
    box = box_type(image["id"], task["base_commit"])
    try:
        box.start()
        with TemporaryDirectory() as scratch, (episode / "session.jsonl").open("x+") as log:
            locator = OpeningLocator(task, box, Path(scratch), candidate)
            started = monotonic()
            if options is None:
                options = Options(prelocalize=arm == "R1")
            status = run(task, transport, Tools(box, locator), BUDGET["max_requests"], log,
                         options, observe_progress=True, observe_repeats=observe_repeats,
                         guidance=RepairGuidance() if repair_guidance else None)
            elapsed = monotonic() - started
            log.seek(0)
            for last_event in log:
                pass
            steps = json.loads(last_event)["step"]
        if transport.episode_token_stop:
            status = "budget_exhausted"
        patch = box.patch()
        write_json(episode / "prediction.json", {
            "instance_id": identifier,
            "model_name_or_path": f"locagent-harness-{CONFIG['model']}-{arm}",
            "model_patch": patch,
        })
        calls = ledger.read()["calls"][first_call:]
        received = [call for call in calls if call["status"] == "received"]
        usage_keys = ("prompt_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "completion_tokens")
        write_json(episode / "metrics.json", {
            "instance_id": identifier, "arm": arm, "steps": steps,
            "requests": len(calls), "confirmed_requests": len(received),
            "elapsed_seconds": elapsed, "patch_generated": bool(patch.strip()),
            "usage": {key: sum(c["usage"][key] for c in received) for key in usage_keys},
            "settled_nanocny": sum(c["settled_nanocny"] for c in received),
            "all_miss_peak_nanocny": sum(c["all_miss_peak_nanocny"] for c in received),
        })
        write_json(episode / "result.json", {
            "status": status,
            "settled_requests": len(received),
            "image": image,
            "base_commit": task["base_commit"],
            "patch_context_mismatch": identifier in MISMATCH,
        })
        return status
    finally:
        box.close()


def run_batch(tasks, candidates, images, out, credentials, limit, *, smoke=False, repair_guidance=False):
    # Creating the root exclusively also prevents concurrent runs sharing a ledger.
    out.mkdir(parents=True, exist_ok=False)
    ledger = Phase6Ledger(out / "ledger.json", limit, smoke=smoke)
    extra = {"repair_guidance": True} if repair_guidance else {}
    write_json(out / "plan.json", {
        "rules_sha256": RULES_SHA,
        "candidates_sha256": CANDIDATES_SHA,
        "coding_budget": BUDGET,
        "instances": [t["instance_id"] for t in tasks],
        "arms": ARMS,
        "smoke": smoke,
        **extra,
    })
    for number, task in enumerate(tasks, 1):
        identifier = task["instance_id"]
        for arm in ARMS:
            opening = candidates[identifier] if arm == "R1" else None
            status = run_episode(task, arm, opening, images[identifier], out, credentials, ledger, **extra)
            print(identifier, arm, status, flush=True)
            stopped = ledger.read()["stopped"]
            if status == "ledger_stop" or stopped:
                raise SystemExit(f"Shared ledger stopped: {stopped or status}")
        if number == 10 and confirmed_cost(ledger.read()) > 6 * NANO:
            ledger.stop("checkpoint_mean_above_0_3_cny")
            raise SystemExit("Stopped after 10 pairs: mean settlement exceeded ¥0.30 per episode.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-inputs", action="store_true", help="Only check local frozen inputs")
    mode.add_argument("--check-images", action="store_true", help="Only inspect local Docker images on x86 Linux")
    mode.add_argument("--check-smoke-images", action="store_true", help="Inspect the first two cached amd64 images")
    mode.add_argument("--smoke", action="store_true", help="Only run the first two frozen pairs on local Docker")
    mode.add_argument("--run", action="store_true", help="Run the authorized paid experiment on x86 Linux")
    parser.add_argument("--credentials", type=Path, help="Path to a regular 0600 dotenv file")
    parser.add_argument("--limit-cny", type=Decimal)
    parser.add_argument("--repair-guidance", action="store_true", help="Opt in to repair reminders and session scratch")
    parser.add_argument("--output", type=Path, help="A new directory for the shared ledger and both arms")
    args = parser.parse_args()
    tasks, candidates, history = frozen_inputs()
    if args.check_inputs:
        print(f"Verified frozen inputs for {len(tasks)} holdout50 instances.")
        return
    if args.run or args.check_images:
        require_cloud()
    if args.run or args.smoke:
        if not (args.credentials and args.output and args.limit_cny == 40):
            parser.error("Running requires --credentials, --output and --limit-cny 40")
        check_credentials(args.credentials)
    if args.smoke or args.check_smoke_images:
        tasks = tasks[:2]
    images = check_images({task["instance_id"]: history[task["instance_id"]] for task in tasks})
    if args.check_images or args.check_smoke_images:
        print(f"Verified {len(images)} cached official amd64 images.")
        return
    run_batch(tasks, candidates, images, args.output, args.credentials, args.limit_cny,
              smoke=args.smoke, repair_guidance=args.repair_guidance)


if __name__ == "__main__":
    main()
