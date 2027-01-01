"""Brute-force reference for a tiny budget problem. Standard library only; imports no agent code.

Problem: put money, in $10 steps, on (ad, location) options to maximise expected outcomes
(amount * outcomes / past_spend). Money may stay unspent.

An option is admissible if its location is eligible, its report is out, it has at least one
outcome and its complaint rate is within the limit. Limits apply per option, per location,
to the total budget and, optionally, to a group of ads taken together.

Ties: among equally good plans, prefer more money on the option with the better efficiency,
then more past outcomes, then the earlier (location, ad) name.
"""
from fractions import Fraction
from itertools import product

STEP = 10


def admissible(problem, option):
    return (option["location"] in problem["locations"] and option["reported"]
            and option["outcomes"] >= 1
            and option["complaints"] * 100 <= problem["limit_pct"] * option["reviewed"])


def feasible(problem, plan):
    """plan: one amount per option, in the order of problem['options']."""
    options = problem["options"]
    if any(a < 0 or a > o["cap"] or (a and not admissible(problem, o)) for a, o in zip(plan, options)):
        return False
    for location, cap in problem["locations"].items():
        if sum(a for a, o in zip(plan, options) if o["location"] == location) > cap:
            return False
    if problem.get("group"):
        ads, cap = problem["group"]
        if sum(a for a, o in zip(plan, options) if o["ad"] in ads) > cap:
            return False
    return sum(plan) <= problem["budget"]


def value(problem, plan):
    return sum((Fraction(a * o["outcomes"], o["spend"]) for a, o in zip(plan, problem["options"])),
               Fraction())


def grid(problem):
    """Every plan on the grid, feasible or not."""
    return product(range(0, problem["budget"] + STEP, STEP), repeat=len(problem["options"]))


def solve(problem):
    options = problem["options"]
    order = sorted(range(len(options)), key=lambda i: (
        -Fraction(options[i]["outcomes"], options[i]["spend"]), -options[i]["outcomes"],
        options[i]["location"], options[i]["ad"]))
    return max((p for p in grid(problem) if feasible(problem, p)),
               key=lambda p: (value(problem, p), [p[i] for i in order]))
