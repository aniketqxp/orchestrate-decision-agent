import re
import subprocess
from collections import defaultdict
from urllib.error import URLError

import os

from knowledge import rules_for
from creative_intent import applies_existing_edit, visual_edit
from artwork import inspect_production
from review import critique, route
from comparisons import completed, proposed, test_terms
from models import Ollama, creative_copy, inspect_asset
from placement import trafficking_handoff
from planner import allocate, candidates, clean, decision_metric, describe_stats, money, shared_cap


def asset_name(path):
    return re.sub(r"[-_]\d{5,}.*$", "", (path or "").split("/")[-1]).replace("-", " ")


class Agent:
    def __init__(self, evidence, text_model, vision_model, placement_model, cache):
        self.evidence = evidence
        self.text = Ollama(text_model, cache)
        self.vision = Ollama(vision_model, cache)
        self.placement = Ollama(placement_model, cache)
        retry_name = os.environ.get("ORCHESTRATE_PLACEMENT_RETRY_MODEL", "")
        self.placement_retry = Ollama(retry_name, cache, context=12288) if retry_name else None
        self.reviewer = Ollama(os.environ.get("ORCHESTRATE_REVIEW_MODEL", "qwen2.5:7b-instruct"), cache, context=8192)

    def inspect(self, ad_id, second):
        ad = self.evidence.get("ads", ad_id)[0]
        return inspect_asset(self.evidence.path, ad, second, self.vision)

    def plan(self, case):
        references = {}
        usage, tool_errors, media = [], [], []
        question = case["question"]
        brief_path, brief = self.evidence.brief(case["campaign_id"])

        def cite(identifier, detail):
            references.setdefault(identifier, detail)

        cite(brief_path, "Campaign objective, qualifying action and intended audience.")
        rows = list(self.evidence.performance(case))
        checks = route(case, rows)
        rules = rules_for(checks)
        production, art_observations, art_usage = inspect_production(
            self.evidence.path, case, rows, self.reviewer)
        usage.extend(art_usage)
        handoff, observations = None, []
        try:
            handoff, billing, observations = trafficking_handoff(
                self.evidence.path, rows, self.placement, self.placement_retry)
            usage.extend(billing)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            handoff = ""
            tool_errors.append(f"Trafficking handoff: {type(error).__name__}")
        options = list(candidates(case, rows, handoff, production))
        allocations, balance = allocate(case, options)
        funded = {(x["scope"]["scope_id"], x["ad_variant_id"]): x["allocation_usd"] for x in allocations}
        guard = clean(case["secondary_metric"])
        summaries = []
        if production is not None:
            cite(case["case_id"], "The client request specifies the binding production and location rule.")
            checks["creative"] = "authorized artwork crop or locked full image, visible address and unchanged copy/CTA"
            for obs in art_observations:
                asset = obs["asset"]
                if asset and "served_text" in obs:
                    cite(asset, f"Source OCR: {obs['full_text']}. Authorized top {obs['crop_percent']:g}% "
                         f"OCR: {obs['served_text']}. Source hash: {obs['source_sha256']}.")
                summaries.append(f"{obs['ad_id']} production check: {obs['status']}. "
                                 f"The authorized surface is the top {obs['crop_percent']:g}% of the image.")
        cap_members, dated_cap = shared_cap(case)
        if dated_cap:
            day, cap = dated_cap
            cite(case["case_id"], f"Request signs a combined {money(cap)} rollout ceiling for "
                 f"{', '.join(sorted(cap_members))}, effective {day}.")
            summaries.append(f"Combined signed rollout cap {money(cap)} across {', '.join(sorted(cap_members))} "
                             f"as of {day}.")
        for opt in options:
            scope, ad = opt["key"]
            cite(scope, f"{opt['scope']['region']} / {opt['scope']['audience']} / "
                 f"{opt['scope']['channel']} / {opt['scope']['language']}. "
                 f"Eligibility {opt['scope']['eligible']}, scope cap {opt['scope']['max_spend_usd']}.")
            for row in opt["records"]:
                d = row["delivery"]
                cite(d["delivery_id"], f"{ad} on {d['delivery_date']} in {scope}. "
                     f"{money(d['spend_usd'] or 0)} spent, {d['impressions']} impressions, {d['clicks']} clicks.")
                if row["outcome"]:
                    out = row["outcome"]
                    cite(out["report_id"], f"{clean(out['event'])}: {out['count'] if out['count'] is not None else 'pending'}. "
                         f"{out['measurement_definition'] or 'Qualifying outcome snapshot.'}")
                if row["secondary"]:
                    review = row["secondary"]
                    cite(review["report_id"], f"{guard}, {review['numerator']} of {review['denominator']} reviewed "
                         f"over {review['window_days']} days. Published {review['reported_on']}.")
                if row["routing_audit"]:
                    audit = row["routing_audit"]
                    cite(audit["report_id"], f"Separate live-mode audit: {audit['numerator']} misroutes "
                         f"of {audit['denominator']} reviewed.")
                for out in row["funnel"] + row["other_outcomes"]:
                    cite(out["report_id"], f"{clean(out['event'])}: {out['count']}. "
                         f"{out['measurement_definition'] or 'Funnel or alternate outcome snapshot.'}")
            if opt["limit"]:
                lim = opt["limit"]
                cite(lim["limit_id"], f"Effective {lim['effective_on']}. {lim['reason']}")
            label = f"{ad} in {opt['scope']['region']} ({scope})"
            state = (f"book {money(funded[opt['key']])}" if opt["key"] in funded else
                     opt["reason"] or "lower priority or shared scope/budget exhausted")
            summary = f"{label}: {describe_stats(opt['stats'], guard)}. Decision: {state}."
            if opt["full"] and opt["forecast"] is not None:
                summary += f" Signed {money(opt['amount'])} block projects {opt['forecast']} whole qualifying outcomes."
            if case["objective"] == "net_value" and opt["net_per_dollar"] is not None:
                if opt["full"]:
                    summary += f" Projected net {money(opt['net'])} after {money(opt['incentive'])} incentive per outcome."
                else:
                    summary += f" Observed economics imply {money(opt['net_per_dollar'])} net per historical media dollar."
            if opt["reason"] and "pending" in opt["reason"]:
                dates = sorted({x["settles_on"] for r in opt["records"]
                                for x in (r["outcome"], r["secondary"]) if x and x["settles_on"]})
                if dates:
                    summary += f" Recheck after scheduled settlement {', '.join(dates)}."
            if opt["stats"]["passes"] is not None:
                limit = float(case["secondary_limit_pct"])
                rate = opt["stats"]["rate"]
                cushion = limit - rate if case["secondary_operator"] == "<=" else rate - limit
                summary += f" Secondary margin {cushion:+.2f} percentage points."
            summaries.append(summary)
        comparisons = completed(case, rows, cite, funded=funded)
        for obs in observations:
            ad = self.evidence.get("ads", obs["ad_id"])[0]
            window = obs["window"]
            cite(obs["ad_id"], f"Delivered caption: {ad['ad_copy']}. CTA: {ad['cta']}. "
                 f"Original asset {ad['media_path']}, served window {window}. "
                 f"Sampled seconds {obs.get('sampled_seconds', [])}. {obs['detail']}")
            for comparison in comparisons:
                for arm in comparison["arm_results"]:
                    if obs["ad_id"] in arm["ad_variant_ids"]:
                        comparison["varied"].append(f"{arm['arm_id']}: {ad['media_path']}, "
                                                    f"window {window}, CTA {ad['cta']}. {obs['detail']}")
        if observations:
            for comparison in comparisons:
                ctas = {r["ad"]["cta"] for r in rows if any(t["comparison_id"] == comparison["comparison_id"] for t in r["tests"])}
                if len(ctas) > 1:
                    comparison["finding"] += " Playback and CTA differences are bundled in this test."
            winner = next((x for x in observations if x["ad_id"] == handoff), None)
            if winner and winner["detail"]:
                summaries.append(f"Placement approval: {handoff} showed {winner['detail']}.")
            elif not handoff:
                summaries.append("The signed creative cue could not be verified in the served assets.")
        recommendations = []
        by_key = {x["key"]: x for x in options}
        chosen = [by_key[key] for key in funded]
        live = [opt for opt in options if opt["scope"]["eligible"] and opt["ad"]["ad_source"] == "campaign"
                and not all(r.get("reference_only") for r in opt["records"])]
        requested_visual = visual_edit(question)
        wants_edit = bool(re.search(r"\b(test|experiment|follow-up|rewrite|revise|repeat|creative brief|edit|borrow|adapt|placement review|creative to make)\b",
                                    question, re.I))
        peer_request = bool(re.search(r"benchmark|peer|reference extract|past campaign", question, re.I))
        terms = test_terms(case, options, balance, cite)
        wants_edit = wants_edit and bool(re.search(
            r"test(?! driv)|follow-up|experiment|rewrite|revise|repeat|creative brief|edit|borrow|adapt",
            question, re.I))
        wants_edit = wants_edit or requested_visual is not None
        applying_tested_edit = bool(comparisons) and applies_existing_edit(question)
        if applying_tested_edit:
            wants_edit = False
            summaries.append("Use the recorded result to decide whether to apply the tested edit. "
                             "Creative recommendations are limited to the funded, shipped assets.")
        zero_test = re.search(r"for (ad_\d+) only if .* settled count of zero", question, re.I)
        eligible_test = [x for x in live if x["ad"]["ad_id"] == zero_test[1]
                         and x["stats"]["count"] == 0 and x["stats"]["primary_status"] == "confirmed"] if zero_test else []
        if zero_test:
            wants_edit = bool(eligible_test)
            summaries.append(f"Follow-up for {zero_test[1]} "
                             + ("is warranted by a settled zero." if wants_edit else
                                "is deferred until the client condition of a settled zero is established."))
        if production is not None:
            wants_edit = False
            for comparison in comparisons:
                comparison["finding"] += (" Apply the production rule to the new rollout. "
                                          "This historical comparison used the original image and did not test the crop.")
        peer_idea = "idea from the peer creative" in question.lower()
        if peer_idea and not terms and not re.search(r"(?:design|propose) (?:an? )?(?:a/b |controlled )?(?:test|comparison)",
                                                   question, re.I):
            wants_edit = False
        creative_targets = chosen if chosen else live[:1]
        named_ads = list(dict.fromkeys(re.findall(r"\bad_\d+\b", question)))
        if re.search(r"test the second variant", question, re.I):
            test_ads = named_ads or list(dict.fromkeys(x["ad"]["ad_id"] for x in live))
            target = next((x for x in chosen + live if len(test_ads) > 1
                           and x["ad"]["ad_id"] == test_ads[1]), None)
            if target:
                creative_targets = [target] + [x for x in creative_targets if x is not target]
        if eligible_test:
            creative_targets = eligible_test + [x for x in creative_targets if x not in eligible_test]
        if re.search(r"video|timestamp|opening|played|segment", question, re.I):
            segment_target = next((x for x in chosen + live if any(r["segments"] for r in x["records"])), None)
            if segment_target and segment_target not in creative_targets:
                creative_targets = [segment_target] + creative_targets
        named_deliveries = set(re.findall(r"\bdelivery_\d+\b", question))
        peer = [x for x in options if any(r["delivery"]["delivery_id"] in named_deliveries
                                          for r in x["records"])] if named_deliveries else [
            x for x in options if x["ad"]["ad_source"] != "campaign"]
        if peer_request:
            peer.sort(key=lambda o: not any(r["delivery"]["delivery_id"] in question for r in o["records"]))
            creative_targets = creative_targets + peer[:2]
            for item in peer[:2]:
                row = item["records"][0]
                d = row["delivery"]
                ctr = 100 * d["clicks"] / d["impressions"] if d["impressions"] else None
                context = (f"{row['scope']['region']}, {row['scope']['audience']}, "
                           f"{row['scope']['channel']} / {row['scope']['language']}")
                available = [out for out in row["funnel"] + row["other_outcomes"] + [row["outcome"]]
                             if out and out["count"] is not None]
                reports = " ".join(f"{out['report_id']} shows {out['count']} {clean(out['event'])}. "
                                   f"{out['measurement_definition'] or ''}" for out in available)
                ctr_note = f" ({ctr:.2f}% CTR)" if ctr is not None else ""
                supported = (f"The reference lacks a settled {clean(case['success_event'])} result, "
                             f"so it provides engagement context only." if item["stats"]["primary_status"] != "confirmed"
                             else "Use this for context only until audience, offer, event definition and "
                                  "measurement window are matched. A total-interaction rate also cannot "
                                  "be compared directly with an outbound click-through rate.")
                summaries.append(f"Reference {d['delivery_id']} delivered {d['clicks']}/{d['impressions']} "
                                 f"clicks{ctr_note} in {context} on {d['delivery_date']}. {reports} {supported}")
                if peer_idea and item["ad"]["ad_copy"] and chosen:
                    wording = " ".join(item["ad"]["ad_copy"].split())
                    angle = ("Use the same concrete list structure to show what the customer can order in the client app."
                             if wording.count(",") >= 2 else
                             "Lead with a concrete use case from the client's existing offer, using the peer's direct opening as inspiration.")
                    recommendations.append(dict(
                        ad_variant_id=chosen[0]["ad"]["ad_id"], element="peer-inspired opening",
                        proposed_change=angle + " Keep the client's own offer and CTA.",
                        reference=f"{d['delivery_id']} / {item['ad']['ad_id']} catalog copy: {wording}"))
        for opt in creative_targets:
            ad = opt["ad"]
            ad_id = ad["ad_id"]
            row = opt["records"][0]
            copy = ad["ad_copy"] or ""
            caption = " ".join(copy.split())
            path = ad["media_path"]
            cite(ad_id, f"Catalog copy: {caption or 'none'}. CTA: {ad['cta'] or 'none'}. Asset: {path or 'none'}.")
            segments = sorted(row["segments"], key=lambda s: s["segment_start_ms"])
            selected = max(segments, key=lambda s: s["cta_clicks"] / max(s["playbacks_at_start"], 1), default=None)
            second = (selected["segment_start_ms"] + selected["segment_end_ms"]) / 2000 if selected else 0
            visual = None
            needs_pixels = (bool(segments) and bool(re.search(r"timestamp|opening|playback|segment", question, re.I))
                            or (peer_request and opt in peer and "engagement target" in question)
                            or bool(re.search(r"placement review|visual|image detail", question, re.I)))
            if path and needs_pixels and not observations and (not peer_request or opt in peer):
                try:
                    visual, billing = self.inspect(ad_id, second)
                    if billing:
                        usage.append(billing)
                    if visual:
                        media.append(visual)
                        cite(path, f"Local frame inspection at {visual['reference']}. {visual['detail'] or 'Decoded source image.'}")
                except (OSError, URLError, subprocess.SubprocessError, ValueError) as error:
                    tool_errors.append(f"Media inspection {ad_id}: {type(error).__name__}")
            observed = next((o for o in observations if o["ad_id"] == ad_id), None)
            detail = (observed["detail"] if observed else "") or (visual["detail"] if visual else "") or asset_name(path)
            ref = (visual["reference"] if visual else path) or caption
            if observed and observed.get("verified_second") is not None:
                ref = f"{path} at {observed['verified_second']:.3f}s in the served window"
            if opt["key"] in funded and production is not None:
                obs = next(x for x in art_observations
                           if (x["scope_id"], x["ad_id"]) == opt["key"])
                change = (f"Display only the top {obs['crop_percent']:g}% of the source image "
                          f"({obs['served_size'][0]} × {obs['served_size'][1]} px)."
                          if obs["crop_percent"] < 100 else "Use the cleared full image.")
                recommendations.append(dict(ad_variant_id=ad_id, element="authorized placement artwork",
                                            proposed_change=f"{change} Keep the body copy and CTA unchanged.",
                                            reference=obs["asset"]))
            elif opt["key"] in funded or peer_request:
                recommendations.append(dict(ad_variant_id=ad_id, element="approved creative" if opt["key"] in funded
                                            else "reference creative",
                                            proposed_change=(f"Keep the shipped asset. {detail}. Keep the CTA “{ad['cta']}”."
                                                             if ad["cta"] and opt["key"] in funded else
                                                             f"{detail}. Shipped wording: {caption}"),
                                            reference=ref))
            if segments and (wants_edit or re.search(r"video|opening|segment", question, re.I)):
                for segment in segments:
                    segment_id = segment["segment_report_id"]
                    start, end = segment["segment_start_ms"] / 1000, segment["segment_end_ms"] / 1000
                    starts, clicks = segment["playbacks_at_start"], segment["cta_clicks"]
                    rate = f"{100 * clicks / starts:.2f} clicks per 100 starts" if starts else "rate unavailable"
                    cite(segment_id, f"{path}, {start:g}–{end:g}s: {clicks} CTA clicks from {starts} playbacks at segment start ({rate}).")
                if not requested_visual and not observations and not zero_test and len(segments) > 1 and selected["segment_start_ms"] > 0 and not any(x["status"] == "proposed" for x in comparisons):
                    start, end = selected["segment_start_ms"] / 1000, selected["segment_end_ms"] / 1000
                    edit = f"Open with the existing {start:g}–{end:g}s scene. {detail}"
                    recommendations.append(dict(ad_variant_id=ad_id, element="video opening", proposed_change=edit,
                                                reference=f"{path}, {start:g}–{end:g}s from the original video"))
                    if opt in live:
                        comparisons.append(proposed(case, opt, "first shot only", edit, terms))
            if (production is None and not applying_tested_edit and (wants_edit or terms) and opt in live and (not zero_test or opt in eligible_test)
                    and (handoff is None or handoff == ad_id)
                    and not any(x["status"] == "proposed" for x in comparisons)):
                change, edit = requested_visual or ("opening copy only", None)
                draft_required = False
                if not requested_visual:
                    other_brands = {r["ad"]["brand"] for r in rows
                                    if r["ad"]["ad_source"] == "peer" and r["ad"]["brand"]
                                    and r["ad"]["brand"] != ad["brand"]}
                    other_regions = {r["scope"]["region"] for r in rows
                                     if r["scope"]["region"] and len(r["scope"]["region"]) > 3
                                     and r["scope"]["region"] != opt["scope"]["region"]}
                    for writer in (self.text, self.reviewer):
                        if not writer.model:
                            continue
                        try:
                            edit, billing = creative_copy(writer, question, caption, detail, brief,
                                                          other_brands | other_regions)
                            if billing:
                                usage.append(billing)
                        except (OSError, URLError, ValueError) as error:
                            tool_errors.append(f"Copy generation {ad_id}: {type(error).__name__}")
                        if edit:
                            break
                    if not edit:
                        draft_required = True
                        edit = ("Draft and approve a new first sentence in the served language that "
                                "makes the requested cue explicit. Preserve the existing offer and CTA.")
                recommendations.append(dict(ad_variant_id=ad_id, element=change,
                                            proposed_change=edit, reference=(path if requested_visual else caption) or ref))
                proposal = proposed(case, opt, change, edit, terms)
                if draft_required:
                    proposal.update(treatment_draft_required=True, test_ready=False)
                comparisons.append(proposal)
        if any(proposal.get("approval_required") for proposal in comparisons):
            cite(case["case_id"], "The client request requires approval before launching the proposed test.")
            summaries.append("Wait for client approval before launching the proposed test.")
        total = float(case["budget_usd"]) - balance
        preamble = (f"As of {case['as_of']}, book {money(total)} of {money(float(case['budget_usd']))} "
                    f"and leave {money(balance)} unallocated. Optimize {clean(case['objective'])} for "
                    f"{clean(case['success_event'])} with {guard} {case['secondary_operator']} "
                    f"{float(case['secondary_limit_pct']):g}%.")
        bookings = ", ".join(f"{a['ad_variant_id']} in {a['scope']['scope_id']} at {money(a['allocation_usd'])}"
                             for a in allocations)
        if bookings:
            preamble += f" Book {bookings}."
        challenged = [x for x in options if x["key"] not in funded and x["scope"]["eligible"]
                      and x["ad"]["ad_source"] == "campaign" and x["stats"]["cpa"] is not None]
        counterargument = ""
        if challenged:
            rival = max(challenged, key=lambda x: (x["score"] is not None, x["score"] or 0,
                                                   -x["stats"]["cpa"]))
            stat = rival["stats"]
            reason = rival["reason"] or "higher-priority bookings exhausted the applicable room"
            reverse = ("Reconsider after the secondary cohort passes the signed limit." if "secondary" in reason
                       else "Reconsider after qualifying outcomes settle." if "pending" in reason
                       else "Reconsider with documented clearance or fresh settled evidence that changes the ranking.")
            counterargument = (f"Strongest unfunded alternative is {rival['key'][1]} in {rival['key'][0]} "
                               f"at {money(stat['cpa'])} per qualifying outcome. Blocker: {reason}. {reverse}")
        result = dict(case_id=case["case_id"], allocations_json=allocations, unallocated_budget_usd=balance,
                      decision_metrics_json=[decision_metric(case, opt) for opt in options],
                      creative_recommendations_json=recommendations, comparisons_json=comparisons,
                      evidence_refs_json=[dict(source_id=k, detail=v) for k, v in references.items()],
                      rationale=" ".join([preamble, counterargument, *summaries, terms.get("feasibility", "")]).strip())
        objections = []
        try:
            objections, billing = critique(self.reviewer, case, checks, result, rules, observations)
            if billing:
                usage.append(billing)
        except (OSError, ValueError, TypeError) as error:
            tool_errors.append(f"Internal review: {type(error).__name__}")
        trace = dict(case_id=case["case_id"], brief=brief_path, as_of=case["as_of"], evidence=rows,
                     production_observations=art_observations,
                     request_checks=checks, methods=[x["id"] for x in rules], reviewer_objections=objections,
                     media=media, placement_observations=observations, placement_selection=handoff, model_usage=usage, model_errors=tool_errors,
                     approval=[dict(scope_id=x["key"][0], ad_id=x["key"][1], reasons=x["reason"],
                                    approved_cap_usd=x["cap"], full=x["full"]) for x in options],
                     result=result)
        return result, trace

