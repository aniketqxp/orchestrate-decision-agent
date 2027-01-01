"""Build the offline exhibit from the preserved 490-pass snapshot and saved reports.

Scenario inputs are invented. No challenge row, brief, media or case ID is written
to the page; saved reports are read only to count verdicts.
"""
import copy
import csv
import hashlib
import io
import itertools
import json
import re
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SNAPSHOT = ROOT / "submission-quality" / "code.zip"
SNAPSHOT_SHA = "f55384a343da"
BASE = ".kaggle-orchestrate-release"
VARIANTS = [  # label, directory holding evaluation.md, output.csv, code.zip
    ("Baseline (no model calls)", "baseline_eval", "baseline_run.csv", None),
    ("First GPU snapshot (root output.csv)", ".kaggle-orchestrate/results-v2", None, None),
    ("V2 run 3", ".kaggle-orchestrate-v2/run3", None, None),
    ("Release run 2", f"{BASE}/run2", None, None),
    ("Release run 3", f"{BASE}/run3", None, None),
    ("Release run 6", f"{BASE}/run6", None, None),
    ("Release run 8", f"{BASE}/run8", None, None),
    ("Quality run 1 (reported 490)", f"{BASE}/quality/run1", None, None),
]
BUDGETS, LIMITS = [80, 150, 300], [3, 5, 8]
DATES = {"early": "2030-03-05", "late": "2030-03-12"}
RULES = ["none", "unverified"]


def sha(data):
    return hashlib.sha256(data).hexdigest()[:12]


def load_snapshot(target):
    data = SNAPSHOT.read_bytes()
    if sha(data) != SNAPSHOT_SHA:
        raise SystemExit(f"Snapshot changed: expected {SNAPSHOT_SHA}, found {sha(data)}")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if re.fullmatch(r"[a-z_]+\.py", name):
                (Path(target) / name).write_bytes(archive.read(name))
    sys.path.insert(0, str(target))


def invented_rows(rule, as_of):
    scopes = {"north": (True, 120), "south": (True, 100), "west": (False, 100)}
    # ad, scope, spend, outcomes, complaints, reviewed, report publication date
    specs = [("A", "north", 60, 12, 2, 100, "2030-03-04"),
             ("B", "south", 50, 15, 7, 100, "2030-03-04"),
             ("A", "south", 40, 5, 4, 100, "2030-03-04"),
             ("C", "north", 30, 14, 1, 100, "2030-03-10"),
             ("B", "west", 45, 11, 1, 100, "2030-03-04")]
    rows = []
    for index, (ad, scope, spend, count, bad, seen, published) in enumerate(specs, 1):
        eligible, cap = scopes[scope]
        visible = published <= as_of
        report = dict(reported_on=published, settles_on=published)
        rows.append({
            "scope": {"scope_id": scope, "eligible": eligible, "max_spend_usd": cap, "region": scope},
            "delivery": {"delivery_id": f"delivery_{index}", "delivery_date": "2030-03-01",
                         "spend_usd": spend, "ad_id": f"ad_{ad}"},
            "ad": {"ad_id": f"ad_{ad}", "ad_source": "campaign", "media_path": f"demo_{ad}.png",
                   "ad_copy": f"Invented creative {ad}", "cta": "Learn more"},
            "reference_only": False,
            "limit": {"limit_id": f"limit_{index}", "max_spend_usd": None, "remaining_capacity": None,
                      "reported_on": "2030-03-01",
                      "reason": "Signed trafficking handoff requires a visual cue" if rule == "unverified"
                      else "Standard approval"},
            "outcome": dict(report, report_id=f"outcome_{index}", count=count) if visible else None,
            "secondary": dict(report, report_id=f"review_{index}", numerator=bad,
                              denominator=seen) if visible else None,
            "routing_audit": None, "funnel": [], "other_outcomes": [], "segments": [], "tests": [],
        })
    return rows


class InventedEvidence:
    def __init__(self, rows):
        self.rows, self.path = rows, HERE

    def performance(self, case):
        return self.rows

    def brief(self, campaign):
        return "invented_brief", ""


def citations(rows):
    ids = {"invented_brief", "demo_case"}
    for row in rows:
        ids.update([row["scope"]["scope_id"], row["ad"]["ad_id"], row["ad"]["media_path"],
                    row["delivery"]["delivery_id"], row["limit"]["limit_id"]])
        ids.update(row[k]["report_id"] for k in ("outcome", "secondary") if row[k])
    return [{"source_id": x} for x in sorted(ids)]


def run_scenario(budget, limit, date, rule):
    from evaluator import evaluate
    from planner import allocate, candidates, decision_metric

    case = dict(case_id="demo_case", campaign_id="demo", as_of=DATES[date], question="Invented request.",
                budget_usd=str(budget), incentive_cost_usd="0", outcome_value_usd="0",
                objective="cost_per_confirmed_outcome", success_event="demo_signup",
                secondary_metric="complaint_rate", secondary_operator="<=",
                secondary_limit_pct=str(limit), decision_deadline="2030-03-20")
    rows = invented_rows(rule, DATES[date])
    handoff = "" if rule == "unverified" else None
    options = list(candidates(case, rows, handoff))
    allocations, balance = allocate(case, options)
    plan = dict(allocations_json=allocations, unallocated_budget_usd=balance, comparisons_json=[],
                decision_metrics_json=[decision_metric(case, o) for o in options],
                evidence_refs_json=citations(rows))
    trace = dict(evidence=rows, brief="invented_brief", placement_selection=handoff,
                 placement_observations=[], model_errors=[])
    evidence = InventedEvidence(rows)
    verdict = evaluate(case, plan, trace, evidence)

    # Negative control: force money onto a rejected option and re-run the checker.
    control = None
    # Unscored options are skipped: the preserved checker raises TypeError on them (see README).
    rejected = next((o for o in options if o["reason"] and o["scope"]["eligible"]
                     and o["score"] is not None), None)
    if rejected:
        forced = copy.deepcopy(plan)
        scope, ad = rejected["key"]
        forced["allocations_json"] = [{"ad_variant_id": ad, "scope": {"scope_id": scope},
                                       "allocation_usd": 10.0}]
        forced["unallocated_budget_usd"] = budget - 10
        result = evaluate(case, forced, trace, evidence)
        control = dict(ad=ad, scope=scope, verdict=result["verdict"],
                       issue=next((i for i in result["issues"] if i.startswith("Unsupported allocation")), ""))

    funded = {(a["scope"]["scope_id"], a["ad_variant_id"]): a["allocation_usd"] for a in allocations}
    table = [dict(ad=o["key"][1], scope=o["key"][0], cpa=o["stats"]["cpa"], rate=o["stats"]["rate"],
                  funded=funded.get(o["key"], 0), reason=o["reason"]) for o in options]
    return dict(table=table, unallocated=balance, verdict=verdict["verdict"],
                why=verdict["issues"] + verdict["review"], control=control)


def verdicts(path):
    text = path.read_text(encoding="utf-8")
    return dict(re.findall(r"^\| (case_\d+) \| (\w+) \|", text, re.M)), text


def funding(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return {r["case_id"]: (sorted((a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])
                                      for a in json.loads(r["allocations_json"])),
                               float(r["unallocated_budget_usd"]))
                for r in csv.DictReader(stream)}


def saved_metrics():
    csv.field_size_limit(10 ** 8)
    ledger, by_label = [], {}
    for label, folder, output, _ in VARIANTS:
        report = ROOT / folder / "evaluation.md"
        cases, _text = verdicts(report)
        counts = Counter(cases.values())
        if len(cases) != 500:
            raise SystemExit(f"{folder}: expected 500 rows, found {len(cases)}")
        csv_path = ROOT / (output or f"{folder}/output.csv")
        code = ROOT / folder / "code.zip"
        checker = None
        if code.exists():
            with zipfile.ZipFile(code) as archive:
                checker = sha(archive.read("evaluator.py").replace(b"\r\n", b"\n"))
        by_label[label] = (cases, csv_path)
        ledger.append(dict(label=label, passed=counts["pass"], review=counts["review"], fail=counts["fail"],
                           report=f"{folder}/evaluation.md", report_sha=sha(report.read_bytes()),
                           csv_sha=sha(csv_path.read_bytes()), checker=checker))
    (before, before_csv), (after, after_csv) = by_label[VARIANTS[0][0]], by_label[VARIANTS[-1][0]]
    moves = Counter(f"{before[k]} to {after[k]}" for k in before)
    old, new = funding(before_csv), funding(after_csv)
    reasons = {}
    for label in (VARIANTS[0][0], VARIANTS[-1][0]):
        _cases, text = verdicts(ROOT / dict((v[0], v[1]) for v in VARIANTS)[label] / "evaluation.md")
        found = re.findall(r"^\| case_\d+ \| review \| .*?unallocated\. (.*?) \|$", text, re.M)
        reasons[label] = dict(sorted(Counter(found).items()))
    return dict(ledger=ledger, moves=dict(sorted(moves.items())),
                funding_changed=sum(old[k] != new[k] for k in old), reasons=reasons)


def build():
    with tempfile.TemporaryDirectory() as folder:
        sys.dont_write_bytecode = True
        load_snapshot(folder)
        scenarios = {"|".join(map(str, key)): run_scenario(*key)
                     for key in itertools.product(BUDGETS, LIMITS, DATES, RULES)}
        sys.path.remove(str(folder))
    data = dict(snapshot=SNAPSHOT_SHA, scenarios=scenarios, metrics=saved_metrics())
    blob = json.dumps(data, sort_keys=True, separators=(",", ":")).replace("<", "\\u003c")
    template = (HERE / "template.html").read_text(encoding="utf-8")
    return template.replace("/*DATA*/null", blob)


if __name__ == "__main__":
    page = build()
    target = HERE / "index.html"
    if "--check" in sys.argv:
        if target.read_text(encoding="utf-8") != page:
            raise SystemExit("FAIL: index.html differs from a fresh build")
        print("PASS: index.html matches a fresh build")
    else:
        target.write_text(page, encoding="utf-8", newline="\n")
        print(f"Wrote {target} ({len(page.encode())} bytes)")
