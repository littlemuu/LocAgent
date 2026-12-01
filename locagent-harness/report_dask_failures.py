"""Rebuild the numeric appendix from the audited Dask, Dev24 and Loc-Bench journals."""
import argparse
import json
from pathlib import Path

from replay_dask_failures import analyze_dask
from replay_development_failures import analyze_development
from replay_repair_guidance import replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True,
                        help="original checkout's locagent-harness/runs directory")
    args = parser.parse_args()
    diagnosis = Path(__file__).resolve().parents[1] / "docs/interactive-diagnosis-rounds.json"
    dask = analyze_dask(args.runs, diagnosis)
    replays = []
    for item in json.loads(diagnosis.read_bytes())["sessions"]:
        name = item["session"]
        row = replay(args.runs / (name + ".jsonl"), item["journal_sha256"])
        if row["repeated_rounds"] != dask["sessions"][name]["hits"]["repeat_probe"]:
            raise ValueError(f"Disagreement between audit and guard replay: {name}")
        replays.append(row)
    development = analyze_development(args.runs)
    print(json.dumps(dict(replay=replays, dask=dask, development=development),
                     indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
