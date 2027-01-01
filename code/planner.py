import math
import re
from collections import defaultdict
from difflib import SequenceMatcher

from evidence import status


def clean(value):
    return value.replace("_", " ")


def money(value):
    return f"${value:,.2f}"


def ratio(a, b):
    return a / b if a is not None and b else None


def fmt(value, suffix=""):
    return f"{value:.2f}{suffix}" if value is not None else "unavailable"


def metric(name, value, unit, state, **extra):
    return dict(name=name, value=round(value, 8) if value is not None else None,
                unit=unit, status=state, **extra)


def match_placement(question, rows):
    requirement = re.search(r"placement approval requires the shipped creative to use ([^.]+)", question, re.I)
    if not requirement:
        return None
    wanted = re.findall(r"[a-z0-9]+", requirement[1].lower())

    def score(row):
        ad = row["ad"]
        path = re.sub(r"[-_]\d{5,}.*$", "", (ad["media_path"] or "").split("/")[-1])
        words = re.findall(r"[a-z0-9]+", path.lower())
        copy = re.findall(r"[a-z0-9]+", (ad["ad_copy"] or "").lower())
        return sum(max((SequenceMatcher(None, w, v).ratio() for v in words), default=0)**6
                   + 0.3 * (w in copy) for w in wanted)

    options = [r for r in rows if r["scope"]["eligible"] and r["ad"]["ad_source"] == "campaign"]
    if not options:
        return None
    best = max(options, key=score)
    return best["ad"]["ad_id"]


def statistics(case, rows):
    cutoff = case["as_of"]
    outcomes = [r["outcome"] for r in rows]
    reviews = [r["secondary"] for r in rows]
    outcome_states = [status(x, cutoff, ["count"]) for x in outcomes]
    review_states = [status(x, cutoff, ["numerator", "denominator"]) for x in reviews]

    def combined(states):
        if all(x == "confirmed" for x in states):
            return "confirmed"
        return next((x for x in ("pending", "partial_window") if x in states), "unavailable")

    p_state, s_state = combined(outcome_states), combined(review_states)
    spend = sum(r["delivery"]["spend_usd"] or 0 for r in rows)
    count = sum(r["count"] for r in outcomes) if all(r and r["count"] is not None for r in outcomes) else None
    observed = reviews and all(r and r["denominator"] and r["numerator"] is not None for r in reviews)
    n = sum(r["numerator"] for r in reviews) if observed else None
    d = sum(r["denominator"] for r in reviews) if observed else None
    rate = n * 100 / d if d else None
    ceiling = float(case["secondary_limit_pct"])
    op = case["secondary_operator"]
    passes = ((rate <= ceiling) if op == "<=" else (rate >= ceiling)) if rate is not None and s_state == "confirmed" else None
    if s_state == "confirmed" and rate is None:
        s_state = "unavailable"
    cpa = ratio(spend, count)
    return dict(spend=spend, count=count, rate=rate, numerator=n, denominator=d, cpa=cpa,
                primary_status=p_state, secondary_status=s_state, passes=passes)


def shared_cap(case):
    question = case["question"]
    members = re.search(r"shared cap covers (ad_\d+) and (ad_\d+) together", question, re.I)
    dated = [(day, float(amount)) for day, amount in re.findall(
        r"shared cap published and effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)",
        question, re.I) if day <= case["as_of"]]
    return (set(members.groups()), max(dated)) if members and dated else (set(), None)


def candidates(case, rows, handoff=None, production=None):
    groups = defaultdict(list)
    for row in rows:
        groups[row["scope"]["scope_id"], row["ad"]["ad_id"]].append(row)
    question = case["question"]
    minimum = re.search(r"at least (\d+) confirmed", question, re.I)
    minimum = int(minimum[1]) if minimum else 1
    preferred = match_placement(question, rows)
    full = bool(re.search(r"no partial blocks|full-budget alternatives", question, re.I))
    terms = {ad: float(value) for value, ad in
             re.findall(r"\$(\d+(?:\.\d+)?)(?: per qualifying unit)? for (ad_\d+)", question)}
    budget = float(case["budget_usd"])
    incentive = float(case["incentive_cost_usd"] or 0)
    for key, records in groups.items():
        row = records[0]
        scope, ad, limit = row["scope"], row["ad"], row["limit"]
        stats = statistics(case, records)
        spend, count = stats["spend"], stats["count"]
        scope_cap = scope["max_spend_usd"] if scope["max_spend_usd"] is not None else budget
        ad_cap = limit["max_spend_usd"] if limit and limit["max_spend_usd"] is not None else budget
        pace = ratio(count, spend)
        capacity = limit["remaining_capacity"] if limit else None
        capacity_cap = math.floor(capacity / pace * 100 + 1e-8) / 100 if capacity is not None and pace else None
        cap = min(scope_cap, ad_cap, capacity_cap if capacity_cap is not None else budget)
        amount = ad_cap if full else min(budget, cap)
        forecast = math.floor(amount * pace + 1e-9) if pace is not None else None
        quoted = re.search(r"Contribution is \$(\d+(?:\.\d+)?)", limit["reason"], re.I) if limit else None
        value = float(quoted[1]) if quoted else terms.get(ad["ad_id"], float(case["outcome_value_usd"] or 0))
        net = ((value - incentive) * forecast - amount) if forecast is not None else None
        net_per_dollar = (value - incentive) * pace - 1 if pace is not None else None
        reason = None
        if all(r.get("reference_only") for r in records) or ad["ad_source"] != "campaign":
            reason = "peer evidence only"
        elif not scope["eligible"]:
            reason = "scope is ineligible"
        elif production is not None and key not in production:
            reason = "authorized artwork and copy do not establish placement clearance"
        elif handoff is not None and ad["ad_id"] != handoff:
            reason = "served creative does not establish placement approval"
        elif preferred and ad["ad_id"] != preferred:
            reason = f"placement approval requires {preferred}"
        elif cap <= 0:
            reason = "no approved capacity"
        elif full and amount > min(cap, budget):
            reason = "whole block exceeds approved room"
        elif stats["primary_status"] != "confirmed":
            reason = f"qualifying outcome {stats['primary_status']}"
        elif count is None or count < minimum or not pace:
            reason = f"fewer than {minimum} usable confirmed outcomes"
        elif "zero live-mode misroutes" in question and any(
                status(r["routing_audit"], case["as_of"], ["numerator", "denominator"]) != "confirmed"
                or not r["routing_audit"]["denominator"] or r["routing_audit"]["numerator"] != 0
                for r in records):
            reason = "separate confirmed zero-misroute audit required"
        elif stats["passes"] is False:
            reason = "secondary limit fails"
        elif stats["passes"] is None:
            reason = f"secondary review {stats['secondary_status']}"
        elif case["objective"] == "net_value" and (net if full else net_per_dollar) <= 0:
            reason = "no positive net contribution"
        objective = case["objective"]
        if objective == "net_value":
            score = net if full else net_per_dollar
        elif objective == "max_confirmed_outcomes":
            score = forecast if full else pace
        else:
            score = pace
        yield dict(key=key, records=records, scope=scope, ad=ad, limit=limit, stats=stats,
                   cap=cap, amount=amount, scope_cap=scope_cap, full=full, reason=reason,
                   pace=pace, forecast=forecast, net=net, value=value, incentive=incentive,
                   net_per_dollar=net_per_dollar, score=score, minimum=minimum,
                   capacity_cap=capacity_cap)


def allocate(case, options):
    remaining = round(float(case["budget_usd"]) * 100)
    scope_spend = defaultdict(int)
    shared_ads, dated_cap = shared_cap(case)
    shared_remaining = round(dated_cap[1] * 100) if dated_cap else None
    allocations = []
    eligible = sorted((x for x in options if x["reason"] is None),
                      key=lambda x: (-x["score"], -x["stats"]["count"], x["key"]))
    for option in eligible:
        scope, ad = option["key"]
        cents = min(remaining, math.floor(option["cap"] * 100 + 1e-6),
                    round(option["scope_cap"] * 100) - scope_spend[scope])
        if ad in shared_ads:
            cents = min(cents, shared_remaining)
        if option["full"]:
            cents = round(option["amount"] * 100)
        if cents <= 0:
            continue
        allocations.append(dict(ad_variant_id=ad, scope={"scope_id": scope},
                                allocation_usd=cents / 100))
        scope_spend[scope] += cents
        if ad in shared_ads:
            shared_remaining -= cents
        remaining -= cents
        if option["full"] or not remaining:
            break
    return allocations, remaining / 100


def decision_metric(case, option):
    scope, ad = option["key"]
    s = option["stats"]
    primary_name = case["objective"]
    unit = "USD"
    value, p_state = s["cpa"], s["primary_status"]
    if primary_name == "max_confirmed_outcomes":
        value, unit = option["forecast"] if option["full"] else s["count"], "count"
        if option["full"] and value is not None and p_state == "confirmed":
            p_state = "projected"
    elif primary_name == "net_value":
        value = option["net"] if option["full"] else ((option["value"] - option["incentive"])
                                                       * s["count"] - s["spend"] if s["count"] is not None else None)
        if value is not None and option["full"] and p_state == "confirmed":
            p_state = "projected"
    elif value is None and p_state == "confirmed":
        p_state = "unavailable"
    primary = metric(primary_name, value, unit, p_state, qualifying_outcomes=s["count"],
                     spend_usd=s["spend"], cost_per_outcome_usd=s["cpa"],
                     outcome_event=case["success_event"])
    if s["count"] is not None and s["spend"]:
        primary["outcomes_per_100_usd"] = round(s["count"] * 100 / s["spend"], 6)
    if primary_name == "net_value":
        primary.update(contribution_per_outcome_usd=option["value"],
                       incentive_per_outcome_usd=option["incentive"],
                       net_contribution_per_dollar=option["net_per_dollar"])
    if option["full"]:
        primary.update(booking_price_usd=option["amount"], projected_outcomes=option["forecast"])
    secondary = metric(case["secondary_metric"], s["rate"], "percent", s["secondary_status"],
                       operator=case["secondary_operator"], limit=float(case["secondary_limit_pct"]),
                       meets_limit=s["passes"], numerator=s["numerator"], denominator=s["denominator"])
    result = dict(ad_variant_id=ad, scope={"scope_id": scope}, primary=primary, secondary=secondary,
                  delivery_ids=[r["delivery"]["delivery_id"] for r in option["records"]])
    audit = [r["routing_audit"] for r in option["records"] if r["routing_audit"]]
    if audit:
        n = sum(r["numerator"] for r in audit) if all(r["numerator"] is not None for r in audit) else None
        d = sum(r["denominator"] for r in audit) if all(r["denominator"] is not None for r in audit) else None
        state = status(audit[0], case["as_of"], ["numerator", "denominator"])
        result["additional_guardrails"] = [metric("live_mode_misroute_count", n, "count", state,
                                                   operator="<=", limit=0, denominator=d,
                                                   meets_limit=(n == 0 if d and state == "confirmed" else None))]
    return result


def describe_stats(s, guard):
    primary = f"{s['count']} qualifying outcomes from {money(s['spend'])}, {money(s['cpa'])} per outcome" if s["cpa"] is not None else (
        f"zero qualifying outcomes from {money(s['spend'])}" if s["count"] == 0 else f"qualifying outcomes {s['primary_status']}")
    secondary = (f"{guard} {s['numerator']}/{s['denominator']} ({s['rate']:.2f}%, "
                 f"{'passes' if s['passes'] else 'fails' if s['passes'] is False else s['secondary_status']})"
                 if s["rate"] is not None else f"{guard} {s['secondary_status']}")
    return primary + " and " + secondary

