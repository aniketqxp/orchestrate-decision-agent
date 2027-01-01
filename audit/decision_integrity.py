"""Independently check an archived Orchestrate submission against raw SQLite evidence."""

import argparse
import csv
import hashlib
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile


FIELDS = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)
D = Decimal
BOOK_BLOCK = re.compile(r"no partial blocks|full-budget alternatives", re.I)
SIGNED = re.compile(r"signed trafficking handoff", re.I)
ARTWORK = re.compile(r"shows the correct location or displays no other store address", re.I)
FREE_TEXT_CREATIVE = re.compile(r"placement approval requires the shipped creative", re.I)
INCOMPATIBLE = re.compile(
    r"did not use|never used|audience expansion|paced to the|cannot clear .*overlap|"
    r"only households that responded|repeat shoppers|no cross-list|unlinked roster|"
    r"cannot be joined back|overlap remains|duplicate subjects", re.I)
DISJOINT = re.compile(
    r"disjoint subjects|one eligible assignment per subject|roster passed deduplication|"
    r"distinct eligible keys across the entire experiment|non.overlapping (?:recipients|subjects)", re.I)


def cents(value):
    try:
        result = D(str(value)) * 100
        return int(result) if result.is_finite() and result == result.to_integral_value() else None
    except (ValueError, InvalidOperation):
        return None


def group(rows, *keys):
    result = defaultdict(list)
    for row in rows:
        result[tuple(row[key] for key in keys)].append(row)
    return result


def close(value, expected):
    if expected is None:
        return value is None
    return (type(value) in (int, float) and math.isfinite(value)
            and math.isclose(value, float(expected), abs_tol=1e-7, rel_tol=1e-10))


def visible_latest(rows, cutoff):
    visible = [r for r in rows if r["reported_on"] <= cutoff and r.get("effective_on", cutoff) <= cutoff]
    def order(row):
        identifier = row.get("limit_id", row.get("report_id", "row_0"))
        suffix = re.search(r"\d+$", identifier)
        return row["reported_on"], row.get("effective_on", ""), int(suffix[0]) if suffix else 0
    return max(visible, key=order, default=None)


def settled(snapshot, field, cutoff):
    return (bool(snapshot) and snapshot[field] is not None
            and (not snapshot["settles_on"] or snapshot["settles_on"] <= cutoff))


class RawRecords:
    def __init__(self, dataset):
        self.tables, self.refs = {}, {}
        for name in ("case_scopes", "ads", "delivery_report", "outcome_reports",
                     "secondary_reports", "ad_limits", "ab_tests", "video_segment_metrics"):
            path = (dataset / f"{name}.sqlite").resolve().as_uri() + "?mode=ro"
            with sqlite3.connect(path, uri=True) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{name}"')]
            self.tables[name] = rows
            for row in rows:
                key = {
                    "case_scopes": "scope_id", "ads": "ad_id", "delivery_report": "delivery_id",
                    "ad_limits": "limit_id", "video_segment_metrics": "segment_report_id",
                    "ab_tests": "comparison_id",
                }.get(name, "report_id")
                self.refs.setdefault(row[key], []).append(row)
        self.scopes = {r["scope_id"]: r for r in self.tables["case_scopes"]}
        self.ads = {r["ad_id"]: r for r in self.tables["ads"]}
        self.deliveries = group(self.tables["delivery_report"], "scope_id")
        self.tests = group(self.tables["ab_tests"], "delivery_id")
        self.outcomes = group(self.tables["outcome_reports"], "delivery_id", "event")
        self.secondary = group(self.tables["secondary_reports"], "delivery_id", "metric")
        self.limits = group(self.tables["ad_limits"], "scope_id", "ad_id")
        self.segments = group(self.tables["video_segment_metrics"], "delivery_id")

    def case_rows(self, case):
        cutoff = case["as_of"]
        named_refs = set(re.findall(r"\bdelivery_\d+\b", case["question"]))
        scopes = [s for s in self.scopes.values() if s["case_id"] == case["case_id"]]
        deliveries = [d for s in scopes for d in self.deliveries[s["scope_id"],]]
        local_ids = {d["delivery_id"] for d in deliveries}
        deliveries += [r for ref in named_refs - local_ids for r in self.refs.get(ref, [])]
        rows = {}
        for d in deliveries:
            ad = self.ads[d["ad_id"]]
            if d["delivery_date"] > cutoff or ad["campaign_id"] != case["campaign_id"]:
                continue
            ident = d["delivery_id"]
            rows[ident] = {
                "d": d, "ad": ad, "s": self.scopes[d["scope_id"]], "reference": ident not in local_ids,
                "limit": visible_latest(self.limits[d["scope_id"], d["ad_id"]], cutoff),
                "out": visible_latest([r for r in self.outcomes[ident, case["success_event"]]
                                       if r["stage"] == "outcome"], cutoff),
                "side": visible_latest(self.secondary[ident, case["secondary_metric"]], cutoff),
                "routing": visible_latest(self.secondary[ident, "live_mode_misrouting_rate"], cutoff),
            }
        return rows

    def observations(self, case, records):
        cutoff = case["as_of"]
        primary = [r["out"] for r in records]
        secondary = [r["side"] for r in records]
        spend = sum(D(str(r["d"]["spend_usd"])) for r in records)
        count = sum(r["count"] for r in primary) if all(r and r["count"] is not None for r in primary) else None
        present = all(r and r["denominator"] and r["numerator"] is not None for r in secondary)
        n = sum(r["numerator"] for r in secondary) if present else None
        d = sum(r["denominator"] for r in secondary) if present else None
        rate = D(n * 100) / d if d else None
        allowed = None
        if rate is not None and all(settled(r, "numerator", cutoff) for r in secondary):
            limit = D(case["secondary_limit_pct"])
            allowed = rate <= limit if case["secondary_operator"] == "<=" else rate >= limit
        return {"spend": spend, "count": count, "numerator": n, "denominator": d, "rate": rate,
                "cpa": spend / count if count else None, "passes": allowed,
                "outcome_settled": all(settled(r, "count", cutoff) for r in primary)}


def shared_terms(case):
    members = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", case["question"], re.I)
    if not members:
        return set(), None
    snapshots = re.findall(
        r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)",
        case["question"], re.I)
    visible = [(day, cents(cap)) for day, cap in snapshots if day <= case["as_of"]]
    return (set(members.groups()), max(visible)[1]) if visible else (set(), None)


def audit_visual(raw, case, records, trace, key):
    scope, ad = key
    known = {row["d"]["delivery_id"]: row for row in records}
    for observed in trace.get("placement_observations", []):
        row = known.get(observed.get("delivery_id"))
        if (not row or observed.get("verified") is not True
                or (observed.get("scope_id"), observed.get("ad_id")) != (scope, ad)
                or observed.get("limit_id") != (row["limit"] or {}).get("limit_id")):
            continue
        reason = row["limit"]["reason"].lower()
        if observed.get("verification_method") == "caption":
            copy = row["ad"]["ad_copy"] or ""
            telugu = bool(re.search(r"[\u0c00-\u0c7f]", copy))
            if copy and copy in observed.get("detail", "") and (
                    ("telugu body copy" in reason and telugu)
                    or ("only the english body copy" in reason and not telugu and re.search("[A-Za-z]", copy))):
                return True
            continue
        if observed.get("verification_method") != "visual" or not observed.get("detail"):
            continue
        second = observed.get("verified_second")
        if second is None and Path(row["ad"]["media_path"]).suffix.lower() in {".jpeg", ".png", ".jpg", ".webp"}:
            return True
        if type(second) not in (float, int) or not math.isfinite(second):
            continue
        frames = [s for s in raw.segments[row["d"]["delivery_id"],] if s["reported_on"] <= case["as_of"]]
        if not frames:
            continue
        start_ms = min(s["segment_start_ms"] for s in frames)
        end_ms = max(s["segment_end_ms"] for s in frames)
        limit = re.search(r"maximum (\d+(?:\.\d+)?)-second", reason)
        if limit and end_ms - start_ms > 1000 * float(limit[1]):
            continue
        ms = round(second * 1000)
        if "opening second" in reason and ms - start_ms >= 1000:
            continue
        if (second in observed.get("sampled_seconds", []) and any(
                s["segment_start_ms"] <= ms < s["segment_end_ms"] for s in frames)):
            return True
    return False


def choice_facts(raw, case, rows, trace):
    grouped = defaultdict(list)
    for row in rows.values():
        if not row["reference"]:
            grouped[row["s"]["scope_id"], row["ad"]["ad_id"]].append(row)
    question = case["question"]
    cutoff = case["as_of"]
    minimum = re.search(r"at least (\d+) confirmed", question, re.I)
    minimum = int(minimum[1]) if minimum else 1
    budget = cents(case["budget_usd"])
    blocks = bool(BOOK_BLOCK.search(question))
    terms = {ad: D(value) for value, ad in re.findall(
        r"\$(\d+(?:\.\d+)?)(?: per qualifying unit)? for (ad_\d+)", question)}
    restricted = bool(FREE_TEXT_CREATIVE.search(question))
    signed = any(SIGNED.search((row["limit"] or {}).get("reason", ""))
                 and not row["reference"] and row["s"]["eligible"] == 1
                 and row["ad"]["ad_source"] == "campaign" for row in rows.values())
    artwork = bool(ARTWORK.search(question))
    option_map = {}
    for key, records in grouped.items():
        scope, ad, record_limit = (records[0][k] for k in ("s", "ad", "limit"))
        terms_for_ad = record_limit or {}
        stats = raw.observations(case, records)
        spend, count = stats["spend"], stats["count"]
        secondary_pass = stats["passes"]
        pace = D(count) / spend if count and spend else D(0)
        scope_cap = cents(scope["max_spend_usd"])
        floor_cap = min(budget, scope_cap) if scope_cap is not None else budget
        ad_cap = cents(terms_for_ad.get("max_spend_usd"))
        limit = min(floor_cap, ad_cap) if ad_cap is not None else floor_cap
        capacity = terms_for_ad.get("remaining_capacity")
        if capacity is not None and pace:
            limit = min(limit, int(D(capacity * 100) * spend / count))
        price = (ad_cap if ad_cap is not None else budget) if blocks else None
        forecast = (int(D(price) * count / (spend * 100)) if pace else 0) if blocks else None
        quote = re.search(r"Contribution is \$(\d+(?:\.\d+)?)", terms_for_ad.get("reason", ""), re.I)
        unit = D(quote[1]) if quote else terms.get(key[1], D(case.get("outcome_value_usd") or "0"))
        unit -= D(case.get("incentive_cost_usd") or "0")
        score = D(forecast) if blocks and case["objective"] == "max_confirmed_outcomes" else pace
        if case["objective"] == "net_value":
            score = unit * forecast - D(price) / 100 if blocks else unit * pace - 1
        reasons = []
        if ad["ad_source"] != "campaign" or scope["eligible"] != 1:
            reasons.append("ineligible_or_peer")
        if not stats["outcome_settled"] or not count or count < minimum or not spend:
            reasons.append("insufficient_settled_qualifying_outcomes")
        if secondary_pass is not True:
            reasons.append("unsettled_or_failed_guardrail")
        if "zero live-mode misroutes" in question.lower() and any(
                not settled(r["routing"], "numerator", cutoff)
                or not r["routing"]["denominator"] or r["routing"]["numerator"] != 0 for r in records):
            reasons.append("uncleared_routing_audit")
        if not limit or blocks and price > limit or score <= 0:
            reasons.append("no_viable_booking")
        if signed and not audit_visual(raw, case, records, trace, key):
            reasons.append("unverified_signed_creative")
        if artwork:
            obs = next((x for x in trace.get("production_observations", [])
                        if (x["scope_id"], x["ad_id"]) == key), {})
            if not (obs.get("cleared") is True and obs.get("asset") == ad["media_path"]
                    and obs.get("cta") == ad["cta"] and obs.get("copy_quote")
                    and obs["copy_quote"] in (ad["ad_copy"] or "")):
                reasons.append("uncleared_production_artwork")
        option_map[key] = {"cap": limit, "scope_cap": floor_cap, "price": price, "score": score,
                           "reasons": reasons, "stats": stats}
    qualification = "free_text_creative_unmodeled" if restricted else (
        "conditional_on_creative_trace" if signed or artwork else "independent")
    return option_map, qualification


def best_score(options, budget, members, shared_limit):
    # The columns are ad/scope dollars. Each intersects the budget with one scope and at most
    # one named ad group. This is a network-flow constraint matrix with integral optima.
    from scipy.optimize import linprog
    open_options = [(key, opt) for key, opt in options.items() if not opt["reasons"]]
    if not open_options:
        return 0.0
    if open_options[0][1]["price"] is not None:
        return max([0.0] + [float(o["score"])
                            for k, o in open_options
                            if o["price"] <= budget and (k[1] not in members or o["price"] <= shared_limit)])
    keys, facts = zip(*open_options)
    constraints, capacities = [[1] * len(keys)], [budget]
    for scope in sorted({k[0] for k in keys}):
        constraints.append([int(k[0] == scope) for k in keys])
        capacities.append(next(o["scope_cap"] for k, o in open_options if k[0] == scope))
    if members:
        constraints.append([int(k[1] in members) for k in keys])
        capacities.append(shared_limit)
    result = linprog([-float(o["score"]) / 100 for o in facts], A_ub=constraints, b_ub=capacities,
                     bounds=[(0, o["cap"]) for o in facts], method="highs")
    if not result.success:
        raise RuntimeError(f"Independent optimizer failed: {result.message}")
    if any(abs(value - round(value)) > 1e-6 for value in result.x):
        raise RuntimeError("Independent optimizer returned nonintegral cents")
    return -result.fun



def compare_stats(actual, expected, code, findings):
    for field in ("spend", "count", "numerator", "denominator", "rate", "cpa", "passes"):
        if field == "passes":
            equal = field in actual and actual[field] is expected[field]
        else:
            equal = field in actual and close(actual[field], expected[field])
        if not equal:
            findings.append(f"{code}:{field}")


def audit_comparisons(raw, case, rows, plan, remainder):
    findings, designs = [], defaultdict(lambda: defaultdict(list))
    for delivery, row in rows.items():
        if row["reference"]:
            continue
        for design in raw.tests[delivery,]:
            if design["reported_on"] <= case["as_of"]:
                designs[design["comparison_id"]][design["arm_id"]].append(design)
    expected = {k for k, v in designs.items() if len(v) > 1}
    analyzed = [c for c in plan["comparisons_json"] if c["status"] == "analyzed"]
    if Counter(c["comparison_id"] for c in analyzed) != Counter({cid: 1 for cid in expected}):
        findings.append("completed_comparison_coverage")
    for comparison in analyzed:
        cid = comparison["comparison_id"]
        results = comparison.get("arm_results", [])
        design = designs[cid]
        if (Counter(comparison["arms"]) != Counter({arm_id: 1 for arm_id in design})
                or Counter(r["arm_id"] for r in results) != Counter({arm_id: 1 for arm_id in design})):
            findings.append(f"arm_membership:{cid}")
        winner = comparison.get("best_supported_arm")
        if winner:
            assignments = [d["assignment_method"] for arm in design.values() for d in arm]
            winning_deliveries = [rows[d["delivery_id"]] for d in design.get(winner, [])]
            if not winning_deliveries or any(INCOMPATIBLE.search(text) for text in assignments):
                findings.append(f"unsupported_comparison_winner:{cid}")
            elif (raw.observations(case, winning_deliveries)["passes"] is not True
                  or not raw.observations(case, winning_deliveries)["outcome_settled"]):
                findings.append(f"winner_fails_settled_guardrail:{cid}:{winner}")
        for result in results:
            arm = result["arm_id"]
            members = {d["delivery_id"]: rows[d["delivery_id"]] for d in design.get(arm, [])}
            if Counter(result["delivery_ids"]) != Counter({d: 1 for d in members}):
                findings.append(f"delivery_membership:{cid}:{arm}")
            members_text = " ".join(d["assignment_method"] for d in design.get(arm, []))
            poolable = len(members) == 1 or bool(DISJOINT.search(members_text) and not INCOMPATIBLE.search(members_text))
            if result.get("pooled", True) and not poolable:
                findings.append(f"unsupported_pool:{cid}:{arm}")
            if result.get("pooled", True) and members:
                values = raw.observations(case, list(members.values()))
                compare_stats(result, values, f"arm_arithmetic:{cid}:{arm}", findings)
            else:
                keys = ("spend", "count", "numerator", "denominator", "rate", "cpa", "passes")
                if any(result.get(k) is not None for k in keys):
                    findings.append(f"unpooled_values:{cid}:{arm}")
            delivery_results = result.get("delivery_results", [])
            if delivery_results or not result.get("pooled", True):
                if Counter(m["delivery_id"] for m in delivery_results) != Counter({d: 1 for d in members}):
                    findings.append(f"per_delivery_coverage:{cid}:{arm}")
                for metric in delivery_results:
                    delivery = metric["delivery_id"]
                    if delivery in members:
                        compare_stats(metric, raw.observations(case, [members[delivery]]),
                                      f"delivery_arithmetic:{cid}:{arm}:{delivery}", findings)
    for proposal in (p for p in plan["comparisons_json"] if p["status"] == "proposed"):
        if len(proposal.get("arms", [])) != 2 or not proposal.get("varied") or not proposal.get("decision_rule"):
            findings.append("incomplete_proposed_test")
        for slot in [proposal, *proposal.get("slot_options", [])]:
            if "estimated_cost_usd" in slot:
                cost = cents(slot["estimated_cost_usd"])
                available = cents(slot.get("available_for_test_usd"))
                if cost is None or cost < 0 or remainder != available:
                    findings.append("bad_proposed_test_cost_or_budget")
                elif slot.get("fits_budget") is not (cost <= available):
                    findings.append("incorrect_test_budget_verdict")
                if "media_per_arm_usd" in slot:
                    media = cents(slot["media_per_arm_usd"])
                    fees = cents(slot.get("one_time_fee_usd"))
                    if media is None or fees is None or cost != media * 2 + fees:
                        findings.append("test_cost_excludes_arm_or_fee")
            if "result_date" in slot:
                when = date.fromisoformat(slot["result_date"])
                if all(k in slot for k in ("start_date", "delivery_days", "reporting_days")):
                    duration = slot["delivery_days"] + slot["reporting_days"]
                    if when != date.fromisoformat(slot["start_date"]) + timedelta(days=duration):
                        findings.append("incorrect_test_readout_date")
                deadline = slot.get("test_deadline") or case["decision_deadline"]
                if "fits_deadline" in slot and deadline and slot["fits_deadline"] is not (
                        when <= date.fromisoformat(deadline)):
                    findings.append("incorrect_test_deadline_verdict")
    return findings


def semantic_inventory(case, rows, plan):
    question = case["question"].lower()
    tests = plan["comparisons_json"]
    completed_arms = defaultdict(set)
    for row in rows.values():
        for design in row.get("designs", []):
            completed_arms[design["comparison_id"]].add(design["arm_id"])
    has_completed = any(len(arms) > 1 for arms in completed_arms.values())
    proposals = [t for t in tests if t["status"] == "proposed"]
    pending = any(r["out"] and r["out"]["count"] is None for r in rows.values())
    signed = any(SIGNED.search((r["limit"] or {}).get("reason", "")) for r in rows.values())
    priced = bool(re.search(r"\$\d+.*?(?:each|per)\s+arm", question)) or any(
        re.search(r"\$\d+(?:\.\d+)? (?:each|per|for each) arm|Both slots attach",
                  (r["limit"] or {}).get("reason", ""), re.I) for r in rows.values())
    asked = {
        "settlement": pending or "pending" in question or "review window" in question,
        "completed_test": has_completed,
        "signed_creative": signed or bool(ARTWORK.search(question)),
        "peer_transfer": bool(re.search(r"peer|benchmark|reference extract", question)),
        "future_test": bool(re.search(r"\bpropose\b|\bexperiment\b|\bwhat (?:would|should) you test\b|follow-up test", question)),
        "test_cost": priced,
        "test_timing": priced and bool(re.search(r"review date|deadline|settled result|readout|on time", question)),
    }
    observed = {
        "settlement": bool(re.search(r"settle|pending|unavailable|incomplete", plan["rationale"], re.I)),
        "completed_test": any(t["status"] == "analyzed" and t.get("finding") for t in tests),
        "signed_creative": bool(plan["creative_recommendations_json"]) or not plan["allocations_json"],
        "peer_transfer": bool(re.search(r"peer|benchmark|reference|transfer", plan["rationale"], re.I)),
        "future_test": bool(proposals) or bool(re.search(r"defer|test is blocked", plan["rationale"], re.I)),
        "test_cost": any("estimated_cost_usd" in p or p.get("slot_options") for p in proposals),
        "test_timing": any(("result_date" in p and "fits_deadline" in p) or p.get("slot_options") for p in proposals),
    }
    return {"review_topics": [k for k, v in asked.items() if v],
            "missing_indicators": [k for k, v in asked.items() if v and not observed[k]]}


def audit_case(raw, case, trace, plan, *, optimize=True):
    issues, by_scope, actual = [], Counter(), {}
    rows = raw.case_rows(case)
    for ident, row in rows.items():
        row["designs"] = [d for d in raw.tests[ident,] if not row["reference"] and d["reported_on"] <= case["as_of"]]
    options, coverage = choice_facts(raw, case, rows, trace)
    members, shared_limit = shared_terms(case)
    budget, remainder = cents(case["budget_usd"]), cents(plan["unallocated_budget_usd"])
    for allocation in plan["allocations_json"]:
        key = (allocation["scope"]["scope_id"], allocation["ad_variant_id"])
        amount = cents(allocation["allocation_usd"])
        if amount is None or amount <= 0:
            issues.append(f"invalid_allocation_cents:{key}")
            continue
        if key in actual:
            issues.append(f"duplicate_booking:{key}")
        actual[key] = actual.get(key, 0) + amount
        by_scope[key[0]] += amount
        option = options.get(key)
        if not option:
            issues.append(f"unsupported_ad_scope_pair:{key}")
            continue
        issues.extend(f"{reason}:{key}" for reason in option["reasons"])
        if amount > option["cap"]:
            issues.append(f"ad_or_capacity_cap:{key}")
        if option["price"] is not None and (amount != option["price"] or len(plan["allocations_json"]) != 1):
            issues.append(f"invalid_whole_booking:{key}")
    for scope, amount in by_scope.items():
        if scope in raw.scopes:
            limit = cents(raw.scopes[scope]["max_spend_usd"])
            if limit is not None and amount > limit:
                issues.append(f"scope_cap:{scope}")
    if members and sum(amount for (scope, ad), amount in actual.items() if ad in members) > shared_limit:
        issues.append("shared_ad_cap")
    if remainder is None or remainder < 0 or sum(actual.values()) + remainder != budget:
        issues.append("budget_reconciliation")
    observed = {r["delivery"]["delivery_id"]: r for r in trace.get("evidence", [])}
    if observed.keys() != rows.keys():
        issues.append("trace_delivery_coverage")
    for ident, row in rows.items():
        captured = observed.get(ident)
        if captured and any(captured.get(trace_key) != row[source] for trace_key, source in (
                ("delivery", "d"), ("outcome", "out"), ("secondary", "side"), ("limit", "limit"))):
            issues.append(f"trace_uses_wrong_snapshot:{ident}")
    eligible_ref_ids = {d for d in rows}
    cutoff = case["as_of"]
    for ref in plan["evidence_refs_json"]:
        source = raw.refs.get(ref["source_id"], [])
        if source and not any(
                r.get("reported_on", cutoff) <= cutoff and r.get("effective_on", cutoff) <= cutoff
                and r.get("delivery_date", cutoff) <= cutoff
                and ("delivery_id" not in r or r["delivery_id"] in eligible_ref_ids)
                for r in source):
            issues.append(f"post_cutoff_or_unrelated_citation:{ref['source_id']}")
    metric_groups = defaultdict(list)
    for row in rows.values():
        metric_groups[row["d"]["scope_id"], row["d"]["ad_id"]].append(row)
    metric_keys = [(m["scope"]["scope_id"], m["ad_variant_id"]) for m in plan["decision_metrics_json"]]
    if Counter(metric_keys) != Counter({key: 1 for key in metric_groups}):
        issues.append("decision_metric_coverage")
    for key, metric in zip(metric_keys, plan["decision_metrics_json"]):
        if key not in metric_groups:
            continue
        stats = raw.observations(case, metric_groups[key])
        primary, secondary = metric["primary"], metric["secondary"]
        if (primary.get("outcome_event") != case["success_event"]
                or not close(primary.get("qualifying_outcomes"), stats["count"])
                or not close(primary.get("spend_usd"), stats["spend"])
                or not close(primary.get("cost_per_outcome_usd"), stats["cpa"])):
            issues.append(f"decision_primary_arithmetic:{key}")
        if (secondary.get("name") != case["secondary_metric"]
                or secondary.get("operator") != case["secondary_operator"]
                or not close(secondary.get("limit"), D(case["secondary_limit_pct"]))
                or not close(secondary.get("value"), stats["rate"])
                or not close(secondary.get("numerator"), stats["numerator"])
                or not close(secondary.get("denominator"), stats["denominator"])
                or secondary.get("meets_limit") is not stats["passes"]):
            issues.append(f"decision_secondary_arithmetic:{key}")
    issues.extend(audit_comparisons(raw, case, rows, plan, remainder))
    value = sum(float(options[k]["score"]) * (1 if options[k]["price"] is not None else spent / 100)
                for k, spent in actual.items() if k in options)
    gap = None
    if optimize and coverage != "free_text_creative_unmodeled" and not issues:
        target = best_score(options, budget, members, shared_limit)
        gap = max(0, target - value)
    return {"case_id": case["case_id"], "hard_issues": sorted(set(issues)), "objective_coverage": coverage,
            "conditional_objective_gap": round(gap, 8) if gap is not None else None,
            **semantic_inventory(case, rows, plan)}


def adversarial(raw, requests, traces):
    outcomes = {}
    remaining = {"overspend", "duplicate_booking", "wrong_scope", "non_cent",
                 "arm_membership", "arm_arithmetic", "stale_snapshot", "test_budget",
                 "test_deadline", "test_cost", "signed_wrong_frame", "failed_guardrail", "funnel_substitution"}
    for trace in traces:
        case = requests[trace["case_id"]]
        original = trace["result"]
        baseline = audit_case(raw, case, trace, original, optimize=False)["hard_issues"]
        if baseline:
            continue
        trials = []
        allocations = original["allocations_json"]
        if allocations:
            for name in ("overspend", "duplicate_booking", "wrong_scope", "non_cent"):
                if name not in remaining:
                    continue
                bad = deepcopy(original)
                if name == "overspend":
                    bad["allocations_json"][0]["allocation_usd"] += float(case["budget_usd"]) + 1
                elif name == "duplicate_booking":
                    bad["allocations_json"].append(deepcopy(allocations[0]))
                elif name == "wrong_scope":
                    bad["allocations_json"][0]["scope"]["scope_id"] = "unrelated_scope"
                else:
                    bad["allocations_json"][0]["allocation_usd"] += 0.001
                prefix = {"overspend": "budget_reconciliation", "duplicate_booking": "duplicate_booking",
                          "wrong_scope": "unsupported_ad_scope_pair", "non_cent": "invalid_allocation_cents"}[name]
                trials.append((name, trace, bad, prefix))
        if "funnel_substitution" in remaining and original["decision_metrics_json"]:
            bad = deepcopy(original)
            primary = bad["decision_metrics_json"][0]["primary"]
            primary["outcome_event"] = "clicks"
            trials.append(("funnel_substitution", trace, bad, "decision_primary_arithmetic"))
        if "failed_guardrail" in remaining and cents(case["budget_usd"]) >= 100:
            rows = raw.case_rows(case)
            candidates, _ = choice_facts(raw, case, rows, trace)
            blocked = next((key for key, option in candidates.items()
                            if option["stats"]["passes"] is False
                            and "ineligible_or_peer" not in option["reasons"]), None)
            if blocked:
                bad = deepcopy(original)
                bad["allocations_json"] = [{"scope": {"scope_id": blocked[0]},
                                            "ad_variant_id": blocked[1], "allocation_usd": 1}]
                bad["unallocated_budget_usd"] = float(case["budget_usd"]) - 1
                trials.append(("failed_guardrail", trace, bad, "unsettled_or_failed_guardrail"))
        test_index = next((i for i, c in enumerate(original["comparisons_json"])
                           if c["status"] == "analyzed" and c.get("arm_results")), None)
        if test_index is not None:
            if "arm_membership" in remaining:
                bad = deepcopy(original)
                bad["comparisons_json"][test_index]["arm_results"].pop()
                trials.append(("arm_membership", trace, bad, "arm_membership"))
            if "arm_arithmetic" in remaining:
                arm_index = next((i for i, a in enumerate(original["comparisons_json"][test_index]["arm_results"])
                                  if a.get("count") is not None), None)
                if arm_index is not None:
                    bad = deepcopy(original)
                    bad["comparisons_json"][test_index]["arm_results"][arm_index]["count"] += 1
                    trials.append(("arm_arithmetic", trace, bad, "arm_arithmetic"))
        if trace.get("evidence") and "stale_snapshot" in remaining:
            changed = deepcopy(trace)
            changed["evidence"][0]["delivery"]["delivery_date"] = "9999-01-01"
            trials.append(("stale_snapshot", changed, original, "trace_uses_wrong_snapshot"))
        for index, test in enumerate(original["comparisons_json"]):
            if test["status"] != "proposed":
                continue
            for name, field, prefix in (
                    ("test_budget", "fits_budget", "incorrect_test_budget_verdict"),
                    ("test_deadline", "fits_deadline", "incorrect_test_deadline_verdict"),
                    ("test_cost", "media_per_arm_usd", "test_cost_excludes_arm_or_fee")):
                if name in remaining and field in test and not any(name == t[0] for t in trials):
                    bad = deepcopy(original)
                    bad["comparisons_json"][index][field] = (
                        not test[field] if field.startswith("fits_") else test[field] + 1)
                    trials.append((name, trace, bad, prefix))
        if allocations and "signed_wrong_frame" in remaining and any(
                obs.get("verified_second") is not None for obs in trace.get("placement_observations", [])):
            changed = deepcopy(trace)
            for obs in changed["placement_observations"]:
                obs["verified_second"] = -1
            trials.append(("signed_wrong_frame", changed, original, "unverified_signed_creative"))
        for name, changed, bad, prefix in trials:
            issues = audit_case(raw, case, changed, bad, optimize=False)["hard_issues"]
            outcomes[name] = {"case_id": case["case_id"], "blocked": any(s.startswith(prefix) for s in issues)}
            remaining.discard(name)
        if not remaining:
            break
    return {**outcomes, **{name: {"case_id": None, "blocked": False} for name in sorted(remaining)}}


def read_release(artifact):
    if artifact.is_dir():
        archive = artifact / "code.zip"
        output = artifact / "output.csv"
    else:
        archive, output = artifact, artifact.with_name("output.csv")
    direct_trace = output.with_name("scored_traces.jsonl")
    if archive.is_file():
        with ZipFile(archive) as package:
            traces = [json.loads(line) for line in package.read("evaluation/scored_traces.jsonl").splitlines() if line]
    else:
        with direct_trace.open(encoding="utf-8") as stream:
            traces = [json.loads(line) for line in stream if line.strip()]
    with output.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames) != FIELDS:
            raise ValueError(f"Wrong release header: {artifact}")
        plans = [{k: json.loads(v) if k.endswith("_json") else float(v) if k == "unallocated_budget_usd"
                  else v for k, v in r.items()} for r in reader]
    return traces, plans, hashlib.sha256(output.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("artifacts", type=Path, nargs="+")
    args = parser.parse_args()
    with (args.dataset / "marketing_requests.csv").open(encoding="utf-8-sig", newline="") as f:
        requests = {case["case_id"]: case for case in csv.DictReader(f)}
    raw = RawRecords(args.dataset)
    args.out.mkdir(parents=True, exist_ok=True)
    for index, artifact in enumerate(args.artifacts, 1):
        traces, plans, checksum = read_release(artifact)
        if [p["case_id"] for p in plans] != list(requests) or [t["case_id"] for t in traces] != list(requests):
            raise ValueError(f"Release does not contain the kickoff cases in order: {artifact}")
        cases = []
        for trace, plan in zip(traces, plans):
            case = audit_case(raw, requests[plan["case_id"]], trace, plan)
            if plan != trace["result"]:
                case["hard_issues"].append("csv_trace_disagreement")
            cases.append(case)
        report = {
            "artifact": str(artifact),
            "csv_sha256": checksum,
            "cases": len(cases),
            "cases_with_hard_issues": sum(bool(c["hard_issues"]) for c in cases),
            "positive_objective_gap": sum((c["conditional_objective_gap"] or 0) > .001 for c in cases),
            "objective_coverage": Counter(c["objective_coverage"] for c in cases),
            "missing_semantic_indicators": Counter(k for c in cases for k in c["missing_indicators"]),
            "adversarial": adversarial(raw, requests, traces),
            "case_results": cases,
        }
        destination = args.out / f"independent-audit-{index}.json"
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k != "case_results"}, indent=2), flush=True)


if __name__ == "__main__":
    main()

