"""Compare two already-generated release bundles without running a model."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from zipfile import ZipFile


def load(directory):
    plans = {}
    with (directory / "output.csv").open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            plans[row["case_id"]] = row
    with ZipFile(directory / "code.zip") as archive:
        verdicts = {}
        with archive.open("evaluation/scored_traces.jsonl") as trace:
            for line in trace:
                record = json.loads(line)
                verdicts[record["case_id"]] = record["evaluation"]
    assert set(plans) == set(verdicts)
    return plans, verdicts


def funding(row):
    return {
        "allocations": sorted((x["ad_variant_id"], x["scope"]["scope_id"], x["allocation_usd"])
                              for x in json.loads(row["allocations_json"])),
        "unallocated": float(row["unallocated_budget_usd"]),
    }


def compare(before, after):
    baseline, baseline_eval = load(before)
    candidate, candidate_eval = load(after)
    assert list(baseline) == list(candidate)
    moves = []
    differences = Counter()
    for cid, old in baseline.items():
        new = candidate[cid]
        if funding(old) != funding(new):
            moves.append({"case_id": cid, "before": funding(old), "after": funding(new)})
        for field in old:
            if field != "case_id" and old[field] != new[field]:
                differences[field] += 1
    return {
        "cases": len(candidate),
        "funding_changes": moves,
        "changed_output_fields": differences,
        "previous_verdicts": Counter(x["verdict"] for x in baseline_eval.values()),
        "new_verdicts": Counter(x["verdict"] for x in candidate_eval.values()),
        "verdict_changes": [{"case_id": c, "before": baseline_eval[c]["verdict"],
                             "after": candidate_eval[c]["verdict"]}
                            for c in candidate if baseline_eval[c]["verdict"] != candidate_eval[c]["verdict"]],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    result = compare(args.baseline, args.candidate)
    args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result, indent=2))
