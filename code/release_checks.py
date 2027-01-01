"""Regression checks and independently reviewed cases for Orchestrate release runs."""
import argparse
import csv
import json
from pathlib import Path

from blind_review import plans, same_sample
from models import valid_creative_copy


REPRESENTATIVE = ("case_52", "case_54", "case_134", "case_153", "case_189", "case_250",
                  "case_332", "case_377", "case_391", "case_426", "case_455", "case_469", "case_559",
                  "case_638", "case_639", "case_71", "case_126", "case_127", "case_249",
                  "case_435", "case_536", "case_122", "case_446", "case_207", "case_495",
                  "case_224", "case_319", "case_386", "case_515", "case_474", "case_550")

VISUAL_EXPECTATIONS = {
    "case_71": "ad_200", "case_126": "ad_199", "case_127": "ad_196",
    "case_249": "ad_192", "case_435": "ad_220", "case_536": "ad_204",
}


def proposals(result):
    return [row for row in result["comparisons_json"] if row["status"] == "proposed"]


def report(dataset, sample, output):
    cases = plans(output)
    proposed = lambda name: proposals(cases[name])
    test_52 = next(x for x in cases["case_52"]["comparisons_json"] if x["status"] == "analyzed")
    arm = next(x for x in test_52["arm_results"] if x["arm_id"] == "arm_02")
    reference = cases["case_377"]
    creative_cases = ("case_134", "case_153", "case_250", "case_332", "case_455")
    copy_observations = {}
    for cid in creative_cases:
        entries = proposed(cid)
        for row in entries:
            if row.get("treatment_draft_required"):
                copy_observations[cid] = "brief only; copy approval required"
                break
            if row["varied"] == ["opening copy only"]:
                chosen = [x for x in cases[cid]["creative_recommendations_json"] if x["element"] == "opening copy only"]
                valid = any(valid_creative_copy(row["arms"][1], x["reference"] or "") for x in chosen)
                copy_observations[cid] = "validated candidate copy" if valid else "invalid candidate"
                break
        else:
            copy_observations[cid] = "missing test"
    return {
        "worked_allocations_exact": same_sample(plans(dataset / "sample_output.csv"), plans(sample)),
        "representative_cases_present": all(cid in cases for cid in REPRESENTATIVE),
        "overlap_pool_withheld": (arm["pooled"] is False and arm["count"] is None
                                  and {r["delivery_id"] for r in arm["delivery_results"]}
                                  == {"delivery_622", "delivery_623"}),
        "explicit_peer_retrieved": (
            any(r["source_id"] == "delivery_2218" for r in reference["evidence_refs_json"])
            and not any(r["ad_variant_id"] == "ad_17" for r in reference["allocations_json"])
            and any(r["element"] == "peer-inspired opening" for r in reference["creative_recommendations_json"])),
        "footage_edit_and_deadline": any(
            "poster instructions" in x["arms"][1].lower()
            and "earlier" in x["arms"][1].lower()
            and x["fits_budget"] and not x["fits_deadline"] and x["result_date"] == "2026-12-14"
            for x in proposed("case_426")),
        "second_variant_tested": any(x["arms"][0] == "Shipped ad_47" for x in proposed("case_332")),
        "authorized_crop_funded": (
            [(a["ad_variant_id"], a["scope"]["scope_id"], a["allocation_usd"])
             for a in cases["case_638"]["allocations_json"]] == [("ad_188", "scope_1453", 150.0)]
            and any(x["element"] == "authorized placement artwork" and "top 76%" in x["proposed_change"]
                    and "unchanged" in x["proposed_change"]
                    for x in cases["case_638"]["creative_recommendations_json"])),
        "locked_conflicting_image_withheld": (
            not cases["case_639"]["allocations_json"]
            and float(cases["case_639"]["unallocated_budget_usd"]) == 150.0
            and "address_conflict" in cases["case_639"]["rationale"]),
        "existing_valid_placement_preserved": any(
            x["ad_variant_id"] == "ad_221" and x["allocation_usd"] == 160.0
            for x in cases["case_391"]["allocations_json"]),
        "visual_fallback": {
            cid: ("verified expected ad" if [a["ad_variant_id"] for a in cases[cid]["allocations_json"]] == [ad]
                  else "withheld" if not cases[cid]["allocations_json"] else "unexpected funded ad")
            for cid, ad in VISUAL_EXPECTATIONS.items()
        },
        "requested_visual_changes": {
            cid: any(variation in x["varied"] for x in proposed(cid))
            for cid, variation in {"case_122": "product framing only", "case_446": "product framing only",
                                   "case_207": "order of existing creative elements",
                                   "case_495": "order of existing creative elements"}.items()
        },
        "pending_test_approval_respected": {
            cid: bool(proposed(cid)) and all(
                entry.get("approval_required") is True and entry.get("test_ready") is False
                for entry in proposed(cid))
            and "wait for client approval" in cases[cid]["rationale"].lower()
            for cid in ("case_207", "case_332", "case_495")
        },
        "use_existing_test": {
            cid: not proposed(cid) and any(
                entry["status"] == "analyzed" and entry.get("best_supported_arm")
                for entry in cases[cid]["comparisons_json"])
            for cid in ("case_474", "case_550")
        },
        "specific_treatments": {
            "case_153": any("chatbot" in entry["arms"][1].lower() and "cost" in entry["arms"][1].lower()
                            for entry in proposed("case_153")),
            "case_319": any("model qualifies" in entry["arms"][1].lower()
                            for entry in proposed("case_319")),
        },
        "copy_observations": copy_observations,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, default=Path("dataset"))
    p.add_argument("--sample", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    result = report(args.dataset, args.sample, args.output)
    args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result), flush=True)
