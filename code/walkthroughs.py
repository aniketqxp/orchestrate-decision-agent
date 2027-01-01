"""Render judge-facing examples directly from verified scored traces."""
import argparse
import itertools
import json
from pathlib import Path


def funding(trace):
    return {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in trace["result"]["allocations_json"]}


def approved(traces):
    for trace in traces:
        for obs in trace.get("placement_observations", []):
            if obs["ad_id"] != trace.get("placement_selection") or not obs["window"]:
                continue
            row = next((r for r in trace["evidence"] if r["ad"]["ad_id"] == obs["ad_id"]
                        and (obs["ad_id"], r["scope"]["scope_id"]) in funding(trace)), None)
            if row:
                yield trace, obs, row["ad"]["media_path"]


def walkthroughs(traces):
    sections = []
    for t in traces:
        metrics = t["result"]["decision_metrics_json"]
        funded = [m for m in metrics if (m["ad_variant_id"], m["scope"]["scope_id"]) in funding(t)]
        rejected = [m for m in metrics if m["secondary"]["meets_limit"] is False]
        pair = next(((b, r) for b, r in itertools.product(funded, rejected)
                     if b["scope"] == r["scope"] and b["primary"]["name"] == "cost_per_outcome"
                     and r["primary"]["name"] == "cost_per_outcome" and r["primary"]["value"] is not None
                     and b["primary"]["value"] is not None and r["primary"]["value"] < b["primary"]["value"]), None)
        if pair:
            booked, blocked = pair
            guard = blocked["secondary"]
            sections.append(f"- **Cheaper ad fails the guardrail ({t['case_id']}).** Book "
                            f"{booked['ad_variant_id']} at historical cost {booked['primary']['value']:.2f} "
                            f"per qualifying outcome. {blocked['ad_variant_id']} was cheaper "
                            f"({blocked['primary']['value']:.2f}) on {', '.join(blocked['delivery_ids'])}, "
                            f"but its {guard['name']} was {guard['value']:.2f}% against "
                            f"{guard['operator']} {guard['limit']}%. Reconsider with a settled passing review.")
            break
    by_asset = {}
    for trace, obs, asset in approved(traces):
        if asset in by_asset:
            other, paired = by_asset[asset]
            if paired["ad_id"] != obs["ad_id"] and paired["window"] != obs["window"]:
                sections.append(f"- **One master, two bookings ({other['case_id']} and {trace['case_id']}).** "
                                f"Both use {asset}. The first books {paired['ad_id']} from {paired['window']}s "
                                f"({paired['detail']}). The second books {obs['ad_id']} from {obs['window']}s "
                                f"({obs['detail']}). Revisit if the signed cue or the served edit changes.")
                break
        else:
            by_asset[asset] = trace, obs
    for t in traces:
        proposals = [c for c in t["result"]["comparisons_json"] if c["status"] == "proposed"]
        late = next((slot for proposal in proposals for slot in [proposal, *proposal.get("slot_options", [])]
                     if slot.get("fits_budget") is True and slot.get("fits_deadline") is False), None)
        if late:
            sections.append(f"- **Affordable test misses readout ({t['case_id']}).** Rollout leaves "
                            f"${t['result']['unallocated_budget_usd']:.2f}. The ${late['estimated_cost_usd']:.2f} "
                            f"test would report on {late['result_date']}. Revisit with an approved earlier "
                            "delivery slot or a later client review date.")
            break
    return sections


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--readme", type=Path, required=True)
    args = parser.parse_args()
    with args.trace.open(encoding="utf8") as stream:
        examples = walkthroughs([json.loads(line) for line in stream])
    with args.readme.open("a", encoding="utf8", newline="\n") as stream:
        stream.write("\n## Evidence walkthroughs\n\n" + "\n".join(examples) + "\n")
    print(f"Rendered {len(examples)}/3 walkthroughs.", flush=True)

