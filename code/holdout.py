"""Select a reproducible stratified review set from requests alone."""
import csv
import json
import random
import re
from pathlib import Path

SEED = 92741
STRATA = {
    "test feasibility": r"per arm|signed timeline|signed test inventory",
    "signed creative": r"signed.*(?:placement|handoff)|placement approval requires|portion that actually ran|report both completed arms",
    "benchmark transfer": r"benchmark|reference extract",
    "completed comparisons": r"completed test|finished test|a/b report|assigned-arm readout|credits a single creative",
    "pending or revised": r"settled count of zero|at least \d+ confirmed|pending|supersedes|reconciled",
    "budget and capacity": r"shared cap|no partial blocks|full-budget alternatives|spend ceiling|applicable caps",
}


def select(dataset, seed=SEED):
    with (dataset / "marketing_requests.csv").open(encoding="utf-8-sig", newline="") as source:
        requests = sorted(csv.DictReader(source), key=lambda case: case["case_id"])
    rng = random.Random(seed)
    used = set()
    result = []
    for stratum, pattern in STRATA.items():
        pool = [case for case in requests if case["case_id"] not in used
                and re.search(pattern, case["question"], re.I)]
        for case in rng.sample(pool, 6):
            used.add(case["case_id"])
            result.append({"stratum": stratum, **case})
    return result


if __name__ == "__main__":
    print(json.dumps(select(Path("dataset")), indent=2, ensure_ascii=True))

