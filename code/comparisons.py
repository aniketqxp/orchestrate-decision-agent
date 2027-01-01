import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from planner import clean, describe_stats, money, statistics


ROSTER_CONFLICT = re.compile(
    r"never used the .*roster|audience expansion|paced to the|cannot clear .*overlap|"
    r"only households that responded|repeat shoppers|no cross-list|unlinked roster|"
    r"cannot be joined back|overlap remains|duplicate subjects", re.I
)
ROSTER_CLEARANCE = re.compile(
    r"disjoint subjects|one eligible assignment per subject|roster passed deduplication|"
    r"distinct eligible keys across the entire experiment|non.overlapping (?:recipients|subjects)", re.I
)
MULTI_ELEMENT = re.compile(
    r"bundle|multiple|several|more than one|not isolated|no single|changed together|"
    r"in both .+ and|also (?:changed|differs)|and a different", re.I
)
SCOPE_CONTROLS = (
    "country", "region", "audience", "platform", "channel", "language", "age_band",
    "device", "device_environment", "os",
)


def unique_strings(values):
    return list(dict.fromkeys(value for value in values if value))


def can_pool_arm(designs):
    if len(designs) <= 1:
        return True
    assignment = " ".join(d["assignment_method"] for d in designs)
    return bool(ROSTER_CLEARANCE.search(assignment) and not ROSTER_CONFLICT.search(assignment))


def delivery_result(case, row):
    return dict(
        delivery_id=row["delivery"]["delivery_id"], scope_id=row["scope"]["scope_id"],
        ad_id=row["ad"]["ad_id"], outcome_report_id=(row["outcome"] or {}).get("report_id"),
        secondary_report_id=(row["secondary"] or {}).get("report_id"),
        **statistics(case, [row]),
    )


def arm_result(case, arm, entries):
    designs, records = zip(*entries)
    pooled = can_pool_arm(designs)
    lines = [delivery_result(case, row) for row in records]
    guard = clean(case["secondary_metric"])
    if pooled:
        stats = statistics(case, records)
        description = f"{arm} ({', '.join(d['delivery_id'] for d in lines)}) had {describe_stats(stats, guard)}."
        if len(lines) > 1:
            description += " Combined the deliveries using the cleared assignment roster and eligible keys."
    else:
        stats = dict.fromkeys(statistics(case, records))
        stats.update(primary_status="unavailable", secondary_status="unavailable")
        breakdown = " ".join(f"{d['delivery_id']} had {describe_stats(d, guard)}." for d in lines)
        description = f"{arm} has no valid pooled result. {breakdown}"
    windows = unique_strings(
        f"{event['settles_on']}" for row in records
        for event in (row["outcome"], row["secondary"])
        if event and event.get("settles_on") and event["settles_on"] > case["as_of"]
    )
    if windows:
        description += f" Scheduled verification: {', '.join(sorted(windows))}."
    return dict(arm_id=arm, delivery_ids=[d["delivery_id"] for d in lines],
                ad_variant_ids=unique_strings(d["ad_id"] for d in lines),
                pooled=pooled, delivery_results=lines, **stats), description


def creative_differences(arms):
    variants = []
    dimensions = {key: [] for key in SCOPE_CONTROLS}
    for fields in arms.values():
        records = [row for _, row in fields]
        for key in dimensions:
            dimensions[key].append({row["scope"].get(key) for row in records})
    drift = [key for key, groups in dimensions.items() if any(group != groups[0] for group in groups)]
    for key in ("ad_copy", "cta", "media_path"):
        values = [{row["ad"].get(key) for _, row in entries} for entries in arms.values()]
        if any(value != values[0] for value in values):
            variants.append(key)
    return variants, drift


def compare_arms(case, results, valid_assignment):
    settled = [x for x in results if x["pooled"] and x["primary_status"] == "confirmed"
               and x["secondary_status"] == "confirmed" and x["count"] is not None and x["spend"]]
    passing = [x for x in settled if x["passes"] and x["cpa"] is not None]
    if not valid_assignment or len(settled) < 2 or not passing:
        return None, ("Do not use this readout to switch the booking. A switch needs comparable, "
                      "settled qualifying outcomes and a confirmed guardrail pass in the intended scope.")
    best = min(passing, key=lambda x: (x["cpa"], x["arm_id"]))
    lowest_cost = min((x for x in settled if x["cpa"] is not None),
                      key=lambda x: (x["cpa"], x["arm_id"]))
    if case["objective"] == "net_value" and not case.get("outcome_value_usd"):
        return None, ("No contribution winner is established by these arm counts alone. "
                      "Verify the applicable unit economics and booking terms before switching.")
    label = "the lowest settled cost per qualifying outcome among the passing arms"
    if case["objective"] == "max_confirmed_outcomes":
        label = "the highest settled qualifying-outcome yield at matched spend among the passing arms"
    elif case["objective"] == "net_value":
        unit_value = float(case["outcome_value_usd"]) - float(case.get("incentive_cost_usd") or 0)
        if unit_value <= best["cpa"]:
            return None, "No passing arm has positive net value at the stated common unit economics."
        label = "the best contribution per dollar among the passing arms at the stated common unit economics"
    findings = [f"{best['arm_id']} shows {label}."]
    if lowest_cost["passes"] is False:
        findings.append(f"{lowest_cost['arm_id']} was cheaper per qualifying outcome but failed the guardrail.")
    if len(results) == len(settled) == 2 and abs(settled[0]["spend"] - settled[1]["spend"]) < 0.005:
        first, second = settled
        delta = second["count"] - first["count"]
        findings.append(f"At equal spend, {second['arm_id']} recorded {delta:+d} qualifying outcomes "
                        f"versus {first['arm_id']}.")
    return best["arm_id"], " ".join(findings)


def completed(case, rows, cite, funded=None):
    tests = defaultdict(lambda: defaultdict(list))
    for row in rows:
        for design in row["tests"]:
            tests[design["comparison_id"]][design["arm_id"]].append((design, row))
    output = []
    for identifier, arms in sorted(tests.items()):
        if len(arms) < 2:
            continue
        arms = dict(sorted(arms.items()))
        designs = [design for entries in arms.values() for design, _ in entries]
        variants = unique_strings(d["changed_element"] for d in designs)
        fixes = unique_strings(d["held_fixed"] for d in designs)
        assignment = unique_strings(d["assignment_method"] for d in designs)
        differences, drift = creative_differences(arms)
        results, findings = map(list, zip(*(arm_result(case, arm, entries) for arm, entries in arms.items())))
        contamination = [method for method in assignment if ROSTER_CONFLICT.search(method)]
        winner, explanation = compare_arms(case, results, all(a["pooled"] for a in results)
                                          and not contamination and not drift)
        findings.append(explanation)
        if contamination:
            findings.append(f"Assignment caveat: {contamination[0]}")
        if drift:
            findings.append(f"Served delivery dimensions differ in {', '.join(map(clean, drift))}.")
        if "language" in drift:
            languages = "; ".join(f"{arm}: {', '.join(unique_strings(row['scope'].get('language') or 'unspecified' for _, row in entries))}"
                                  for arm, entries in arms.items())
            findings.append(f"Audience language settings were {languages}. Review the delivered copy alongside those settings.")
        if len(differences) > 1 or MULTI_ELEMENT.search(" ".join(variants)):
            findings.append("The test compares the bundles as served. It cannot isolate one changed element.")
        elif not (all(a["pooled"] for a in results) and not contamination and not drift
                  and any(re.search(r"\brandom(?:ized|ly|ization)?\b|preassigned on the same roster", a, re.I)
                          for a in assignment)):
            findings.append("Treat this as a descriptive readout of the observed deliveries.")
        else:
            findings.append("Interpret the contrast within the assigned audience, placement, and settled measurement window.")
        rollout = []
        if funded is not None:
            for result in results:
                bookings = unique_strings(
                    f"{d['ad_id']} in {d['scope_id']}" for d in result["delivery_results"]
                    if (d["scope_id"], d["ad_id"]) in funded
                )
                rollout += [f"{result['arm_id']} ({', '.join(bookings)})"] if bookings else []
            if rollout:
                findings.append(f"Today's rollout includes {', '.join(rollout)} from this comparison.")
            elif winner:
                booking = ("Today's bookings use other eligible placement evidence." if funded
                           else "No current placement was booked.")
                findings.append(f"{winner} has the best supported test result under this objective. {booking}")
        cite(identifier, "Recorded assignment, delivery membership, controls and creative changes.")
        output.append(dict(status="analyzed", comparison_id=identifier, arms=list(arms),
                           varied=variants + [f"Observed difference in {clean(key)}" for key in differences + drift],
                           held_fixed=fixes, finding=" ".join(findings), arm_results=results,
                           assignment=assignment, best_supported_arm=winner))
    return output


DAY_NUMBERS = dict(one=1, two=2, three=3, four=4, five=5, six=6, seven=7,
                   eight=8, nine=9, ten=10)


def calendar_date(text, case):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    year = date.fromisoformat(case["as_of"]).year
    return datetime.strptime(f"{text} {year}", "%B %d %Y").date()


def explicit_test_deadline(case):
    date_pattern = r"(\d{4}-\d{2}-\d{2}|[A-Z][a-z]+ \d{1,2})"
    question = case["question"]
    match = re.search(
        r"(?:review is on|results? by|readout by|report by|results? due(?: on)?|"
        r"settled by|reporting deadline is|comparison by|readout deadline(?: is)?|"
        r"can rely on the result by)\s+" + date_pattern, question, re.I,
    )
    if match:
        return str(calendar_date(match[1], case))
    if re.search(r"reach (?:the|that) deadline|get (?:an?|the) answer by the deadline|"
                 r"(?:result|test|readout).{0,50}(?:decision|client's) deadline", question, re.I):
        return case.get("decision_deadline") or None
    return None


def feasibility_changes(result):
    changes = []
    if result["fits_budget"] is False:
        changes.append(f"free {money(-result['budget_margin_usd'])} more in test budget")
    if result.get("fits_sample") is False:
        shortage = result["sample_per_arm"] - result["available_per_arm"]
        changes.append(f"qualify {shortage} more unique recipients per arm")
    if result.get("fits_deadline") is False:
        changes.append(f"move the readout deadline to at least {result['result_date']}")
    return changes


def inventory_choices(note, case, balance):
    start = calendar_date(re.search(r"Start ([A-Z][a-z]+ \d+)", note)[1], case)
    reporting_text = re.search(r"allow (\w+) more days", note, re.I)[1].lower()
    reporting = int(reporting_text) if reporting_text.isdigit() else DAY_NUMBERS[reporting_text]
    deadline = explicit_test_deadline(case) or case.get("decision_deadline") or None
    choices = []
    for name, cost, phrase in re.findall(r"(\w+) costs \$(\d+(?:\.\d+)?) total, ([^.]+)", note):
        sample = int(re.search(r"needs (\d+)", phrase)[1])
        pool = int(re.search(r"has (\d+)", phrase)[1])
        daily = int(re.search(r"(\d+) per arm per day", phrase)[1])
        if not daily:
            continue
        delivery_days = math.ceil(sample / daily)
        settled = start + timedelta(days=delivery_days + reporting)
        choice = dict(slot=name, sample_per_arm=sample, available_per_arm=pool,
                      assigned_per_arm_per_day=daily, estimated_cost_usd=float(cost),
                      available_for_test_usd=balance, fits_budget=float(cost) <= balance,
                      budget_margin_usd=round(balance - float(cost), 2),
                      fits_sample=pool >= sample, start_date=str(start), result_date=str(settled),
                      delivery_days=delivery_days, reporting_days=reporting)
        if deadline:
            choice.update(test_deadline=deadline, fits_deadline=str(settled) <= deadline)
        choice["required_changes"] = feasibility_changes(choice)
        choices.append(choice)
    viable = [c for c in choices if not c["required_changes"]]
    selected = max(viable, key=lambda c: c["sample_per_arm"], default=None)
    details = " ".join(f"{c['slot']}: {money(c['estimated_cost_usd'])} total against {money(balance)} remaining, "
                       f"{c['available_per_arm']} available versus {c['sample_per_arm']} required per arm, "
                       f"{c['delivery_days']} delivery days plus {c['reporting_days']} report days. "
                       f"Results {c['result_date']}."
                       + (f" To book, {' and '.join(c['required_changes'])}." if c["required_changes"] else "")
                       for c in choices)
    if selected:
        details += f" Use the {selected['slot']} slot after rollout."
    else:
        details += " Defer the experiment until one slot clears every constraint."
    return {**(selected or {}), "selected_slot": selected["slot"] if selected else None,
            "slot_options": choices, "test_ready": bool(selected), "feasibility": details}


PENDING_TEST_APPROVAL = re.compile(r"\b(?:test|experiment|comparison)\s+(?:is\s+)?(?:awaiting|pending)\s+(?:client\s+)?approval\b", re.I)


def test_awaits_approval(case):
    return bool(PENDING_TEST_APPROVAL.search(case["question"]))


PRICE = re.compile(r"\$(\d+(?:\.\d+)?)(?:[\s-]+of media)?[\s-]*(?:for[\s-]+each|per|an?)[\s-]+arm", re.I)


def test_terms(case, options, balance, cite):
    question = case["question"]
    priced = PRICE.search(question)
    fees = re.search(r"(?:one-time\s+\$([\d.]+)|\$(\d+(?:\.\d+)?)\s+(?:setup|readout))", question, re.I)
    fee = float(next(x for x in fees.groups() if x).rstrip(".")) if fees else 0
    eligible_limits = (x["limit"] for x in options if x["limit"] and x["scope"]["eligible"]
                       and x["ad"]["ad_source"] == "campaign")
    terms = max(
        (limit for limit in eligible_limits if PRICE.search(limit["reason"])
         or limit["reason"].startswith("Both slots attach")),
        key=lambda limit: (limit["effective_on"], limit["reported_on"]),
        default=None,
    )
    note = terms["reason"] if terms else ""
    if note.startswith("Both slots attach"):
        cite(terms["limit_id"], "Current signed mutually exclusive slot prices, audience roster and delivery rates.")
        return inventory_choices(note, case, balance)
    signed = PRICE.search(note)
    if not priced and not signed:
        return {}
    if terms:
        cite(terms["limit_id"], "Signed experiment pricing, assigned audience and scheduling terms.")
        signed_fee = re.search(r"(?:setup|fee) is \$(\d+(?:\.\d+)?) once", note, re.I)
        if signed_fee:
            fee = float(signed_fee[1])
        elif "no setup charge" in note.lower():
            fee = 0
    per_arm = float((signed or priced)[1])
    total = round(2 * per_arm + fee, 2)
    result = dict(estimated_cost_usd=total, media_per_arm_usd=per_arm, one_time_fee_usd=fee,
                  available_for_test_usd=balance, fits_budget=balance >= total,
                  affordable_media_per_arm_usd=max(0, math.floor((balance - fee) * 50 + 1e-8) / 100),
                  budget_margin_usd=round(balance - total, 2))
    counts = re.search(r"must book (\d+).*?with (\d+) available per arm.*?(\d+) assigned per arm per day",
                       note, re.I)
    if counts is None:
        counts = re.search(r"slot takes (\d+).*?with (\d+) available per arm.*?assign (\d+) per arm each day",
                           note, re.I)
    slot = re.search(r"(?:slot is|begins) ([A-Z][a-z]+ \d+|\d{4}-\d{2}-\d{2})", note)
    review = re.search(r"Allow (\w+) days? after delivery", note, re.I)
    if counts:
        size, available, daily = map(int, counts.groups())
        result.update(sample_per_arm=size, available_per_arm=available, assigned_per_arm_per_day=daily,
                      fits_sample=size <= available, delivery_days=math.ceil(size / daily) if daily else None)
    deadline = explicit_test_deadline(case)
    if counts and slot and review and result["delivery_days"] is not None:
        start = calendar_date(slot[1], case)
        lag = int(review[1]) if review[1].isdigit() else DAY_NUMBERS.get(review[1].lower())
        if lag is not None:
            settled = start + timedelta(days=result["delivery_days"] + lag)
            result.update(start_date=str(start), reporting_days=lag, result_date=str(settled))
            if deadline:
                result["test_deadline"] = deadline
                result["fits_deadline"] = str(settled) <= deadline
    result["feasibility"] = (
        f"Two {money(per_arm)} arms plus a {money(fee)} one-time fee cost {money(total)}. "
        f"Rollout leaves {money(balance)}, a budget margin of {money(result['budget_margin_usd'])}. "
        f"Available media per arm after the fee is {money(result['affordable_media_per_arm_usd'])}."
    )
    if counts:
        result["feasibility"] += (f" The test needs {result['sample_per_arm']} unique recipients per arm "
                                  f"and has {result['available_per_arm']} available per arm.")
    if "result_date" in result:
        result["feasibility"] += (f" Starting {result['start_date']}, allow {result['delivery_days']} delivery days "
                                  f"and {result['reporting_days']} more for reports. Results on {result['result_date']}.")
        if deadline:
            result["feasibility"] += f" Readout deadline {deadline}."
    elif deadline:
        result["test_deadline"] = deadline
        result["feasibility"] += f" Confirm delivery and settlement timing before relying on the {deadline} readout."
    changes = feasibility_changes(result)
    if changes:
        result["feasibility"] += f" Defer the test until you can {' and '.join(changes)}."
    result["required_changes"] = changes
    result["test_ready"] = False if changes else (None if deadline and "result_date" not in result else True)
    return result


def proposed(case, option, change, edit, terms):
    row = option["records"][0]
    scope = row["scope"]
    guard = clean(case["secondary_metric"])
    outcome = clean(case["success_event"])
    op, limit = case["secondary_operator"], float(case["secondary_limit_pct"])
    objective = case["objective"]
    switch = (f"higher net contribution from {outcome} at the same spend" if objective == "net_value"
              else f"more {outcome} at equal spend" if objective == "max_confirmed_outcomes"
              else f"lower cost per {outcome}")
    creative_controls = ["CTA and destination"]
    if change != "opening copy only":
        creative_controls.append("body copy")
    if test_awaits_approval(case):
        terms = {**terms, "approval_required": True, "test_ready": False}
    return dict(status="proposed", comparison_id=None,
                arms=[f"Shipped {row['ad']['ad_id']}", edit],
                varied=[change], held_fixed=[scope["region"], scope["audience"], scope["channel"],
                                             scope["language"], "offer and landing experience",
                                             "equal randomized splits, delivery dates and arm budgets",
                                             "qualifying event, attribution and reporting windows",
                                             *creative_controls],
                decision_rule=f"Switch only if the edit delivers {switch} and {guard} is {op} {limit:g}% after both arms settle.",
                **terms)

