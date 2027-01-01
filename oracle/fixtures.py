"""Invented cases. `expect` was worked out by hand: one dollar amount per option, in order."""


def option(ad, location, outcomes, spend=100, cap=100, complaints=1, reported=True):
    return dict(ad=ad, location=location, outcomes=outcomes, spend=spend, cap=cap,
                complaints=complaints, reviewed=100, reported=reported)


def problem(expect, options, budget=100, locations=None, group=None):
    return dict(budget=budget, limit_pct=5, locations=locations or {"east": 100, "west": 100},
                options=options, group=group, expect=expect)


FIXTURES = {
    # Best option is capped at 60; the rest goes to the next best.
    "option_cap": problem((60, 40), [option("ad_1", "east", 20, cap=60), option("ad_2", "west", 10)]),
    # Both options share one location cap, so 40 stays unspent.
    "location_cap": problem((60, 0), [option("ad_1", "east", 20), option("ad_2", "east", 10)],
                            locations={"east": 60}),
    # Equal efficiency: the option with more past outcomes wins.
    "tie_on_outcomes": problem((0, 100), [option("ad_1", "east", 10, spend=50),
                                          option("ad_2", "west", 20)]),
    # Fully equal: the earlier location name wins.
    "tie_on_name": problem((0, 100), [option("ad_1", "west", 10), option("ad_2", "east", 10)]),
    # The efficient option breaks the complaint limit; only the weaker one may be funded.
    "guardrail": problem((0, 50), [option("ad_1", "east", 30, complaints=9),
                                   option("ad_2", "west", 10, cap=50)]),
    # Ineligible location, missing report and zero outcomes: spend nothing.
    "abstain": problem((0, 0, 0), [option("ad_1", "north", 30), option("ad_2", "east", 30, reported=False),
                                   option("ad_3", "west", 0)]),
    # One eligible option beside one whose report is not out.
    "unreported_neighbour": problem((100, 0), [option("ad_1", "east", 10),
                                               option("ad_2", "west", 30, reported=False)]),
    # ad_1 and ad_2 share a $50 cap that cuts across the two location caps.
    # Spending the group money in the west frees the east for ad_3.
    "crossed_caps": problem((0, 50, 50), [option("ad_1", "east", 100), option("ad_2", "west", 90),
                                          option("ad_3", "east", 80)],
                            locations={"east": 50, "west": 50}, group=(("ad_1", "ad_2"), 50)),
}
