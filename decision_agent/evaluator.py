import hashlib
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from comparisons import can_pool_arm, test_awaits_approval
from artwork import approved_address, production_rule
from placement import STILLS, playback, signed_rows
from planner import candidates, decision_metric, shared_cap, statistics


def valid_placement_observation(row, observation, refs):
    if (not observation or observation.get("verified") is not True
            or row["ad"]["ad_id"] not in refs or not observation.get("detail")
            or observation.get("ad_id") != row["ad"]["ad_id"]
            or observation.get("scope_id") != row["scope"]["scope_id"]
            or observation.get("limit_id") != row["limit"]["limit_id"]):
        return False
    window = playback(row)
    observed_window = observation.get("window")
    if (tuple(observed_window) if observed_window is not None else None) != window:
        return False
    method = observation.get("verification_method")
    reason = row["limit"]["reason"].lower()
    if method == "caption":
        copy = row["ad"]["ad_copy"] or ""
        allowed = ("telugu body copy" in reason if re.search(r"[\u0c00-\u0c7f]", copy)
                   else "only the english body copy" in reason and bool(re.search(r"[A-Za-z]", copy)))
        return allowed and copy in observation["detail"]
    if method != "visual":
        return False
    second = observation.get("verified_second")
    if second is None:
        return Path(row["ad"]["media_path"] or "").suffix.lower() in STILLS
    if not isinstance(second, (int, float)) or window is None:
        return False
    duration = re.search(r"maximum (\d+(?:\.\d+)?)-second", reason)
    if duration and window[1] - window[0] > float(duration[1]) + 1e-9:
        return False
    if "opening second" in reason and second - window[0] >= 1:
        return False
    ms = round(second * 1000)
    return (second in observation.get("sampled_seconds", [])
            and f"{second:.3f}s" in observation["detail"]
            and any(r["segment_start_ms"] <= ms < r["segment_end_ms"] for r in row["segments"]))


def comparison_issues(case, comparisons, rows, refs, balance, issues):
    designs = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for design in row["tests"]:
            designs[design["comparison_id"]][design["arm_id"]].append((design, row))
    expected_completed = {cid for cid, groups in designs.items() if len(groups) >= 2}
    analyzed = [c["comparison_id"] for c in comparisons if c["status"] == "analyzed"]
    if set(analyzed) != expected_completed or len(analyzed) != len(expected_completed):
        issues.append("Completed comparisons missing, duplicated or outside the cutoff")
    for comparison in comparisons:
        if comparison["status"] == "analyzed":
            cid = comparison["comparison_id"]
            groups = designs[cid]
            arm_results = comparison["arm_results"]
            if (cid not in refs or set(comparison["arms"]) != set(groups)
                    or {a["arm_id"] for a in arm_results} != set(groups) or len(arm_results) != len(groups)):
                issues.append(f"Incomplete or unknown test arms for {cid}")
            for arm in arm_results:
                if arm["arm_id"] not in groups:
                    continue
                entries = groups[arm["arm_id"]]
                members = {r["delivery"]["delivery_id"]: r for _, r in entries}
                if set(arm["delivery_ids"]) != set(members) or len(arm["delivery_ids"]) != len(members):
                    issues.append(f"Incorrect delivery membership for {cid}/{arm['arm_id']}")
                poolable = can_pool_arm([d for d, _ in entries])
                if arm.get("pooled", True) != poolable:
                    issues.append(f"Unsupported pool for {cid}/{arm['arm_id']}")
                if poolable:
                    expected = statistics(case, list(members.values()))
                else:
                    fields = statistics(case, list(members.values()))
                    expected = {k: "unavailable" if k.endswith("_status") else None for k in fields}
                if any(arm.get(k) != v for k, v in expected.items()):
                    issues.append(f"Test outcome arithmetic mismatch for {cid}/{arm['arm_id']}")
                member_results = arm.get("delivery_results", [])
                if not poolable and {r["delivery_id"] for r in member_results} != set(members):
                    issues.append(f"Incomplete per-delivery findings for {cid}/{arm['arm_id']}")
                for member in member_results:
                    row = members.get(member["delivery_id"])
                    if not row or any(member.get(k) != v for k, v in statistics(case, [row]).items()):
                        issues.append(f"Test delivery arithmetic mismatch for {member['delivery_id']}")
            continue
        if (comparison["status"] != "proposed" or comparison.get("comparison_id") is not None
                or len(comparison["arms"]) != 2 or not comparison["varied"]
                or not comparison["held_fixed"] or not comparison["decision_rule"]):
            issues.append("Incomplete test design")
        if (test_awaits_approval(case)
                and (comparison.get("approval_required") is not True
                     or comparison.get("test_ready") is not False or case["case_id"] not in refs)):
            issues.append("Proposed test must wait for the client's approval")
        for offer in [comparison, *comparison.get("slot_options", [])]:
            if "estimated_cost_usd" in offer:
                cost = usd(offer["estimated_cost_usd"])
                if cost is None or cost < 0 or usd(offer.get("available_for_test_usd")) != balance:
                    issues.append("Test price or rollout balance invalid")
                elif offer.get("fits_budget") != (cost <= balance):
                    issues.append("Test budget verdict disagrees with balance")
                if cost is not None and "media_per_arm_usd" in offer:
                    media, fee = usd(offer["media_per_arm_usd"]), usd(offer["one_time_fee_usd"])
                    if media is None or fee is None or abs(cost - 2 * media - fee) > Decimal("0.001"):
                        issues.append("Test estimate omits prices or fees")
            if "fits_deadline" in offer and offer["fits_deadline"] != (
                    offer["result_date"] <= offer.get("test_deadline", case["decision_deadline"])):
                issues.append("Test timing verdict disagrees with deadline")
            if all(k in offer for k in ("start_date", "delivery_days", "reporting_days", "result_date")):
                result = date.fromisoformat(offer["start_date"]) + timedelta(
                    days=offer["delivery_days"] + offer["reporting_days"])
                if result.isoformat() != offer["result_date"]:
                    issues.append("Test readout omits delivery or reporting days")


def usd(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() else None
    except InvalidOperation:
        return None


def evaluate(case, plan, trace, evidence):
    # Reject malformed decision records before arithmetic or indexing them.  Do
    # not substitute empty lists for absent evidence or allocations: that can
    # turn an incomplete record into an apparently valid decision.
    case_id = case.get("case_id") if isinstance(case, dict) else None
    def invalid(message):
        return dict(case_id=case_id, verdict="fail", issues=[message], review=[],
                    deliveries=0, funded=0, comparisons=0, unallocated=None)

    if not isinstance(case, dict) or not isinstance(plan, dict) or not isinstance(trace, dict):
        return invalid("Case, plan and trace must be objects")
    required_case = ("case_id", "campaign_id", "as_of", "question", "budget_usd", "incentive_cost_usd",
                     "outcome_value_usd", "objective", "success_event", "secondary_metric",
                     "secondary_operator", "secondary_limit_pct", "decision_deadline")
    if any(name not in case or (case[name] is None and name not in
           ("incentive_cost_usd", "outcome_value_usd")) for name in required_case):
        return invalid("Missing required case field")
    if usd(case["budget_usd"]) is None or usd(case["budget_usd"]) < 0:
        return invalid("Invalid case budget")
    for name in ("allocations_json", "decision_metrics_json", "evidence_refs_json", "comparisons_json"):
        if not isinstance(plan.get(name), list):
            return invalid(f"Missing or invalid {name}")
    if "unallocated_budget_usd" not in plan:
        return invalid("Missing unallocated budget")
    for allocation in plan["allocations_json"]:
        if (not isinstance(allocation, dict) or not isinstance(allocation.get("scope"), dict)
                or not isinstance(allocation["scope"].get("scope_id"), str)
                or not isinstance(allocation.get("ad_variant_id"), str)
                or "allocation_usd" not in allocation):
            return invalid("Malformed allocation")
    for metric in plan["decision_metrics_json"]:
        if (not isinstance(metric, dict) or not isinstance(metric.get("scope"), dict)
                or not isinstance(metric["scope"].get("scope_id"), str)
                or not isinstance(metric.get("ad_variant_id"), str)):
            return invalid("Malformed decision metric")
    if any(not isinstance(ref, dict) or not isinstance(ref.get("source_id"), str)
           for ref in plan["evidence_refs_json"]):
        return invalid("Malformed evidence reference")
    for c in plan["comparisons_json"]:
        if (not isinstance(c, dict) or c.get("status") not in ("analyzed", "proposed")
                or not isinstance(c.get("arms"), list)):
            return invalid("Malformed comparison")
        if c["status"] == "analyzed":
            arms = c.get("arm_results")
            if (not isinstance(c.get("comparison_id"), str) or not isinstance(arms, list)
                    or any(not isinstance(a, dict) or not isinstance(a.get("arm_id"), str)
                           or not isinstance(a.get("delivery_ids"), list)
                           or not isinstance(a.get("delivery_results", []), list)
                           or any(not isinstance(m, dict) or not isinstance(m.get("delivery_id"), str)
                                  for m in a.get("delivery_results", [])) for a in arms)
                    or any(not isinstance(a, str) for a in c["arms"])):
                return invalid("Malformed analyzed comparison")
        else:
            if (any(k not in c for k in ("varied", "held_fixed", "decision_rule"))
                    or not isinstance(c.get("slot_options", []), list)
                    or any(not isinstance(o, dict) for o in c.get("slot_options", []))):
                return invalid("Malformed proposed comparison")
            for offer in [c, *c.get("slot_options", [])]:
                if ("media_per_arm_usd" in offer and "one_time_fee_usd" not in offer
                        or "fits_deadline" in offer and not isinstance(offer.get("result_date"), str)):
                    return invalid("Malformed comparison offer")
                if all(k in offer for k in ("start_date", "delivery_days", "reporting_days", "result_date")):
                    try:
                        date.fromisoformat(offer["start_date"])
                        if any(type(offer[k]) is not int for k in ("delivery_days", "reporting_days")):
                            raise ValueError
                        date.fromisoformat(offer["result_date"])
                    except (ValueError, TypeError, OverflowError):
                        return invalid("Malformed comparison timing")
    if (not isinstance(trace.get("evidence"), list) or "brief" not in trace
            or any(not isinstance(row, dict) or not isinstance(row.get("delivery"), dict)
                   or not isinstance(row["delivery"].get("delivery_id"), str)
                   for row in trace["evidence"])):
        return invalid("Missing or malformed trace evidence")
    for name in ("placement_observations", "production_observations"):
        if name in trace and (not isinstance(trace[name], list)
                              or any(not isinstance(o, dict) for o in trace[name])):
            return invalid(f"Malformed {name}")
    if any(not all(k in o for k in ("scope_id", "ad_id", "cleared", "status"))
           or (o.get("cleared") and "crop_percent" not in o)
           for o in trace.get("production_observations", [])):
        return invalid("Malformed production observation")
    if "model_errors" in trace and not isinstance(trace["model_errors"], list):
        return invalid("Malformed model error record")
    issues, review = [], []
    if "model_errors" not in trace:
        review.append("Model error record missing")
    raw_amounts = [plan["unallocated_budget_usd"], *(a["allocation_usd"] for a in plan["allocations_json"])]
    def whole_cents(value):
        amount = usd(value)
        if amount is None:
            return False
        _, digits, exponent = amount.as_tuple()
        return exponent >= -2 or all(d == 0 for d in digits[max(0, len(digits) + exponent + 2):])
    if any(not whole_cents(x) for x in raw_amounts):
        return dict(case_id=case["case_id"], verdict="fail", issues=["Invalid or non-cent money amount"],
                    review=[], deliveries=0, funded=0, comparisons=0, unallocated=str(raw_amounts[0]))
    budget = usd(case["budget_usd"])
    if any(usd(x) < 0 or usd(x) > budget for x in raw_amounts):
        return invalid("Money amount outside case budget")
    cutoff = case["as_of"]
    rows = list(evidence.performance(case))
    expected_deliveries = {x["delivery"]["delivery_id"]: x for x in rows}
    traced = {x["delivery"]["delivery_id"]: x for x in trace["evidence"]}
    brief = evidence.brief(case["campaign_id"])[0]
    if traced != expected_deliveries or len(trace["evidence"]) != len(rows) or trace["brief"] != brief:
        issues.append("Wrong brief, stale snapshots, duplicate delivery, or incomplete evidence retrieval")
    refs = {x["source_id"] for x in plan["evidence_refs_json"]}
    known_refs = {brief, case["case_id"]}
    if brief not in refs:
        issues.append("Campaign brief is not cited")
    for row in rows:
        known_refs.update([row["scope"]["scope_id"], row["ad"]["ad_id"], row["ad"]["media_path"]])
        known_refs.update(test["comparison_id"] for test in row["tests"])
        attached = [(row["delivery"], "delivery_id", "delivery_date"),
                    (row["outcome"], "report_id", "reported_on"),
                    (row["secondary"], "report_id", "reported_on"),
                    (row["routing_audit"], "report_id", "reported_on"),
                    (row["limit"], "limit_id", "reported_on")]
        attached.extend((r, "report_id", "reported_on") for r in row["funnel"] + row["other_outcomes"])
        attached.extend((r, "segment_report_id", "reported_on") for r in row["segments"])
        for src, field, dated in attached:
            if src:
                known_refs.add(src[field])
                required = field != "segment_report_id"
                if src[dated] > cutoff or src.get("effective_on", cutoff) > cutoff or (required and src[field] not in refs):
                    issues.append(f"Uncited or post-cutoff evidence {src[field]}")
    for reference in refs - known_refs:
        issues.append(f"Evidence source is outside the case or cutoff: {reference}")
    selection = trace.get("placement_selection")
    signed = signed_rows(rows)
    if signed and selection is None:
        issues.append("Signed placements bypassed the creative verification stage")
    if selection:
        for row in signed:
            if row["ad"]["ad_id"] != selection:
                continue
            observation = next((o for o in trace.get("placement_observations", [])
                                if o.get("delivery_id") == row["delivery"]["delivery_id"]), None)
            if not valid_placement_observation(row, observation, refs):
                issues.append(f"Signed placement lacks exact served evidence: {selection}")
        if not any(r["ad"]["ad_id"] == selection for r in signed):
            issues.append("Creative selection is outside the signed placements")
    production = None
    rule = production_rule(case["question"])
    if rule is not None:
        production = set()
        expected = {(r["scope"]["scope_id"], r["ad"]["ad_id"]): r for r in rows
                    if r["scope"]["eligible"] and not r.get("reference_only")
                    and r["ad"]["ad_source"] == "campaign"}
        observations = trace.get("production_observations", [])
        if ({(r["scope_id"], r["ad_id"]) for r in observations} != set(expected)
                or len(observations) != len(expected)):
            issues.append("Missing or duplicate required production inspections")
        for obs in observations:
            key = obs["scope_id"], obs["ad_id"]
            row = expected.get(key)
            if not row or not obs["cleared"]:
                continue
            asset = row["ad"]["media_path"]
            width, height = obs.get("source_size", (0, 0))
            quote = obs.get("copy_quote", "")
            if (not rule["authorized"] or obs["crop_percent"] != rule["percent"]
                    or not asset or obs["asset"] != asset or asset not in refs
                    or hashlib.sha256((evidence.path / asset).read_bytes()).hexdigest() != obs.get("source_sha256")
                    or not width or not height
                    or list(obs.get("served_size", ())) != [width, int(height * rule["percent"] / 100)]
                    or obs.get("cta") != row["ad"]["cta"] or not quote or quote not in (row["ad"]["ad_copy"] or "")
                    or approved_address(obs.get("served_text", ""), rule["locality"], row["scope"]["region"]) is not True):
                issues.append(f"Unsupported artwork clearance: {key}")
                continue
            production.add(key)
        if any(obs["status"] == "unverified" for obs in observations):
            review.append("Signed artwork needs address or copy verification")
    by_key = {x["key"]: x for x in candidates(case, rows, trace.get("placement_selection"), production)}
    totals = defaultdict(Decimal)
    shared_ads, combined_cap = shared_cap(case)
    shared_total = sum(Decimal(str(a["allocation_usd"])) for a in plan["allocations_json"]
                       if a["ad_variant_id"] in shared_ads)
    if combined_cap and shared_total > Decimal(str(combined_cap[1])):
        issues.append("Combined signed rollout cap exceeded")
    seen = set()
    metrics = {(x["scope"]["scope_id"], x["ad_variant_id"]): x
               for x in plan["decision_metrics_json"]}
    if set(metrics) != set(by_key) or len(metrics) != len(plan["decision_metrics_json"]):
        issues.append("Incomplete decision metric coverage")
    for key, item in metrics.items():
        if key not in by_key:
            continue
        option = by_key[key]
        expected = decision_metric(case, option)
        for metric in ("primary", "secondary", "additional_guardrails", "delivery_ids"):
            if item.get(metric) != expected.get(metric):
                issues.append(f"{metric} differs from cutoff evidence for {key}")
    for allocation in plan["allocations_json"]:
        sid, aid = allocation["scope"]["scope_id"], allocation["ad_variant_id"]
        key = sid, aid
        option = by_key.get(key)
        amt = Decimal(str(allocation["allocation_usd"]))
        if key in seen or amt <= 0:
            issues.append(f"Invalid or duplicate allocation for {key}")
        seen.add(key)
        totals[sid] += amt
        if not option:
            issues.append(f"No historical evidence for {key}")
            continue
        if option["reason"] is not None or amt > Decimal(str(option["cap"])):
            issues.append(f"Unsupported allocation {key}: {option['reason'] or 'cap exceeded'}")
        if option["full"] and (len(plan["allocations_json"]) != 1 or amt != Decimal(str(option["amount"]))):
            issues.append(f"Indivisible booking amount violated for {key}")
    for scope in {x["scope"]["scope_id"]: x["scope"] for x in rows}.values():
        cap = scope["max_spend_usd"]
        if cap is not None and totals[scope["scope_id"]] > Decimal(str(cap)):
            issues.append(f"Shared cap exceeded in {scope['scope_id']}")
    balance = Decimal(str(plan["unallocated_budget_usd"]))
    if balance < 0 or balance + sum(totals.values()) != Decimal(case["budget_usd"]):
        issues.append("Spend plus unallocated does not equal the budget")
    if balance > 0:
        for option in by_key.values():
            if option["reason"] is not None:
                continue
            sid, aid = option["key"]
            used = sum(Decimal(str(x["allocation_usd"])) for x in plan["allocations_json"]
                       if x["scope"]["scope_id"] == sid and x["ad_variant_id"] == aid)
            own_room = Decimal(str(option["cap"])) - used
            scope_room = Decimal(str(option["scope_cap"])) - totals[sid]
            group_room = Decimal(str(combined_cap[1])) - shared_total if aid in shared_ads else balance
            available = min(own_room, scope_room, group_room, balance)
            if option["full"]:
                if not seen and available >= Decimal(str(option["amount"])):
                    issues.append(f"Feasible whole booking left unallocated: {option['key']}")
            elif available >= Decimal("0.01"):
                issues.append(f"Approved capacity left unallocated: {option['key']}")
    for key in seen:
        if key not in by_key:
            continue
        funded = by_key[key]
        if funded["reason"] is not None or funded["score"] is None:
            continue
        if funded["full"]:
            if funded["score"] is not None and any(
                    other["reason"] is None and other["full"] and other["score"] is not None
                    and other["score"] > funded["score"]
                    for other in by_key.values()):
                issues.append(f"Better eligible complete block than {key}")
            continue
        for option in by_key.values():
            if option["reason"] is not None or option["score"] is None or option["score"] <= funded["score"]:
                continue
            sid, aid = option["key"]
            used = next((x["allocation_usd"] for x in plan["allocations_json"]
                         if x["scope"]["scope_id"] == sid and x["ad_variant_id"] == aid), 0)
            own_room = option["cap"] - float(used)
            shared_room = option["scope_cap"] - float(totals[sid])
            shared_room_available = (aid not in shared_ads or key[1] in shared_ads
                                     or shared_total < Decimal(str(combined_cap[1])))
            if shared_room_available and own_room > 0.011 and (sid == key[0] or shared_room > 0.011):
                issues.append(f"Stronger supported allocation still available: {option['key']}")
    comparison_issues(case, plan["comparisons_json"], rows, refs, balance, issues)
    if trace.get("placement_selection") == "":
        review.append("Signed creative cue needs manual verification")
    if trace.get("model_errors"):
        review.append("Model/media tool error")
    if any(c.get("treatment_draft_required") for c in plan["comparisons_json"]):
        review.append("Proposed treatment needs copy approval")
    return dict(case_id=case["case_id"], verdict="fail" if issues else "review" if review else "pass",
                issues=issues, review=review, deliveries=len(rows), funded=len(seen),
                comparisons=len(plan["comparisons_json"]), unallocated=str(balance))


def write_reports(directory, verdicts, usage, mode):
    counts = Counter(v["verdict"] for v in verdicts)
    lines = ["# End-to-end evaluation", "",
             f"Run {mode}. Evaluated {len(verdicts)} cases. "
             f"Pass {counts['pass']}, review {counts['review']}, fail {counts['fail']}.",
             "", "Automated checks cover evidence, arithmetic, comparison arms, spend and capacity. "
             "Creative claims and client-specific interpretation require qualitative review.",
             "", "| Case | Verdict | Evidence and decision checks |", "| --- | --- | --- |"]
    for v in verdicts:
        details = "; ".join(v["issues"] + v["review"]) or "Cutoff, citations, metrics, limits and applicable test checks passed."
        lines.append(f"| {v['case_id']} | {v['verdict']} | {v['deliveries']} deliveries, "
                     f"{v['funded']} bookings, {v['comparisons']} comparisons, "
                     f"${v['unallocated']} unallocated. {details} |")
    (directory / "evaluation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    per_model = defaultdict(Counter)
    for u in usage:
        a = per_model[u["provider"], u["model"]]
        a["cached" if u["cached"] else "calls"] += 1
        a["input"] += u["input_tokens"]
        a["output"] += u["output_tokens"]
        if not u["cached"]:
            a["live_input"] += u["input_tokens"]
            a["live_output"] += u["output_tokens"]
    lines = ["# Model usage", "", f"Run {mode} generated {len(verdicts)} requests.", "",
             "| Provider | Model | Live calls | Cache hits | Live input | Live output | All input | All output | API cost |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for (provider, model), a in sorted(per_model.items()):
        lines.append(f"| {provider} | {model} | {a['calls']} | {a['cached']} | {a['live_input']} | "
                     f"{a['live_output']} | {a['input']} | {a['output']} | $0.00 |")
    tokens = sum(a["input"] + a["output"] for a in per_model.values())
    live = sum(a["live_input"] + a["live_output"] for a in per_model.values())
    calls = sum(a["calls"] for a in per_model.values())
    lines += ["", f"Total live calls {calls}. Total live tokens {live:,}. Total logical tokens "
              f"(including cache hits) {tokens:,}. Average logical tokens per case "
              f"{tokens / max(len(verdicts), 1):.2f}.",
              "", "Estimated paid API cost $0.00 total and $0.00 per request. Inference ran in the configured Ollama runtime. "
              "Hardware, electricity and development usage are outside this estimate."]
    (directory / "usage_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
