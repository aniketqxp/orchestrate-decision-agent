import argparse
import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent import Agent
from evidence import Evidence
from evaluator import evaluate, write_reports


FIELDS = ("case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
          "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class CampaignAPI:
    def __init__(self, dataset, text_model, vision_model, placement_model, cache):
        self.evidence = Evidence(dataset)
        self.agent = Agent(self.evidence, text_model, vision_model, placement_model, cache)

    def recommend(self, case):
        plan, trace = self.agent.plan(case)
        verdict = evaluate(case, plan, trace, self.evidence)
        trace["evaluation"] = verdict
        return plan, trace


def run(args):
    source = args.dataset / ("sample_marketing_requests.csv" if args.sample else "marketing_requests.csv")
    with source.open(encoding="utf-8-sig", newline="") as stream:
        requests = list(csv.DictReader(stream))
    if args.case_ids:
        selected = set(args.case_ids.split(","))
        requests = [case for case in requests if case["case_id"] in selected]
        if len(requests) != len(selected):
            raise ValueError("Unknown or duplicate requested case ID")
    if args.limit:
        requests = requests[:args.limit]
    mode = "sample" if args.sample else "scored"
    if args.limit:
        mode += f" preview ({args.limit})"
    if len({x["case_id"] for x in requests}) != len(requests):
        raise ValueError("Duplicate input case ID")
    args.reports.mkdir(parents=True, exist_ok=True)
    api = CampaignAPI(args.dataset, args.text_model, args.vision_model, args.placement_model, args.cache)
    usage, verdicts = [], []
    draft = args.output.with_suffix(".tmp")
    trace_draft = args.reports / "scored_traces.tmp"
    with (draft.open("w", encoding="utf-8", newline="") as output,
          trace_draft.open("w", encoding="utf-8", newline="\n") as traces,
          ThreadPoolExecutor(max_workers=args.workers) as pool):
        writer = csv.DictWriter(output, FIELDS, lineterminator="\n")
        writer.writeheader()
        for i, (plan, trace) in enumerate(pool.map(api.recommend, requests), 1):
            writer.writerow({key: compact(value) if key.endswith("_json") else value
                             for key, value in plan.items()})
            traces.write(compact(trace) + "\n")
            usage.extend(trace["model_usage"])
            verdicts.append(trace["evaluation"])
            if i % 20 == 0 or i == len(requests):
                output.flush()
                traces.flush()
                print(f"{i}/{len(requests)} {mode} cases", flush=True)
    with draft.open(encoding="utf-8", newline="") as output:
        reader = csv.DictReader(output)
        if tuple(reader.fieldnames) != FIELDS:
            raise ValueError("CSV header mismatch")
        seen = []
        for row in reader:
            seen.append(row["case_id"])
            for key in FIELDS:
                if key.endswith("_json"):
                    objects = json.loads(row[key])
                    if not isinstance(objects, list) or any(not isinstance(x, dict) for x in objects):
                        raise ValueError(f"Bad JSON array in {row['case_id']} {key}")
        if seen != [r["case_id"] for r in requests]:
            raise ValueError("Output case coverage mismatch")
    draft.replace(args.output)
    trace_draft.replace(args.reports / "scored_traces.jsonl")
    write_reports(args.reports, verdicts, usage, mode)
    print(f"Output {args.output}. Evaluator failures {sum(v['verdict'] == 'fail' for v in verdicts)}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recommend and evaluate campaign budgets")
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--output", type=Path, default=Path("output.csv"))
    parser.add_argument("--reports", type=Path, default=Path("code/evaluation"))
    parser.add_argument("--cache", type=Path, default=Path(".orchestrate-cache"))
    parser.add_argument("--text-model", default=os.environ.get("ORCHESTRATE_TEXT_MODEL", "qwen2.5:1.5b"))
    parser.add_argument("--vision-model", default=os.environ.get("ORCHESTRATE_VISION_MODEL", "qwen3-vl:2b-instruct"))
    parser.add_argument("--placement-model", default=os.environ.get(
        "ORCHESTRATE_PLACEMENT_MODEL", "qwen3-vl:4b-instruct"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--case-ids", help="Comma-separated IDs for a targeted audit run")
    run(parser.parse_args())

