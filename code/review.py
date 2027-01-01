"""Route requests and challenge high-impact decisions before release."""
import json
import re


def route(case, rows):
    q = case["question"].lower()
    checks = {"booking": "eligible settled cohorts, guardrail, budget and signed caps"}
    conditions = {
        "benchmark": ("benchmark|peer|reference extract|past campaign", "reference delivery, target event and matching audience/window"),
        "creative": ("placement approval|placement review|timestamp|creative edit|opening|actually ran|approved cue",
                     "served asset or caption and the exact cue"),
        "proposed_test": (r"\btest\b|follow-up|experiment|readout", "single change, controls and switch rule"),
        "test_feasibility": ("per arm|signed timeline|test inventory|setup fee", "signed prices, roster, budget and dates"),
        "pending": ("pending|settled|mature|reconcil", "latest outcome and secondary snapshots before cutoff"),
        "small_cohort": (r"at least \d+ confirmed|sample|cohort", "denominators and any signed minimum"),
    }
    for tag, (pattern, evidence) in conditions.items():
        if re.search(pattern, q):
            checks[tag] = evidence
    if any(row["tests"] for row in rows):
        checks["completed_comparison"] = "assigned arms, actual controls and aligned outcome/guardrail evidence"
    if any(row["limit"] and "trafficking handoff" in row["limit"]["reason"].lower() for row in rows):
        checks["creative"] = conditions["creative"][1]
    return checks


def critique(model, case, checks, plan, rules, observations):
    high_risk = set(checks) & {"benchmark", "creative", "completed_comparison", "test_feasibility", "pending"}
    if not high_risk or not model.model:
        return [], None
    evidence = {ref["source_id"]: ref["detail"] for ref in plan["evidence_refs_json"]}
    decision = {key: plan[key] for key in ("allocations_json", "unallocated_budget_usd",
                                         "rationale", "comparisons_json", "decision_metrics_json", "creative_recommendations_json")}
    prompt = (
        "You are a hostile internal marketing reviewer. Did you even read the problem statement? "
        "Call out one concrete material mistake, including profanity if deserved, or return {}. "
        "Contract: Use cutoff-visible, eligible evidence, settled qualifying outcomes and the guardrail. "
        "Keep unsupported spend unallocated. Respect comparability, serving windows and test feasibility. "
        "Never use a proxy as the qualifying outcome or infer causation from a confounded comparison. "
        "Return one JSON object with keys requirement (exact key from checks), evidence_id (exact available "
        "source ID, or null if proof is missing), objection and fix. Do not propose funding without proof.\n"
        f"Client request: {case}\nChecks: {checks}\nMethods: "
        f"{[x['rule'] for x in rules]}\nDraft: {json.dumps(decision, ensure_ascii=False)[:5200]}"
        f"\nEvidence: {json.dumps(evidence, ensure_ascii=False)[:5200]}"
    )
    answer, usage = model.generate(prompt, limit=175)
    start = answer.find("{")
    if start < 0:
        return [], usage
    try:
        item, _ = json.JSONDecoder().raw_decode(answer[start:])
    except ValueError:
        return [], usage
    if (not isinstance(item, dict) or item.get("requirement") not in checks
            or item.get("evidence_id") is not None and (not isinstance(item["evidence_id"], str) or item["evidence_id"] not in evidence)
            or not all(isinstance(item.get(key), str) and item[key].strip() for key in ("objection", "fix"))):
        return [], usage
    item["changed_plan"] = False
    item["resolution"] = "Advisory critique. Allocation changes require verified evidence and deterministic recalculation."
    if item["requirement"] == "creative" and not plan["allocations_json"] and not plan["creative_recommendations_json"]:
        item["resolution"] = "No booking. Request the served asset or verified caption before reconsidering."
        plan["rationale"] += " Request the served asset or verified caption before reconsidering creative clearance."
        item["changed_plan"] = True
    if item["requirement"] == "creative":
        observed = next((o for o in observations if o.get("verified")
                         and o["ad_id"] == item["evidence_id"]), None)
        if observed:
            for rec in plan["creative_recommendations_json"]:
                if rec["ad_variant_id"] == observed["ad_id"] and rec["element"] == "approved creative":
                    verified = f"Keep the verified served creative. {observed['detail']}"
                    if rec["proposed_change"] != verified:
                        rec["proposed_change"] = verified
                        item["changed_plan"] = True
                        item["resolution"] = "Replaced the draft description with the verified served observation."
    return [item], usage

