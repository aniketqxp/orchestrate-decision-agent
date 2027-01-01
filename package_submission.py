"""Package a completed scored run and optionally the finished Codex rollout."""
import argparse
import csv
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent
CODE = ROOT / "code"
REQUIRED = ("agent.py", "comparisons.py", "evaluator.py", "evidence.py", "main.py",
            "creative_intent.py", "models.py", "placement.py", "video_retry.py", "planner.py", "review.py", "knowledge.py", "knowledge_base.json",
            "artwork.py", "test_robustness.py", "holdout.py", "blind_review.py", "walkthroughs.py", "release_checks.py", "README.md", "requirements.txt",
            "evaluation/evaluation.md", "evaluation/usage_report.md", "evaluation/scored_traces.jsonl")
SENSITIVE = re.compile(r"(?:sk-(?:proj-)?[A-Za-z0-9_-]{35,}|gh[pousr]_[A-Za-z0-9]{30,}|"
                       r"github_pat_[A-Za-z0-9_]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
                       r"Bearer [A-Za-z0-9+/._~-]{32,})")


def validate_run():
    with (ROOT / "dataset/marketing_requests.csv").open(encoding="utf-8-sig", newline="") as f:
        ids = [r["case_id"] for r in csv.DictReader(f)]
    with (ROOT / "output.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(ids) != 500 or [r["case_id"] for r in rows] != ids:
        raise SystemExit("Scored CSV is incomplete or out of order.")
    with (CODE / "evaluation/scored_traces.jsonl").open(encoding="utf-8") as f:
        traces = [json.loads(l) for l in f]
    if [r["case_id"] for r in traces] != ids:
        raise SystemExit("Scored traces are incomplete or out of order.")
    if any(r["evaluation"]["verdict"] == "fail" for r in traces):
        raise SystemExit("Resolve evaluator failures before packaging.")
    for row, trace in zip(rows, traces):
        for k, v in trace["result"].items():
            decoded = json.loads(row[k]) if k.endswith("_json") else row[k]
            if k == "unallocated_budget_usd":
                decoded = float(decoded)
            if decoded != v:
                raise SystemExit(f"CSV/trace mismatch at {row['case_id']} {k}")


def build_code():
    with TemporaryDirectory(dir=ROOT, prefix="submission-stage-") as scratch:
        stage = Path(scratch)
        archive = stage / "code.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=7) as z:
            for relative in REQUIRED:
                z.write(CODE / relative, relative)
        with ZipFile(archive) as z:
            if set(z.namelist()) != set(REQUIRED) or z.testzip():
                raise SystemExit("Code archive validation failed.")
            z.extractall(stage / "reopened")
        archive.replace(ROOT / "code.zip")


def read_rollout(rollout, wait_seconds):
    cutoff = time.monotonic() + wait_seconds
    while True:
        try:
            lines = rollout.read_text(encoding="utf-8").splitlines()
            events = [json.loads(line) for line in lines]
        except (OSError, ValueError):
            lines, events = [], []
        last_start = max((i for i, e in enumerate(events)
                          if e.get("payload", {}).get("type") == "task_started"), default=-1)
        last_finished = max((i for i, e in enumerate(events)
                             if e.get("payload", {}).get("type") == "task_complete"), default=-1)
        if last_finished >= last_start >= 0:
            return lines
        if time.monotonic() >= cutoff:
            raise SystemExit("The Codex task has not emitted a finished-turn record.")
        time.sleep(5)


def build_transcript(rollout, wait_seconds):
    if not rollout.name.startswith("rollout-") or rollout.suffix != ".jsonl":
        raise SystemExit("Supply the finished challenge rollout JSONL file.")
    lines = read_rollout(rollout, wait_seconds)
    if not any("let's try to win this hackathon" in line for line in lines):
        raise SystemExit("Rollout does not contain the challenge request.")
    lines = [line for line in lines
             if json.loads(line).get("payload", {}).get("type") != "reasoning"]
    if any(SENSITIVE.search(line) for line in lines):
        raise SystemExit("Potential credential pattern in the rollout. Review and sanitize a staged copy.")
    log = ROOT / "log.txt"
    if SENSITIVE.search(log.read_text(encoding="utf-8")):
        raise SystemExit("Potential credential pattern in the development log.")
    with TemporaryDirectory(dir=ROOT, prefix="transcript-stage-") as scratch:
        stage = Path(scratch)
        inner = stage / "agent-trace.zip"
        outer = stage / "chat_transcript.zip"
        with ZipFile(inner, "w", ZIP_DEFLATED) as z:
            home_name = Path.home().name
            scrubbed = "\n".join(line.replace(home_name, "[redacted local account]") for line in lines)
            z.writestr(f"agent-trace/codex/{rollout.name}", scrubbed + "\n")
        with ZipFile(inner) as z:
            if len(z.namelist()) != 1 or z.testzip():
                raise SystemExit("Coding trace archive validation failed.")
        with ZipFile(outer, "w", ZIP_DEFLATED) as z:
            z.write(log, "log.txt")
            z.write(inner, "agent-trace.zip")
        with ZipFile(outer) as z:
            if set(z.namelist()) != {"log.txt", "agent-trace.zip"} or z.testzip():
                raise SystemExit("Transcript archive validation failed.")
        inner.replace(ROOT / "agent-trace.zip")
        outer.replace(ROOT / "chat_transcript.zip")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rollout", type=Path)
    parser.add_argument("--wait-for-rollout", type=int, default=0, metavar="SECONDS")
    args = parser.parse_args()
    validate_run()
    build_code()
    if args.rollout:
        build_transcript(args.rollout, args.wait_for_rollout)
    print("Verified scored CSV and code.zip" + (" and chat_transcript.zip" if args.rollout else ""))

