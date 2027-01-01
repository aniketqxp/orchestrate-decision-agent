"""Stage a private Kaggle notebook. All campaign processing runs in Kaggle."""
import argparse
import base64
import csv
import io
import sys
import zlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--resume-dir", type=Path,
                    help="Reuse frozen answer keys and scored CSV from a prior Kaggle run.")
parser.add_argument("--release", action="store_true", help="Run worked examples, regression cases, then all 500 requests.")
parser.add_argument("--variant", choices=("placement-probe", "challenger"))
args = parser.parse_args()
if args.variant and not args.release:
    parser.error("--variant requires --release")
root = Path(__file__).resolve().parent
directory = root / (".kaggle-orchestrate-release" if args.release else ".kaggle-orchestrate-v2")
if args.variant:
    directory = directory / args.variant
directory.mkdir(parents=True, exist_ok=True)
files = [p for p in (root / "code").iterdir() if p.suffix == ".py" or p.name in ("README.md", "requirements.txt", "knowledge_base.json")]
files.append(root / "package_submission.py")
if args.variant == "challenger":
    files.append(root / "audit" / "decision_integrity.py")
payload = {p.relative_to(root).as_posix(): base64.b64encode(p.read_bytes()).decode() for p in files}
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
sys.path.insert(0, str(root / "code"))
from holdout import select
holdout_ids = {case["case_id"] for case in select(root / "dataset")}
with (root / "output.csv").open(encoding="utf8", newline="") as source:
    rows = csv.DictReader(source)
    baseline = io.StringIO()
    writer = csv.DictWriter(baseline, rows.fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(row for row in rows if row["case_id"] in holdout_ids)
baseline_b64 = base64.b64encode(zlib.compress(baseline.getvalue().encode())).decode()
setup = f'''
import base64, json, os, shutil, subprocess, sys, time, zlib
from pathlib import Path
from urllib.request import urlopen

work = Path("/kaggle/working")
repo = Path("/tmp/orchestrate")
def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)

run("nvidia-smi", "-L")
run("git", "clone", "https://github.com/interviewstreet/hackerrank-orchestrate-december26.git", str(repo))
run("git", "checkout", "--detach", {commit!r}, cwd=repo)
for relative, data in {payload!r}.items():
    target = repo / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(base64.b64decode(data))
missing_tools = [package for tool, package in (("ffmpeg", "ffmpeg"), ("zstd", "zstd"),
                 ("tesseract", "tesseract-ocr")) if not shutil.which(tool)]
if not shutil.which("tesseract") or "eng" not in subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, text=True).stdout.splitlines():
    missing_tools.append("tesseract-ocr-eng")
if missing_tools:
    run("apt-get", "update", "-qq")
    run("apt-get", "install", "-y", "-qq", *missing_tools)
from PIL import Image
run("bash", "-o", "pipefail", "-c", "curl -fsSL --retry 3 https://ollama.com/install.sh | sh")
env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_NUM_PARALLEL="1")
server_log = (work / "ollama.log").open("w")
server = subprocess.Popen(["ollama", "serve"], env=env, stdout=server_log, stderr=subprocess.STDOUT)
for _ in range(60):
    try:
        with urlopen("http://127.0.0.1:11434/api/version", timeout=2) as response:
            print("Ollama", json.load(response)["version"], flush=True)
        break
    except OSError:
        if server.poll() is not None:
            raise RuntimeError("Ollama exited. See ollama.log")
        time.sleep(1)
else:
    raise RuntimeError("Ollama did not start. See ollama.log")
for model in ("qwen2.5:1.5b", "qwen3-vl:2b-instruct", "qwen3-vl:4b-instruct", "qwen2.5:7b-instruct", "gemma3:4b"):
    print("Pulling", model, flush=True)
    with (work / "model-setup.log").open("a") as log:
        run("ollama", "pull", model, env=env, stdout=log, stderr=subprocess.STDOUT)
'''
score = f'''
try:
    keys = work / "independent-keys.json"
    run(sys.executable, "-u", "code/blind_review.py", "keys", "--keys", str(keys), cwd=repo, env=env)
    import hashlib
    print("Frozen key digest", hashlib.sha256(keys.read_bytes()).hexdigest(), flush=True)
    baseline = repo / "baseline.csv"
    baseline.write_bytes(zlib.decompress(base64.b64decode({baseline_b64!r})))
    sample = repo / "sample.csv"
    run(sys.executable, "-u", "code/main.py", "--sample", "--workers", "8", "--output", str(sample),
        "--reports", str(repo / "sample-evaluation"), cwd=repo, env=env)
    run(sys.executable, "-u", "code/main.py", "--workers", "8", cwd=repo, env=env)
    for name in ("evaluation.md", "usage_report.md"):
        shutil.copyfile(repo / "code/evaluation" / name, work / name)
    shutil.copyfile(repo / "output.csv", work / "output.csv")
    run(sys.executable, "code/walkthroughs.py", "--trace", "code/evaluation/scored_traces.jsonl",
        "--readme", "code/README.md", cwd=repo)
    packing = subprocess.run([sys.executable, "package_submission.py"], cwd=repo)
    if packing.returncode == 0:
        shutil.copyfile(repo / "code.zip", work / "code.zip")
    run(sys.executable, "-u", "code/blind_review.py", "compare", "--keys", str(keys),
        "--baseline", str(baseline), "--candidate", "output.csv", "--sample", str(sample),
        "--report", str(work / "blind-review.json"),
        *(["--mechanical"] if packing.returncode == 0 else []), cwd=repo, env=env)
finally:
    server.terminate()
'''
if args.resume_dir:
    resume = args.resume_dir
    frozen = json.loads((resume / "independent-keys.json").read_text(encoding="utf8"))
    if len(frozen) != 36 or {key["case"]["case_id"] for key in frozen} != holdout_ids:
        raise SystemExit("Prior Kaggle answer keys do not match the frozen selection")
    with (resume / "output.csv").open(encoding="utf8", newline="") as stream:
        rows = csv.DictReader(stream)
        candidate = io.StringIO()
        writer = csv.DictWriter(candidate, rows.fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(row for row in rows if row["case_id"] in holdout_ids)
    packed = (resume / "code.zip").is_file()
    key_data = base64.b64encode(zlib.compress((resume / "independent-keys.json").read_bytes())).decode()
    candidate_data = base64.b64encode(zlib.compress(candidate.getvalue().encode())).decode()
    score = f"""
try:
    import hashlib
    keys = work / "independent-keys.json"
    keys.write_bytes(zlib.decompress(base64.b64decode({key_data!r})))
    print("Reused frozen key digest", hashlib.sha256(keys.read_bytes()).hexdigest(), flush=True)
    baseline = repo / "baseline.csv"
    baseline.write_bytes(zlib.decompress(base64.b64decode({baseline_b64!r})))
    candidate = repo / "candidate-holdout.csv"
    candidate.write_bytes(zlib.decompress(base64.b64decode({candidate_data!r})))
    sample = repo / "sample.csv"
    run(sys.executable, "-u", "code/main.py", "--sample", "--workers", "8", "--output", str(sample),
        "--reports", str(repo / "sample-evaluation"), cwd=repo, env=env)
    run(sys.executable, "-u", "code/blind_review.py", "compare", "--keys", str(keys),
        "--baseline", str(baseline), "--candidate", str(candidate), "--sample", str(sample),
        "--report", str(work / "blind-review.json"),
        *(["--mechanical"] if {packed!r} else []), cwd=repo, env=env)
finally:
    server.terminate()
"""
if args.release:
    setup = setup.replace(', "gemma3:4b"', "")
    score = """
try:
    sys.path.insert(0, str(repo / "code"))
    from artwork import render_views, read_text
    from release_checks import REPRESENTATIVE
    import csv
    import json
    from evidence import Evidence
    evidence = Evidence(repo / "dataset")
    with (repo / "dataset/marketing_requests.csv").open(encoding="utf8") as stream:
        requests = {row["case_id"]: row for row in csv.DictReader(stream)}
    from artwork import production_rule
    for case_id in ("case_638", "case_639"):
        case = requests[case_id]
        row = next(r for r in evidence.performance(case) if r["scope"]["eligible"])
        rule = production_rule(case["question"])
        original, served, _ = render_views(repo / "dataset" / row["ad"]["media_path"], rule["percent"])
        original.save(work / f"{case_id}-source.png")
        served.save(work / f"{case_id}-authorized.png")
        print(case_id, "OCR on authorized surface:", read_text(served), flush=True)
    test = repo / "artwork-probe.csv"
    run(sys.executable, "-u", "code/main.py", "--case-ids", "case_638,case_639", "--output", str(test),
        "--reports", str(repo / "artwork-probe"), cwd=repo, env=env)
    shutil.copyfile(test, work / "artwork-probe.csv")
    shutil.copyfile(repo / "artwork-probe/scored_traces.jsonl", work / "artwork-probe-traces.jsonl")
    from blind_review import plans
    probe = plans(test)
    assert any(a["ad_variant_id"] == "ad_188" for a in probe["case_638"]["allocations_json"]), probe
    assert not probe["case_639"]["allocations_json"], probe
    sample = work / "sample.csv"
    run(sys.executable, "-u", "code/main.py", "--sample", "--workers", "8", "--output", str(sample),
        "--reports", str(repo / "sample-evaluation"), cwd=repo, env=env)
    targeted = work / "representative.csv"
    run(sys.executable, "-u", "code/main.py", "--case-ids", ",".join(REPRESENTATIVE),
        "--workers", "8", "--output", str(targeted), "--reports", str(repo / "representative-evaluation"),
        cwd=repo, env=env)
    check = [sys.executable, "-u", "code/release_checks.py", "--sample", str(sample)]
    run(*check, "--output", str(targeted), "--report", str(work / "representative-checks.json"),
        cwd=repo, env=env)
    run(sys.executable, "-u", "code/main.py", "--workers", "8", cwd=repo, env=env)
    for name in ("evaluation.md", "usage_report.md", "scored_traces.jsonl"):
        shutil.copyfile(repo / "code/evaluation" / name, work / name)
    shutil.copyfile(repo / "output.csv", work / "output.csv")
    run(*check, "--output", "output.csv", "--report", str(work / "release-checks.json"), cwd=repo, env=env)
    run(sys.executable, "code/walkthroughs.py", "--trace", "code/evaluation/scored_traces.jsonl",
        "--readme", "code/README.md", cwd=repo)
    run(sys.executable, "package_submission.py", cwd=repo)
    shutil.copyfile(repo / "code.zip", work / "code.zip")
finally:
    server.terminate()
"""
if args.variant:
    setup += """
env["ORCHESTRATE_PLACEMENT_RETRY_MODEL"] = "qwen3-vl:8b-instruct"
run("ollama", "pull", env["ORCHESTRATE_PLACEMENT_RETRY_MODEL"], env=env)
"""
if args.variant == "challenger":
    audit = """
    quality = [p.parent for p in Path("/kaggle/input").rglob("code.zip")
               if "hackerrank-orchestrate-quality" in p.parts and p.with_name("output.csv").is_file()]
    if len(quality) == 1:
        audit = subprocess.run([sys.executable, "-u", str(repo / "audit/decision_integrity.py"),
                                "--dataset", str(repo / "dataset"), "--out", str(work),
                                str(quality[0]), str(work)], cwd=repo, env=env)
        print("Independent audit exit code", audit.returncode, flush=True)
    else:
        print("Independent audit could not identify the unique mounted quality release", quality, flush=True)
"""
    marker = '    run(*check, "--output", "output.csv",'
    assert score.count(marker) == 1
    score = score.replace(marker, audit + marker)
if args.variant == "placement-probe":
    score = """
try:
    ids = "case_71,case_126,case_127,case_249,case_435,case_536,case_391,case_455,case_638,case_639"
    run(sys.executable, "-u", "code/main.py", "--case-ids", ids, "--workers", "4",
        "--output", str(work / "probe.csv"), "--reports", str(work / "probe-reports"), cwd=repo, env=env)
finally:
    server.terminate()
"""

notebook = {
    "nbformat": 4, "nbformat_minor": 5,
    "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
    "cells": [
        {"id": name, "cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
         "source": source.lstrip().splitlines(keepends=True)}
        for name, source in (("setup", setup), ("score", score))
    ],
}
metadata = {
    "id": "aniketqxp/hackerrank-orchestrate-v2",
    "title": "HackerRank Orchestrate V2",
    "code_file": "orchestrate.ipynb",
    "language": "python", "kernel_type": "notebook",
    "is_private": True, "enable_gpu": True, "enable_internet": True,
    "dataset_sources": [], "competition_sources": [], "kernel_sources": [],
}
if args.release:
    metadata.update(id="aniketqxp/hackerrank-orchestrate-release", title="HackerRank Orchestrate Release")
if args.variant:
    metadata["id"] = f"aniketqxp/hackerrank-orchestrate-{args.variant}"
    metadata["title"] = f"HackerRank Orchestrate {args.variant.replace('-', ' ').title()}"
if args.variant == "challenger":
    metadata["kernel_sources"] = ["aniketqxp/hackerrank-orchestrate-quality"]
for name, data in (("orchestrate.ipynb", notebook), ("kernel-metadata.json", metadata)):
    (directory / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(directory)

