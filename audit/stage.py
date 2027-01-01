"""Stage the standalone decision audit as a private Kaggle notebook."""

import argparse
import base64
import json
import subprocess
import zlib
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("sources", nargs="+", help="Kaggle notebook sources as owner/notebook-slug")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    payload = base64.b64encode(zlib.compress((root / "audit/decision_integrity.py").read_bytes())).decode()
    slugs = [source.strip("/").split("/")[1] for source in args.sources]
    sources = ["/".join(source.strip("/").split("/")[:2]) for source in args.sources]
    cell = f"""
import base64
import subprocess
import sys
import zlib
from pathlib import Path

repo = Path("/tmp/orchestrate-decision-audit")
subprocess.run(["git", "clone", "https://github.com/interviewstreet/hackerrank-orchestrate-december26.git",
                str(repo)], check=True)
subprocess.run(["git", "checkout", "--detach", {commit!r}], cwd=repo, check=True)
script = repo / "decision_integrity.py"
script.write_bytes(zlib.decompress(base64.b64decode({payload!r})))
artifacts = [p.parent for p in Path("/kaggle/input").rglob("code.zip") if p.with_name("output.csv").is_file()]
ordered = []
for slug in {slugs!r}:
    matches = [p for p in artifacts if slug in p.parts]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one mounted release for {{slug}}, found {{matches}}")
    ordered.extend(matches)
subprocess.run([sys.executable, str(script), "--dataset", str(repo / "dataset"),
                "--out", "/kaggle/working", *map(str, ordered)], check=True)
"""
    book = {
        "nbformat": 4, "nbformat_minor": 5,
        "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
        "cells": [{"id": "audit", "cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
                   "source": cell.lstrip().splitlines(keepends=True)}],
    }
    meta = {
        "id": "aniketqxp/orchestrate-independent-audit", "title": "Orchestrate Independent Audit",
        "code_file": "audit.ipynb", "language": "python", "kernel_type": "notebook",
        "is_private": True, "enable_gpu": True, "enable_internet": True,
        "dataset_sources": [], "competition_sources": [], "kernel_sources": sources,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    for name, contents in (("audit.ipynb", book), ("kernel-metadata.json", meta)):
        (args.out / name).write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

