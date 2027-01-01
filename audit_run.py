import csv
import json
import sys
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

root = Path.cwd()
sys.path.insert(0, str(root / "code"))
from evidence import Evidence
from evaluator import evaluate
from models import contact_sheet, frame

work = Path("/kaggle/working")
archives = list(Path("/kaggle/input").rglob("code.zip"))
assert len(archives) == 1, archives
with ZipFile(archives[0]) as z:
    traces = [json.loads(line) for line in z.read("evaluation/scored_traces.jsonl").splitlines()]
with (root / "dataset/marketing_requests.csv").open(encoding="utf-8-sig") as f:
    requests = {r["case_id"]: r for r in csv.DictReader(f)}
assert len(traces) == len(requests) == 500
evidence = Evidence(root / "dataset")
results = [evaluate(requests[t["case_id"]], t["result"], t, evidence) for t in traces]
(work / "baseline-strict.json").write_text(json.dumps(results, indent=2), encoding="utf8")
print(Counter(x["verdict"] for x in results), flush=True)

for cid in ("case_391", "case_71", "case_126", "case_127", "case_249", "case_435", "case_536"):
    rows = [r for r in evidence.performance(requests[cid]) if r["scope"]["eligible"]
            and r["limit"] and "signed trafficking handoff" in r["limit"]["reason"].lower()]
    clips = []
    for row in rows:
        spans = row["segments"]
        start = min((s["segment_start_ms"]/1000 for s in spans), default=0)
        end = max((s["segment_end_ms"]/1000 for s in spans), default=0)
        times = [round(start+(end-start)*p, 3) for p in (.08,.28,.52,.76,.9)] if spans else [0]
        images = [(t, frame(evidence.path / row["ad"]["media_path"], t)) for t in times]
        images = [(t, im) for t, im in images if im]
        if not images:
            continue
        identifier = row["delivery"]["delivery_id"]
        (work / f"{cid}-{identifier}.jpg").write_bytes(contact_sheet([im for _, im in images], [len(images)]))
        clips.append(dict(ad=row["ad"]["ad_id"], delivery=identifier, times=[t for t,_ in images],
                          window=[start,end], condition=row["limit"]["reason"]))
    (work / f"{cid}-frames.json").write_text(json.dumps(clips, indent=2), encoding="utf8")
