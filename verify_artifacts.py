"""Verify submission archives without invoking inference or the campaign evaluator."""
import csv
import io
import json
import re
import sys
from collections import Counter
from pathlib import Path
from zipfile import ZipFile


def verify(directory, dataset, include_transcript=True):
    with (dataset / "marketing_requests.csv").open(encoding="utf-8-sig", newline="") as f:
        ids = [row["case_id"] for row in csv.DictReader(f)]
    fields = ("case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
              "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale")
    with ZipFile(directory / "code.zip") as code:
        assert not code.testzip()
        assert {"main.py", "agent.py", "README.md", "requirements.txt", "evaluation/scored_traces.jsonl",
                "evaluation/evaluation.md", "evaluation/usage_report.md"} <= set(code.namelist())
        assert not any(n.startswith(("dataset/", ".git/")) or n.endswith(".sqlite") for n in code.namelist())
        verdicts = [tuple(part.strip() for part in line.split("|")[1:3])
                    for line in code.read("evaluation/evaluation.md").decode("utf8").splitlines()
                    if line.startswith("| case_")]
        assert [cid for cid, _ in verdicts] == ids
        recorded = dict(verdicts)
        usage = code.read("evaluation/usage_report.md").decode("utf8")
        assert "500 requests" in usage
        totals = Counter()
        with (directory / "output.csv").open(encoding="utf8", newline="") as f:
            reader = csv.DictReader(f)
            assert tuple(reader.fieldnames) == fields
            with code.open("evaluation/scored_traces.jsonl") as traces:
                checked = []
                for row, line in zip(reader, traces, strict=True):
                    trace = json.loads(line)
                    assert trace["case_id"] == row["case_id"]
                    assert trace["evaluation"]["verdict"] in {"pass", "review"}
                    assert trace["evaluation"]["verdict"] == recorded[row["case_id"]]
                    for call in trace["model_usage"]:
                        tokens = call["input_tokens"] + call["output_tokens"]
                        totals["logical"] += tokens
                        if not call["cached"]:
                            totals["live"] += tokens
                            totals["calls"] += 1
                    result = {k: json.loads(v) if k.endswith("_json") else
                              float(v) if k == "unallocated_budget_usd" else v for k, v in row.items()}
                    assert result == trace["result"], row["case_id"]
                    checked.append(row["case_id"])
            assert checked == ids and len(checked) == len(set(checked)) == 500
        match = re.search(r"Total live calls ([\d,]+)\. Total live tokens ([\d,]+)\. Total logical tokens "
                          r"\(including cache hits\) ([\d,]+)\.", usage)
        assert match and tuple(int(x.replace(",", "")) for x in match.groups()) == (
            totals["calls"], totals["live"], totals["logical"])
    if include_transcript:
        with ZipFile(directory / "chat_transcript.zip") as outer:
            assert set(outer.namelist()) == {"log.txt", "agent-trace.zip"} and not outer.testzip()
            log = outer.read("log.txt").decode("utf8")
            assert "SESSION START" in log and "User Prompt:" in log and "\r" not in log
            with ZipFile(io.BytesIO(outer.read("agent-trace.zip"))) as inner:
                assert not inner.testzip() and len(inner.namelist()) == 4
                assert all(name.startswith("agent-trace/codex/rollout-") for name in inner.namelist())
    print("Verified 500 unique cases, all CSV and scored trace fields, evaluation and usage reports.")
    if include_transcript:
        print("Verified nested transcript.")



if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path("dataset"), include_transcript="--code-output-only" not in sys.argv[2:])
