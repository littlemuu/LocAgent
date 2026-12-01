"""Reproduce the existing Loc-Bench multistep20 draw using only split metadata."""

import argparse
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
COHORT_FILE = Path(__file__).with_name("cohort.json")
POOL = "locagent-harness/locbench-memory-metadata.json"
HOLDOUT_IDS = "freezes/holdout-v1/ids.txt"
POOL_SHA256 = "32b16c7fb918553a0da3864ddc328a4826f58b2b0ba1c4ac1e56a755c851c4fe"
HOLDOUT_SHA256 = "5226d5870987a2f9d161b98077aa64788f6e3426d1cea326385694c47922acd6"
SCORER_SHA256 = "1be9d27098e14d90f23d6800f1c586dea48cd5a09e6b4349f0a42ccde9c8563a"
# Frozen by eval_locbench_multistep.py before this router study.
COHORT_SHA256 = "ee86d3b3c66bc03ed0439dfdc035cf01c6fb11738c5a3010c0b5183619eddaa8"
SEED = "context-replay-v1"


def locked_bytes(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"Split metadata digest mismatch: {path.name}")
    return data


def build_cohort(asset_root: Path) -> dict:
    pool = [row["instance_id"] for row in json.loads(locked_bytes(asset_root / POOL, POOL_SHA256))]
    holdout = locked_bytes(asset_root / HOLDOUT_IDS, HOLDOUT_SHA256).decode().splitlines()
    excluded = {ident.casefold() for ident in holdout}
    if len(pool) != 78 or len({ident.casefold() for ident in pool}) != 78:
        raise ValueError("Expected 78 unique Loc-Bench IDs")
    if len(holdout) != 50 or len(excluded) != 50:
        raise ValueError("Expected 50 unique holdout IDs")
    eligible = [ident for ident in pool if ident.casefold() not in excluded]
    selected = sorted(eligible, key=lambda ident: hashlib.sha256(f"{SEED}/{ident}".encode()).digest())[:20]
    overlap = len({ident.casefold() for ident in selected} & excluded)
    digest = hashlib.sha256("".join(f"{ident}\n" for ident in selected).encode()).hexdigest()
    if digest != COHORT_SHA256 or overlap:
        raise ValueError("The draw diverged from the frozen Loc-Bench multistep20 cohort")
    return {
        "dataset": "Loc-Bench",
        "pool_path": POOL,
        "pool_sha256": POOL_SHA256,
        "pool_count": len(pool),
        "eligible_count": len(eligible),
        "holdout_ids_path": HOLDOUT_IDS,
        "holdout_ids_sha256": HOLDOUT_SHA256,
        "holdout_unique_count": len(excluded),
        "seed": SEED,
        "sampling": "Exclude holdout IDs case-insensitively; ascending SHA-256(UTF-8(seed + '/' + instance_id)); first 20",
        "selected_count": len(selected),
        "holdout_overlap_count": overlap,
        "ordered_ids_sha256": digest,
        "instance_ids": selected,
    }


def verify_cohort(asset_root: Path = ROOT) -> list[str]:
    cohort = build_cohort(asset_root)
    if cohort != json.loads(COHORT_FILE.read_bytes()):
        raise ValueError("Committed cohort differs from the reproduced draw")
    return cohort["instance_ids"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-root", type=Path, default=ROOT)
    parser.add_argument("--write", action="store_true", help="Regenerate the adjacent cohort.json")
    args = parser.parse_args()
    if args.write:
        cohort = build_cohort(args.asset_root)
        COHORT_FILE.write_text(json.dumps(cohort, indent=2) + "\n", encoding="utf-8")
    ids = verify_cohort(args.asset_root)
    print(f"Verified {len(ids)} paired Loc-Bench IDs, 0 overlaps with 50 frozen holdout IDs")


if __name__ == "__main__":
    main()
