"""Build evidence-only answer keys, then grade masked answers on Kaggle."""
import argparse
import csv
import json
import random
import re
from pathlib import Path

from evidence import Evidence
from holdout import SEED, select
from models import Ollama, contact_sheet, frame
from placement import playback

CATEGORIES = ("wrong_booking", "unsupported_claim", "missed_requirement")


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def query(model, prompt, images=()):
    for instruction in ("", "\nOutput one valid JSON object only. Close all braces."):
        response, _ = model.generate(prompt + instruction, images, limit=420)
        match = response.find("{")
        if match >= 0:
            try:
                value, _ = json.JSONDecoder().raw_decode(response[match:])
                if isinstance(value, dict):
                    return value
            except ValueError:
                continue
    return None


def source_packet(case, evidence):
    rows = list(evidence.performance(case))
    packet = []
    pictures, lengths, locations = [], [], []
    for row in rows:
        d, ad, scope = row["delivery"], row["ad"], row["scope"]
        facts = {key: row[key] for key in ("outcome", "secondary", "limit", "tests",
                                         "funnel", "routing_audit", "other_outcomes")}
        facts["delivery"] = d
        facts["ad"] = ad
        facts["scope"] = scope
        window = playback(row)
        facts["served_window_seconds"] = window
        packet.append(facts)
        if case["stratum"] == "signed creative" and scope["eligible"] and ad["media_path"]:
            path = evidence.path / ad["media_path"]
            times = [min(window[0] + .35, sum(window) / 2), sum(window) / 2, window[1] - .10] if window else [0]
            decoded = [(round(t, 3), frame(path, round(t, 3))) for t in times]
            decoded = [(t, img) for t, img in decoded if img]
            if decoded:
                pictures.extend(img for _, img in decoded)
                lengths.append(len(decoded))
                locations.append({"ad": ad["ad_id"], "scope": scope["scope_id"],
                                  "sample_seconds": [t for t, _ in decoded]})
    return packet, pictures, lengths, locations


def create_keys(dataset, path, model):
    evidence = Evidence(dataset)
    keys = []
    for case in select(dataset):
        packet, pictures, lengths, locations = source_packet(case, evidence)
        brief_path, brief = evidence.brief(case["campaign_id"])
        prompt = (
            "You are an independent ad buying adjudicator. Produce an answer key from facts alone. "
            "Use only eligible approved scope/ad and settled qualifying outcome/secondary evidence; "
            "respect shared and indivisible caps, effective dates and balances. Traffic is not a qualified "
            "outcome. For uncertain media or arithmetic explicitly say what remains uncertain. "
            "Identify exactly what the customer asked for. JSON object keys: expected_booking (array of "
            "scope_id, ad_variant_id and allocation_usd objects when determinable), essential_evidence "
            "(array of source IDs), required_claims (array), uncertainty (string). Keep concise.\n"
            f"Case: {dump(case)}\nBrief {brief_path}: {brief[:600]}\nPicture rows: {dump(locations)}\n"
            f"Settled and pending source records: {dump(packet)}"
        )
        answer = query(model, prompt, [contact_sheet(pictures, lengths)] if pictures else [])
        keys.append({"case": case, "expected": answer, "sources": packet, "pictures": locations})
        print(f"Locked answer key {len(keys)}/36", flush=True)
    path.write_text(dump(keys) + "\n", encoding="utf8")


def plans(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["case_id"]: {k: json.loads(v) if k.endswith("_json") else v
                                 for k, v in row.items()} for row in csv.DictReader(stream)}


def compact_plan(plan):
    return {**plan, "evidence_refs_json": [r["source_id"] for r in plan["evidence_refs_json"]],
            "decision_metrics_json": [
                {**row, "primary": {k: v for k, v in row["primary"].items()
                                    if k in {"name", "value", "status", "qualifying_outcomes"}},
                 "secondary": {k: v for k, v in row["secondary"].items()
                               if k in {"name", "value", "status", "meets_limit"}}}
                for row in plan["decision_metrics_json"]],
            "rationale": plan["rationale"][:3000]}


def validated_faults(answer):
    if answer is None or not isinstance(answer.get("faults"), list):
        return None
    result = []
    for item in answer["faults"]:
        if (not isinstance(item, dict) or item.get("category") not in CATEGORIES
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()
                or not isinstance(item.get("evidence"), str) or not item["evidence"].strip()):
            return None
        result.append(item)
    return result


def grade(key, candidate, model):
    prompt = (
        "Independently grade the anonymized answer. The preliminary answer key may be wrong: defer to "
        "source facts and express uncertainty instead of inventing an error. A wrong booking is an incorrect "
        "ad, scope or amount, including missing supported spend. An unsupported claim is contradicted or "
        "unverified. A missed requirement is a material question left unanswered. Ignore style and "
        "avoid counting the same issue twice. Return JSON object with faults (array of objects with "
        "category exact wrong_booking, unsupported_claim or missed_requirement, reason, evidence) "
        "and uncertainty (brief string). Empty faults if all are supported. "
        "Include one consolidated wrong_booking fault per case if applicable.\n"
        f"Request: {dump(key['case'])}\nPreliminary key: {dump(key['expected'])}\n"
        f"Source evidence: {dump(key['sources'])}\nCandidate: {dump(compact_plan(candidate))}"
    )
    return validated_faults(query(model, prompt))


def same_sample(expected, candidate):
    def placement(row):
        return ({(a["ad_variant_id"], a["scope"]["scope_id"]): float(a["allocation_usd"])
                 for a in row["allocations_json"]}, float(row["unallocated_budget_usd"]))
    return set(expected) == set(candidate) and all(placement(expected[k]) == placement(candidate[k]) for k in expected)


def compare(args):
    keys = json.loads(args.keys.read_text(encoding="utf8"))
    baseline, candidate = plans(args.baseline), plans(args.candidate)
    totals = {name: dict.fromkeys(CATEGORIES, 0) for name in ("baseline", "v2")}
    rng = random.Random(SEED + 1)
    report = []
    incomplete = not all(key["expected"] is not None for key in keys)
    model = Ollama(args.model, args.cache, context=16384)
    for key in keys:
        cid = key["case"]["case_id"]
        variants = [("baseline", baseline[cid]), ("v2", candidate[cid])]
        rng.shuffle(variants)
        result = {"case_id": cid, "stratum": key["case"]["stratum"], "faults": {}}
        blind_faults = [grade(key, variant, model) for _, variant in variants]
        for (name, _), faults in zip(variants, blind_faults):
            result["faults"][name] = faults
            if faults is None:
                incomplete = True
            else:
                for category in CATEGORIES:
                    totals[name][category] += (int(any(f["category"] == category for f in faults))
                                               if category == "wrong_booking" else
                                               sum(f["category"] == category for f in faults))
        report.append(result)
        print(f"Blind review {len(report)}/36", flush=True)
    b, v = totals["baseline"], totals["v2"]
    booking_win = v["wrong_booking"] < b["wrong_booking"]
    quality_win = v["wrong_booking"] == b["wrong_booking"] == 0 and (
        v["unsupported_claim"] + v["missed_requirement"] < b["unsupported_claim"] + b["missed_requirement"])
    samples = same_sample(plans(args.dataset / "sample_output.csv"), plans(args.sample))
    checks = args.mechanical
    result = {"seed": SEED, "model": args.model, "counts": totals, "cases": report,
              "sample_exact": samples, "mechanical_validated": checks, "incomplete": incomplete,
              "promote": bool(samples and checks and not incomplete and (booking_win or quality_win)),
              "limitation": "Model-based blind grading of a stratified 36-case set; not official judging."}
    args.report.write_text(dump(result) + "\n", encoding="utf8")
    print(dump({k: v for k, v in result.items() if k != "cases"}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("keys", "compare"))
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--model", default="gemma3:4b")
    parser.add_argument("--cache", type=Path, default=Path(".blind-cache"))
    parser.add_argument("--keys", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--mechanical", action="store_true")
    args = parser.parse_args()
    if args.mode == "keys":
        create_keys(args.dataset, args.keys, Ollama(args.model, args.cache, context=16384))
    else:
        compare(args)

