#!/usr/bin/env python
"""Run the campaign agent (inference + evaluator) on a Lightning AI Studio GPU.

Nothing starts without --go: by default this prints the plan and exits, so no
credits are spent. With --go it starts a Studio, clones the challenge repo at
the pinned commit (for the untouched dataset/), uploads your *local* code/,
installs FFmpeg, Tesseract and Ollama, pulls the models, runs code/main.py,
downloads the results to .lightning-runs/<run>/, and stops the Studio in a
`finally` so billing always ends (plus a hard --max-runtime ceiling).

Modes
  sample   the 37 worked sample cases + evaluator (cheapest check)
  cases    only --case-ids (comma-separated)
  full     all 500 scored requests (writes output.csv + evaluation reports)

Sign-in (pick one; requires lightning-sdk >= 2026.12):
  A) LIGHTNING_API_KEY = a service-account key (starts lit_sa_), in the
     environment or in a local .env.lightning next to this file.
  B) A saved `lightning login` (~/.lightning/login.json).
  LIGHTNING_USERNAME (your lightning.ai handle) is always needed;
  LIGHTNING_TEAMSPACE only if you have more than one teamspace.

Examples
  python run_lightning.py sample                 # dry run: show the plan
  python run_lightning.py sample --go            # run it
  python run_lightning.py cases --case-ids case_638,case_639 --go
  python run_lightning.py full --machine L40S --workers 8 --go
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO_URL = "https://github.com/interviewstreet/hackerrank-orchestrate-december26.git"
MODELS = ("qwen2.5:1.5b", "qwen3-vl:2b-instruct", "qwen3-vl:4b-instruct", "qwen2.5:7b-instruct")
SKIP = {"__pycache__", "evaluation", ".orchestrate-cache"}
REMOTE = "orchestrate"          # checkout dir in the Studio's home
TARBALL = "lightning-upload/code.tgz"


def log(msg: str) -> None:
    print(f"[lightning] {msg}", flush=True)


def load_env_file(path: Path) -> None:
    """KEY=VALUE lines; never overrides the real environment; empty values ignored."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip().strip('"').strip("'")
        if val:
            os.environ.setdefault(key.strip(), val)


def pinned_commit() -> str:
    """The dataset must match the kickoff files, so use the local HEAD commit."""
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("[lightning] could not read the local git commit.")
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "dataset"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        sys.exit("[lightning] dataset/ differs from the commit; the Studio would use different inputs.")
    return out.stdout.strip()


def pack_code(dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(dest, "w:gz") as tar:
        for path in sorted((ROOT / "code").rglob("*")):
            rel = path.relative_to(ROOT / "code")
            if path.is_dir() or SKIP & set(rel.parts) or path.suffix == ".pyc":
                continue
            tar.add(path, arcname=rel.as_posix())
            count += 1
    return count


def main_command(args, out: str) -> str:
    base = f"python -u code/main.py --workers {args.workers}"
    if args.mode == "sample":
        cmd = f"{base} --sample --output {out}/sample.csv --reports {out}/sample_eval"
    elif args.mode == "cases":
        cmd = f"{base} --case-ids {args.case_ids} --output {out}/cases.csv --reports {out}/cases_eval"
    else:
        cmd = f"{base} --output {out}/output.csv --reports {out}/evaluation"
    return cmd + (" " + " ".join(args.extra) if args.extra else "")


def pipeline(args, commit: str, run_id: str) -> str:
    out = f"$HOME/{REMOTE}/lightning-out/{run_id}"
    pulls = "\n".join(f"ollama pull {m} >> $HOME/ollama-pull.log 2>&1" for m in MODELS)
    return f"""set -eo pipefail
cd $HOME
[ -d {REMOTE}/.git ] || git clone -q {REPO_URL} {REMOTE}
cd {REMOTE}
git fetch -q origin && git checkout -q --detach {commit}
rm -rf code && mkdir code && tar -xzf $HOME/{TARBALL} -C code
mkdir -p {out}
nvidia-smi -L || true
SUDO=$([ "$(id -u)" = 0 ] || echo sudo)
need=""
for t in ffmpeg zstd tesseract; do command -v $t >/dev/null || need="$need $t"; done
if [ -n "$need" ]; then $SUDO apt-get update -qq && $SUDO apt-get install -y -qq ffmpeg zstd tesseract-ocr tesseract-ocr-eng; fi
pip install -q -r code/requirements.txt
command -v ollama >/dev/null || (curl -fsSL --retry 3 https://ollama.com/install.sh | sh)
export OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NUM_PARALLEL=1
curl -sf http://127.0.0.1:11434/api/version >/dev/null || (setsid nohup ollama serve > $HOME/ollama.log 2>&1 &)
for i in $(seq 60); do curl -sf http://127.0.0.1:11434/api/version >/dev/null && break; sleep 1; done
{pulls}
echo "[job] models ready; running {args.mode}"
{main_command(args, out)} 2>&1 | tee {out}/run.log
"""


def pick_teamspace(user, wanted: str | None):
    spaces = list(user.teamspaces)
    names = [t.name for t in spaces]
    if wanted:
        for t in spaces:
            if t.name == wanted:
                return t
        sys.exit(f"[lightning] teamspace {wanted!r} not found. Have: {names}")
    if len(spaces) == 1:
        return spaces[0]
    sys.exit(f"[lightning] {len(spaces)} teamspaces {names}; set LIGHTNING_TEAMSPACE.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["sample", "cases", "full"])
    ap.add_argument("--case-ids", help="comma-separated case IDs (mode=cases)")
    ap.add_argument("--go", action="store_true", help="actually start the Studio (spends credits)")
    ap.add_argument("--machine", default="L4", help="Lightning machine, e.g. L4, L40S, A10G (default L4)")
    ap.add_argument("--max-runtime", type=int, default=3 * 3600, help="hard auto-stop in seconds (default 3h)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--studio", default="orchestrate-eval")
    ap.add_argument("--keep-running", action="store_true", help="leave the Studio on afterwards")
    ap.add_argument("--env-file", type=Path, default=ROOT / ".env.lightning")
    argv = sys.argv[1:]
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    args = ap.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    args.extra = extra  # passed through to code/main.py
    if args.mode == "cases" and not args.case_ids:
        ap.error("mode 'cases' needs --case-ids")

    from lightning_sdk import Machine
    machine = getattr(Machine, args.machine, None)
    if machine is None:
        sys.exit(f"[lightning] unknown machine {args.machine!r}.")

    commit = pinned_commit()
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"-{args.mode}"
    script = pipeline(args, commit, run_id)
    log(f"mode={args.mode} machine={args.machine} max_runtime={args.max_runtime}s "
        f"studio={args.studio} commit={commit[:7]} run={run_id}")
    if not args.go:
        print("\n--- job script (would run in the Studio) ---\n" + script)
        log("dry run only. Add --go to start the Studio; billing runs until it stops "
            f"(at most {args.max_runtime / 3600:.1f} h).")
        return

    load_env_file(args.env_file)
    username = os.environ.get("LIGHTNING_USERNAME")
    if not username:
        sys.exit("[lightning] set LIGHTNING_USERNAME (your lightning.ai handle).")
    from lightning_sdk import Studio, User
    user = User(name=username)
    teamspace = pick_teamspace(user, os.environ.get("LIGHTNING_TEAMSPACE"))
    log(f"teamspace: {teamspace.name}")

    local_tar = ROOT / ".lightning-runs" / "code.tgz"
    log(f"packed {pack_code(local_tar)} files from code/")

    studio = Studio(name=args.studio, teamspace=teamspace, user=user)
    local_out = ROOT / ".lightning-runs" / run_id
    try:
        if str(studio.status) != "Running":
            log(f"starting Studio on {args.machine} ...")
            studio.start(machine=machine, interruptible=False, max_runtime=args.max_runtime)
        elif studio.machine != machine:
            log(f"switching Studio to {args.machine} ...")
            studio.switch_machine(machine)
        log(f"Studio up on {studio.machine}")
        studio.upload_file(str(local_tar), TARBALL)
        log("running job (blocks until done) ...")
        output, code = studio.run_with_exit_code(script)
        local_out.mkdir(parents=True, exist_ok=True)
        (local_out / "studio_output.log").write_text(output, encoding="utf-8")
        log(f"job exit code {code}; downloading results ...")
        try:
            studio.download_folder(f"{REMOTE}/lightning-out/{run_id}", str(local_out))
        except Exception as exc:  # noqa: BLE001
            log(f"WARNING: download failed ({exc!r}); results stay in the Studio.")
        log(f"results in {local_out}")
        print("\n".join(output.splitlines()[-30:]))
        if code:
            sys.exit(code)
    finally:
        if args.keep_running:
            log("leaving Studio running (--keep-running): stop it yourself to end billing.")
        else:
            try:
                studio.stop()
                log("Studio stopped.")
            except Exception as exc:  # noqa: BLE001
                log(f"WARNING: could not stop the Studio ({exc!r}). Stop it in the web UI.")


if __name__ == "__main__":
    main()
