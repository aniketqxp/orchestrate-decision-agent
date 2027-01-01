import re
import sqlite3
from collections import defaultdict
from pathlib import Path


TABLES = {
    "case_scopes": ("case_id",),
    "ads": ("ad_id",),
    "delivery_report": ("scope_id",),
    "outcome_reports": ("delivery_id",),
    "secondary_reports": ("delivery_id",),
    "ad_limits": ("scope_id", "ad_id"),
    "ab_tests": ("delivery_id",),
    "video_segment_metrics": ("delivery_id",),
}


def sequence(identifier):
    return int(identifier.rsplit("_", 1)[-1])


def latest(rows, cutoff, id_field="report_id"):
    available = [r for r in rows if r["reported_on"] <= cutoff
                 and r.get("effective_on", cutoff) <= cutoff]
    return max(available, key=lambda r: (r["reported_on"], r.get("effective_on", ""),
                                         sequence(r[id_field])), default=None)


def status(row, cutoff, fields):
    if row is None:
        return "unavailable"
    pending = row["settles_on"] and row["settles_on"] > cutoff
    if any(row[f] is None for f in fields):
        return "pending" if row["settles_on"] else "unavailable"
    return "partial_window" if pending else "confirmed"


class Evidence:
    def __init__(self, path):
        self.path = Path(path)
        self.tables = {}
        for table, keys in TABLES.items():
            with sqlite3.connect((self.path / f"{table}.sqlite").resolve().as_uri() + "?mode=ro",
                                 uri=True) as db:
                db.row_factory = sqlite3.Row
                grouped = defaultdict(list)
                for record in db.execute(f"SELECT * FROM {table}"):
                    grouped[tuple(record[k] for k in keys)].append(dict(record))
                self.tables[table] = grouped
        self.deliveries = {r["delivery_id"]: r for rows in self.tables["delivery_report"].values()
                           for r in rows}
        self.scopes = {r["scope_id"]: r for rows in self.tables["case_scopes"].values()
                       for r in rows}
        self.briefs = {}
        for path in (self.path / "campaign_briefs").glob("*.md"):
            content = path.read_text(encoding="utf-8")
            campaign = re.search(r"\bcampaign_\d+\b", content)
            if campaign:
                self.briefs[campaign[0]] = (f"campaign_briefs/{path.name}", content)

    def get(self, table, *keys):
        return self.tables[table].get(keys, [])

    def brief(self, campaign):
        return self.briefs[campaign]

    def performance(self, case):
        cutoff = case["as_of"]
        scopes = self.get("case_scopes", case["case_id"])
        visible_scopes = {scope["scope_id"] for scope in scopes}
        routes = [(scope, self.get("delivery_report", scope["scope_id"]), False) for scope in scopes]
        for identifier in dict.fromkeys(re.findall(r"\bdelivery_\d+\b", case["question"])):
            delivery = self.deliveries.get(identifier)
            if delivery and delivery["scope_id"] not in visible_scopes:
                scope = self.scopes.get(delivery["scope_id"])
                if scope:
                    routes.append((scope, [delivery], True))
        for scope, deliveries, reference in routes:
            for delivery in deliveries:
                if delivery["delivery_date"] > cutoff:
                    continue
                ad = self.get("ads", delivery["ad_id"])[0]
                if ad["campaign_id"] != case["campaign_id"]:
                    continue
                identifier = delivery["delivery_id"]
                outcomes = self.get("outcome_reports", identifier)
                secondary = self.get("secondary_reports", identifier)
                funnels = {r["event"] for r in outcomes if r["stage"] == "funnel"
                           and r["reported_on"] <= cutoff}
                yield {
                    "scope": scope, "delivery": delivery, "ad": ad,
                    "reference_only": reference,
                    "limit": latest(self.get("ad_limits", scope["scope_id"], ad["ad_id"]),
                                    cutoff, "limit_id"),
                    "outcome": latest([r for r in outcomes if r["stage"] == "outcome"
                                       and r["event"] == case["success_event"]], cutoff),
                    "routing_audit": latest([r for r in secondary if r["metric"] == "live_mode_misrouting_rate"],
                                            cutoff) if "zero live-mode misroutes" in case["question"] else None,
                    "secondary": latest([r for r in secondary
                                         if r["metric"] == case["secondary_metric"]], cutoff),
                    "funnel": [latest([r for r in outcomes if r["stage"] == "funnel"
                                       and r["event"] == event], cutoff)
                               for event in sorted(funnels)],
                    "other_outcomes": [latest([r for r in outcomes if r["stage"] == "outcome"
                                                and r["event"] == event], cutoff)
                                       for event in sorted({r["event"] for r in outcomes
                                                            if r["stage"] == "outcome"
                                                            and r["reported_on"] <= cutoff
                                                            and r["event"] != case["success_event"]})],
                    "segments": [r for r in self.get("video_segment_metrics", identifier)
                                 if r["reported_on"] <= cutoff],
                    "tests": [r for r in self.get("ab_tests", identifier)
                              if r["reported_on"] <= cutoff and not reference],
                }

