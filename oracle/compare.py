"""Compare the preserved planner and checker with the brute-force oracle.

    python -B oracle/compare.py

Reads the pinned code snapshot in memory-backed temp files. No dataset, model or network use.
"""
import hashlib
import io
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

import oracle
from fixtures import FIXTURES

SNAPSHOT = Path(__file__).resolve().parent.parent / "submission-quality" / "code.zip"
SNAPSHOT_SHA = "f55384a343da"
AS_OF = "2030-03-05"


def load_snapshot(folder):
    data = SNAPSHOT.read_bytes()
    if hashlib.sha256(data).hexdigest()[:12] != SNAPSHOT_SHA:
        raise SystemExit("Snapshot changed; results would not describe the saved variant")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.endswith(".py") and "/" not in name:
                (Path(folder) / name).write_bytes(archive.read(name))
    sys.path.insert(0, folder)


def adapt(problem):
    """Express an oracle problem in the record shapes the preserved code reads."""
    question = "Invented."
    if problem["group"]:
        (first, second), cap = problem["group"]
        # The only phrasing the preserved parser recognises for a cap across ads.
        question += (f" Shared cap covers {first} and {second} together."
                     f" The shared cap published and effective on 2030-03-01 was ${cap}.")
    case = dict(case_id="toy_case", campaign_id="toy", as_of=AS_OF, question=question,
                budget_usd=str(problem["budget"]), incentive_cost_usd="0", outcome_value_usd="0",
                objective="cost_per_confirmed_outcome", success_event="toy_signup",
                secondary_metric="complaint_rate", secondary_operator="<=",
                secondary_limit_pct=str(problem["limit_pct"]), decision_deadline="2030-03-20")
    rows = []
    for i, o in enumerate(problem["options"]):
        eligible = o["location"] in problem["locations"]
        report = dict(reported_on="2030-03-02", settles_on="2030-03-02")
        rows.append({
            "scope": {"scope_id": o["location"], "eligible": eligible, "region": o["location"],
                      "max_spend_usd": problem["locations"].get(o["location"], problem["budget"])},
            "delivery": {"delivery_id": f"delivery_{i}", "delivery_date": "2030-03-01",
                         "spend_usd": o["spend"], "ad_id": o["ad"]},
            "ad": {"ad_id": o["ad"], "ad_source": "campaign", "media_path": f"toy_{o['ad']}.png",
                   "ad_copy": "Invented", "cta": "Learn more"},
            "limit": {"limit_id": f"limit_{i}", "max_spend_usd": o["cap"], "remaining_capacity": None,
                      "reported_on": "2030-03-01", "reason": "Standard approval"},
            "outcome": dict(report, report_id=f"outcome_{i}", count=o["outcomes"]) if o["reported"] else None,
            "secondary": dict(report, report_id=f"review_{i}", numerator=o["complaints"],
                              denominator=o["reviewed"]) if o["reported"] else None,
            "reference_only": False, "routing_audit": None, "funnel": [], "other_outcomes": [],
            "segments": [], "tests": [],
        })
    return case, rows


class ToyEvidence:
    path = Path(".")

    def __init__(self, rows):
        self.rows = rows

    def performance(self, case):
        return self.rows

    def brief(self, campaign):
        return "toy_brief", ""


def run(problem):
    """Return the planner's plan and, for every grid plan, (oracle category, checker verdict)."""
    from evaluator import evaluate
    from planner import allocate, candidates, decision_metric

    case, rows = adapt(problem)
    options = list(candidates(case, rows))
    allocations, _balance = allocate(case, options)
    keys = [(o["location"], o["ad"]) for o in problem["options"]]
    chosen = {(a["scope"]["scope_id"], a["ad_variant_id"]): a["allocation_usd"] for a in allocations}
    if set(chosen) - set(keys):
        raise AssertionError("Planner funded an unknown option")
    if any(v % oracle.STEP for v in chosen.values()):
        raise AssertionError("Planner amount is off the grid")
    planned = tuple(int(chosen.get(k, 0)) for k in keys)

    refs = {"toy_brief", "toy_case"}
    for row in rows:
        refs.update([row["scope"]["scope_id"], row["ad"]["ad_id"], row["ad"]["media_path"],
                     row["delivery"]["delivery_id"], row["limit"]["limit_id"]])
        refs.update(row[k]["report_id"] for k in ("outcome", "secondary") if row[k])
    metrics = [decision_metric(case, o) for o in options]
    trace = dict(evidence=rows, brief="toy_brief", model_errors=[])
    evidence = ToyEvidence(rows)

    best = oracle.value(problem, oracle.solve(problem))
    results = {}
    for amounts in oracle.grid(problem):
        if not oracle.feasible(problem, amounts):
            category = "infeasible"
        else:
            category = "optimal" if oracle.value(problem, amounts) == best else "suboptimal"
        plan = dict(
            allocations_json=[{"ad_variant_id": ad, "scope": {"scope_id": scope}, "allocation_usd": a}
                              for (scope, ad), a in zip(keys, amounts) if a],
            unallocated_budget_usd=problem["budget"] - sum(amounts), comparisons_json=[],
            decision_metrics_json=metrics, evidence_refs_json=[{"source_id": x} for x in sorted(refs)])
        try:
            verdict = evaluate(case, plan, trace, evidence)["verdict"]
        except TypeError:
            verdict = "crash"
        results[amounts] = category, verdict
    return planned, results


def main():
    sys.dont_write_bytecode = True
    with tempfile.TemporaryDirectory() as folder:
        load_snapshot(folder)
        print(f"Snapshot sha256 {SNAPSHOT_SHA}\n")
        totals = Counter()
        for name, problem in FIXTURES.items():
            best = oracle.solve(problem)
            if best != problem["expect"]:
                raise SystemExit(f"FAIL {name}: oracle {best} differs from hand answer {problem['expect']}")
            planned, results = run(problem)
            counts = Counter(results.values())
            totals.update(counts)
            print(f"{name}: oracle {best} = {float(oracle.value(problem, best)):g} outcomes; "
                  f"planner {planned} = {float(oracle.value(problem, planned)):g} "
                  f"[{results[planned][0]}, checker {results[planned][1]}"
                  f"{'' if planned == best else ', DIFFERS'}]; checker on the best plan: {results[best][1]}")
        sys.path.remove(folder)
    print(f"\nAll {sum(totals.values())} enumerated plans (oracle category, checker verdict):")
    for (category, verdict), count in sorted(totals.items()):
        print(f"  {category:<10} {verdict:<6} {count}")


if __name__ == "__main__":
    main()
