"""Build the offline exhibit from the saved evidence.

    python -B joint_cap/build.py          # write index.html
    python -B joint_cap/build.py --check  # fail if index.html is out of date

Needs the local snapshot. The built page needs nothing.
"""
import html
import json
import re
import sys
from collections import Counter
from pathlib import Path

import run  # also puts oracle/ on sys.path
import oracle
from fixtures import FIXTURES

HERE = Path(__file__).resolve().parent
CASES = {
    "option_cap": "Best ad has its own spending limit",
    "location_cap": "Two ads share one location limit",
    "tie_on_outcomes": "Equal efficiency, more past outcomes wins",
    "tie_on_name": "Full tie, settled by location name",
    "guardrail": "Efficient ad breaks the complaint limit",
    "abstain": "Nothing qualifies, so spend nothing",
    "unreported_neighbour": "One ad has no report yet",
    "crossed_caps": "Shared cap crosses the location caps",
}


def saved():
    """Parse evidence.txt: the eight rows, both verdict tallies and the random-problem results."""
    text = (HERE / "evidence.txt").read_text(encoding="utf-8")
    rows = {m[1]: dict(greedy=int(m[2]), joint=int(m[3]), best=int(m[4]), ms=(m[5], m[6]))
            for m in re.finditer(r"^(\w+) +(\d+) -> (\d+), (\d+) +.*?([\d.]+) -> ([\d.]+)$", text, re.M)}
    tallies = {}
    for label in ("preserved", "experiment"):
        block = re.search(rf"^{label}: (\d+) enumerated.*\n((?:  .*\n)+)", text, re.M)
        tallies[label] = {(c, v): int(n) for c, v, n in re.findall(r"(\w+) +(\w+) +(\d+)", block[2])}
    rand = {}
    for count, family, block in re.findall(r"^(\d+) seeded '(\w+)'.*\n((?:  .*\n?)+)", text, re.M):
        rand[family] = dict(total=int(count), **{who: int(n) for who, n in
                            re.findall(r"(greedy|joint) +same plan as oracle (\d+)", block)})
    if list(rows) != list(FIXTURES) or set(rand) != {"mixed", "crossed"}:
        raise SystemExit("evidence.txt does not have the expected shape")
    return rows, tallies, rand


def rerun(rows, tallies):
    """Run both allocators again and insist they agree with the saved file."""
    fresh = [Counter(), Counter()]
    with run.snapshot():
        for name, problem in FIXTURES.items():
            runs = run.both(problem)
            for tally, (_plan, results) in zip(fresh, runs):
                tally.update(results.values())
            for who, (plan, _results) in zip(("greedy", "joint"), runs):
                if oracle.value(problem, plan) != rows[name][who]:
                    raise SystemExit(f"{name}: {who} differs from evidence.txt")
            if name == "crossed_caps":
                crossed = runs
    if [dict(t) for t in fresh] != [tallies["preserved"], tallies["experiment"]]:
        raise SystemExit("Verdict counts differ from evidence.txt")
    return crossed


def playback(problem, expected):
    """Narrate the greedy rule on the crossed case; must end on the preserved planner's plan."""
    (pair, shared), east, west = problem["group"], problem["locations"]["east"], problem["locations"]["west"]
    plan, steps = [0, 0, 0], [dict(plan=[0, 0, 0], at=None, blocked=None,
                                   say="Greedy takes ads one at a time, most efficient first.")]
    order = sorted(range(3), key=lambda i: -problem["options"][i]["outcomes"] / problem["options"][i]["spend"])
    for i in order:
        option = problem["options"][i]
        room = {option["location"]: problem["locations"][option["location"]] -
                sum(a for a, o in zip(plan, problem["options"]) if o["location"] == option["location"]),
                "budget": problem["budget"] - sum(plan), "own": option["cap"]}
        if option["ad"] in pair:
            room["shared"] = shared - sum(a for a, o in zip(plan, problem["options"]) if o["ad"] in pair)
        amount = min(room.values())
        full = [k for k in ("shared", "east", "west") if room.get(k) == 0]
        plan[i] = amount
        name = option["ad"].replace("_", " ").capitalize()
        limit = " and ".join({"shared": "the shared cap", "east": "the East cap", "west": "the West cap"}[k]
                             for k in (full or [k for k in ("shared", "east", "west") if room.get(k) == amount]))
        say = f"{name} gets ${amount}, which fills {limit}." if amount else f"{name} gets nothing: {limit} is already full."
        steps.append(dict(plan=list(plan), at=i, blocked=None if amount else full, say=say))
    if tuple(plan) != expected or (east, west, shared) != (50, 50, 50):
        raise SystemExit("Playback does not end where the preserved planner does")
    steps[-1]["say"] += f" Greedy stops with ${problem['budget'] - sum(plan)} unspent."
    return steps


def table(head, body):
    cells = lambda row, tag: "".join(f"<{tag}>{c}</{tag}>" for c in row)
    return (f'<div class="scroll"><table><thead><tr>{cells(head, "th")}</tr></thead><tbody>'
            + "".join(f"<tr>{cells(r, 'td')}</tr>" for r in body) + "</tbody></table></div>")


def build():
    rows, tallies, rand = saved()
    (greedy_plan, greedy_results), (joint_plan, _joint_results) = rerun(rows, tallies)
    problem = FIXTURES["crossed_caps"]
    steps = playback(problem, greedy_plan)

    cases = table(["Invented case", "Greedy", "Exact", "Best possible"], [
        [html.escape(CASES[n]), f'<span class="{"miss" if r["greedy"] < r["best"] else ""}">{r["greedy"]}</span>',
         r["joint"], r["best"]] for n, r in rows.items()])

    old, new = tallies["preserved"], tallies["experiment"]
    kinds = [("Best possible", "optimal"), ("Allowed, but not best", "suboptimal"), ("Breaks a rule", "infeasible")]
    plans = table(["What the plan really is", "Checker says", "Preserved", "With the gate"], [
        [label, verdict, f"{old.get((kind, verdict), 0):,}", f"{new.get((kind, verdict), 0):,}"]
        for label, kind in kinds for verdict in ("pass", "fail", "crash")
        if (kind, verdict) in old or (kind, verdict) in new])

    passed = sorted((p for p, found in greedy_results.items() if found == ("suboptimal", "pass")), reverse=True)
    ladder = "".join(
        f'<li><b>{oracle.value(problem, p)}</b><span>${p[0]} / ${p[1]} / ${p[2]}</span></li>'
        for p in passed) + (f'<li class="best"><b>{oracle.value(problem, joint_plan)}</b>'
                            f'<span>${joint_plan[0]} / ${joint_plan[1]} / ${joint_plan[2]}</span></li>')

    speed = [r["ms"] for r in rows.values()]
    crossed_ms = rows["crossed_caps"]["ms"]
    values = dict(
        CASES=cases, PLANS=plans, LADDER=ladder, PASSED=str(len(passed)),
        TOTAL=f"{sum(old.values()):,}", CRASH=str(old.get(("infeasible", "crash"), 0)),
        OLD_MS=crossed_ms[0], NEW_MS=crossed_ms[1],
        RATIO=f"{float(crossed_ms[1]) / float(crossed_ms[0]):.0f}",
        NEW_MAX=max(speed, key=lambda m: float(m[1]))[1],
        CG=str(rand["crossed"]["greedy"]), CJ=str(rand["crossed"]["joint"]), N=str(rand["crossed"]["total"]),
        MG=str(rand["mixed"]["greedy"]), MJ=str(rand["mixed"]["joint"]),
        DATA=json.dumps(dict(
            ads=[dict(name=o["ad"].replace("_", " ").capitalize(), location=o["location"].capitalize(),
                      rate=o["outcomes"]) for o in problem["options"]],
            steps=steps, exact=list(joint_plan))),
    )
    page = (HERE / "template.html").read_text(encoding="utf-8")
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)
    if "{{" in page:
        raise SystemExit("Unfilled placeholder")
    return page


if __name__ == "__main__":
    page = build()
    target = HERE / "index.html"
    if "--check" in sys.argv:
        if target.read_text(encoding="utf-8") != page:
            raise SystemExit("FAIL: index.html is out of date")
        print("PASS: index.html matches the saved evidence and a fresh run")
    else:
        target.write_text(page, encoding="utf-8", newline="\n")
        print(f"Wrote {target.name} ({len(page.encode()):,} bytes)")
