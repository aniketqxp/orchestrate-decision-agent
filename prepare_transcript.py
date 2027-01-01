"""Verify a privacy-filtered Codex transcript archive for this challenge."""
import argparse
import io
import json
import re
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from package_submission import SENSITIVE

SESSIONS = (
    "01a26ad6-bdcb-7862-99a2-de321fce8b90",
    "01a26b3a-3ef7-7dc0-b9aa-641017f24be3",
    "01a26b3a-4d6f-7e00-9837-333032e3d1d1",
    "01a26b3a-5df6-7041-b0cf-b5d8f69bc3a6",
)
ROOT = Path(__file__).resolve().parent
SECRET_FIELD = re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password)"
                          r"\s*[:=]\s*['\"]?([A-Za-z0-9_+./=-]{16,})")
PRIVATE_RECORDS = {"reasoning", "encrypted_reasoning", "encrypted_content"}


def scrub(value):
    if isinstance(value, dict):
        if value.get("type") in PRIVATE_RECORDS or value.get("role") in {"system", "developer"}:
            return {"redacted": "private system or reasoning record"}
        return {k: scrub(v) for k, v in value.items() if k not in PRIVATE_RECORDS}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        value = SENSITIVE.sub("[redacted credential]", value)
        value = SECRET_FIELD.sub(lambda m: m[0].replace(m[1], "[redacted credential]"), value)
        return value.replace(Path.home().name, "[redacted local account]")
    return value


def snapshot(path, completed_only):
    events = []
    with path.open(encoding="utf8") as stream:
        for line in stream:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                if line.endswith("\n"):
                    raise
    kinds = [e.get("payload", {}).get("type") for e in events]
    last_start = max((i for i, k in enumerate(kinds) if k == "task_started"), default=-1)
    last_end = max((i for i, k in enumerate(kinds) if k == "task_complete"), default=-1)
    if last_end < 0 or last_end < last_start and not completed_only:
        return None
    if completed_only and last_end < last_start:
        events = events[:last_end+1]
    if not any("hackerrank" in json.dumps(e).lower() for e in events[:100]):
        raise ValueError(f"Unexpected session at {path.name}")
    sanitized = "\n".join(json.dumps(scrub(e), ensure_ascii=False, separators=(",", ":")) for e in events)
    if SENSITIVE.search(sanitized):
        raise ValueError(f"Credential pattern remains in {path.name}")
    return sanitized + "\n"


def archive(destination, completed_only, wait):
    day = Path.home() / ".codex/sessions/2026/12/12"
    paths = [next(day.glob(f"rollout-*-{session}.jsonl")) for session in SESSIONS]
    cutoff = time.monotonic() + wait
    while True:
        blobs = [snapshot(path, completed_only) for path in paths]
        if all(blobs):
            break
        if time.monotonic() >= cutoff:
            raise SystemExit("The active Codex turn has not finished writing.")
        time.sleep(5)

    inner = io.BytesIO()
    with ZipFile(inner, "w", ZIP_DEFLATED) as z:
        for path, sanitized in zip(paths, blobs):
            z.writestr(f"agent-trace/codex/{path.name}", sanitized)
    with ZipFile(inner) as z:
        if len(z.namelist()) != len(paths) or z.testzip():
            raise RuntimeError("Coding trace archive verification failed.")
    destination.mkdir(parents=True, exist_ok=True)
    staging = destination / "chat_transcript.tmp.zip"
    source_log = scrub((ROOT / "log.txt").read_text(encoding="utf8"))
    redactions = ("Transcript export excludes private system and reasoning content and redacts local account "
                  "paths and detected credentials. The selected sessions are the main coding conversation and "
                  "its three specialist-agent exports.")
    if completed_only:
        redactions += " This snapshot includes completed turns and excludes the open validation turn."
    with ZipFile(staging, "w", ZIP_DEFLATED) as z:
        z.writestr("log.txt", source_log.rstrip() + "\n\n" + redactions + "\n")
        z.writestr("agent-trace.zip", inner.getvalue())
    with ZipFile(staging) as z:
        if set(z.namelist()) != {"log.txt", "agent-trace.zip"} or z.testzip():
            raise RuntimeError("Submission transcript archive verification failed.")
        with ZipFile(io.BytesIO(z.read("agent-trace.zip"))) as nested:
            if len(nested.namelist()) != len(paths) or nested.testzip():
                raise RuntimeError("Nested transcript archive verification failed.")
    staging.replace(destination / "chat_transcript.zip")
    print(f"Verified {len(paths)} Codex exports and both required archive members.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT / "submission")
    parser.add_argument("--completed-only", action="store_true")
    parser.add_argument("--wait", type=int, default=0)
    parser.add_argument("--verify-bundle", action="store_true")
    args = parser.parse_args()
    archive(args.destination, args.completed_only, args.wait)
    if args.verify_bundle:
        from verify_artifacts import verify
        verify(args.destination, ROOT / "dataset")
