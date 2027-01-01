"""Replay the preserved planner and checker over the saved 490 traces. No model calls.

Needs the local dataset/. Prints aggregate counts only.
"""
import csv
import json
import sys
import tempfile
from collections import Counter

from build import BASE, ROOT, funding, load_snapshot

RUN = ROOT / BASE / "quality" / "run1"


def main():
    sys.dont_write_bytecode = True
    csv.field_size_limit(10 ** 8)
    with tempfile.TemporaryDirectory() as folder:
        load_snapshot(folder)
        from evaluator import evaluate
        from evidence import Evidence
        from planner import allocate, candidates

        evidence = Evidence(ROOT / "dataset")
        with (ROOT / "dataset" / "marketing_requests.csv").open(encoding="utf-8-sig", newline="") as stream:
            cases = {r["case_id"]: r for r in csv.DictReader(stream)}
        with (RUN / "output.csv").open(encoding="utf-8", newline="") as stream:
            plans = {r["case_id"]: {k: json.loads(v) if k.endswith("_json") else v for k, v in r.items()}
                     for r in csv.DictReader(stream)}
        saved_funding = funding(RUN / "output.csv")
        counts, funding_match, verdict_match = Counter(), 0, 0
        with (RUN / "scored_traces.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                trace = json.loads(line)
                key = trace["evaluation"]["case_id"]
                case, plan = cases[key], plans[key]
                plan["unallocated_budget_usd"] = float(plan["unallocated_budget_usd"])
                observed = trace.get("production_observations", [])
                production = ({(o["scope_id"], o["ad_id"]) for o in observed if o["cleared"]}
                              if observed else None)
                options = candidates(case, list(evidence.performance(case)),
                                     trace.get("placement_selection"), production)
                allocations, balance = allocate(case, options)
                replayed = (sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])
                                   for a in allocations), balance)
                funding_match += replayed == saved_funding[key]
                verdict = evaluate(case, plan, trace, evidence)["verdict"]
                counts[verdict] += 1
                verdict_match += verdict == trace["evaluation"]["verdict"]
        sys.path.remove(folder)
    print(f"Funding identical: {funding_match}/500. Verdicts identical: {verdict_match}/500. "
          f"Replayed: pass {counts['pass']}, review {counts['review']}, fail {counts['fail']}.")
    if funding_match != 500 or verdict_match != 500:
        raise SystemExit("FAIL: replay differs from the saved run")


if __name__ == "__main__":
    main()
