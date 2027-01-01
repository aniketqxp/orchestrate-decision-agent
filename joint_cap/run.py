"""Before/after comparison against the unchanged oracle.

    python -B joint_cap/run.py
"""
import random
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "oracle"))

import compare  # noqa: E402
import oracle  # noqa: E402
from fixtures import FIXTURES  # noqa: E402

import adapter  # noqa: E402

RANDOM_CASES, SEED = 300, 445


@contextmanager
def snapshot():
    sys.dont_write_bytecode = True
    with tempfile.TemporaryDirectory() as folder:
        compare.load_snapshot(folder)
        try:
            yield
        finally:
            sys.path.remove(folder)


def both(problem):
    """(preserved run, experiment run) for one problem; each is (plan, {grid plan: result})."""
    before = compare.run(problem)
    first, second = adapter.install(mock.patch)
    with first, second:
        after = compare.run(problem)
    return before, after


def plan_of(allocate, problem):
    """Only the allocator's choice, without running the checker."""
    from planner import candidates

    case, rows = compare.adapt(problem)
    allocations, _balance = allocate(case, list(candidates(case, rows)))
    chosen = {(a["scope"]["scope_id"], a["ad_variant_id"]): a["allocation_usd"] for a in allocations}
    plan = [chosen.pop((o["location"], o["ad"]), 0) for o in problem["options"]]
    if any(v != int(v) for v in plan):
        raise AssertionError("Amount is not a whole dollar")
    return tuple(int(v) for v in plan), chosen


def random_problem(rng):
    options = []
    for i in range(3):
        outcomes, reported = rng.choice([0, 10, 20, 20, 30, 45]), rng.random() > 0.15
        options.append(dict(ad=f"ad_{i + 1}", location=rng.choice(["east", "west", "north"]),
                            outcomes=outcomes, spend=rng.choice([50, 100]),
                            cap=rng.randrange(0, 11) * 10, complaints=rng.choice([1, 1, 1, 9]),
                            reviewed=100, reported=reported))
    locations = {name: rng.randrange(1, 11) * 10 for name in ("east", "west")}
    group = (("ad_1", "ad_2"), rng.randrange(1, 11) * 10) if rng.random() < 0.6 else None
    return dict(budget=rng.choice([50, 100]), limit_pct=5, locations=locations,
                options=options, group=group)


def crossed_problem(rng):
    """All three options admissible, with the shared pair cutting across the two locations."""
    options = [dict(ad=f"ad_{i + 1}", location=location, outcomes=rng.choice([10, 20, 30, 45, 60]),
                    spend=rng.choice([50, 100]), cap=rng.randrange(5, 11) * 10, complaints=1,
                    reviewed=100, reported=True)
               for i, location in enumerate(("east", "west", "east"))]
    return dict(budget=100, limit_pct=5,
                locations={name: rng.randrange(3, 9) * 10 for name in ("east", "west")},
                options=options, group=(("ad_1", "ad_2"), rng.randrange(3, 9) * 10))


FAMILIES = {"mixed": random_problem, "crossed": crossed_problem}


def score_random(make):
    import planner

    rng = random.Random(SEED)
    tally = Counter()
    for _ in range(RANDOM_CASES):
        problem = make(rng)
        best = oracle.solve(problem)
        for label, allocate in (("greedy", planner.allocate), ("joint", adapter.allocate)):
            plan, unknown = plan_of(allocate, problem)
            feasible = not unknown and oracle.feasible(problem, plan)
            tally[label, "exact"] += plan == best
            tally[label, "infeasible"] += not feasible
            tally[label, "short"] += feasible and oracle.value(problem, plan) < oracle.value(problem, best)
    return tally


def timed(allocate, problem, repeats=200):
    from planner import candidates

    case, rows = compare.adapt(problem)
    options = list(candidates(case, rows))
    start = time.perf_counter()
    for _ in range(repeats):
        allocate(case, options)
    return (time.perf_counter() - start) / repeats * 1000


def main():
    with snapshot():
        import planner

        totals = [Counter(), Counter()]
        print("case                  outcomes (greedy -> joint, best)  feasible  checker  ms (greedy -> joint)")
        for name, problem in FIXTURES.items():
            runs = both(problem)
            for total, (_plan, results) in zip(totals, runs):
                total.update(results.values())
            (old, old_results), (new, new_results) = runs
            best = oracle.solve(problem)
            adapter.install(mock.patch)  # binds adapter.GREEDY for the direct timing below
            print(f"{name:<22}{float(oracle.value(problem, old)):>5g} -> {float(oracle.value(problem, new)):g}, "
                  f"{float(oracle.value(problem, best)):g}".ljust(56)
                  + f"{oracle.feasible(problem, old)!s:.1}->{oracle.feasible(problem, new)!s:.1}      "
                  f"{old_results[old][1]}->{new_results[new][1]}  "
                  f"{timed(planner.allocate, problem):.3f} -> {timed(adapter.allocate, problem):.3f}"
                  + ("" if new == best else f"  MISMATCH {new} != {best}"))
        for label, total in zip(("preserved", "experiment"), totals):
            print(f"\n{label}: {sum(total.values())} enumerated plans (oracle category, checker verdict)")
            for (category, verdict), count in sorted(total.items()):
                print(f"  {category:<10} {verdict:<6} {count}")

        adapter.install(mock.patch)
        for family, make in FAMILIES.items():
            tally = score_random(make)
            print()
            print(f"{RANDOM_CASES} seeded '{family}' problems (seed {SEED}, allocator only)")
            for label in ("greedy", "joint"):
                print(f"  {label:<7} same plan as oracle {tally[label, 'exact']}, "
                      f"fewer outcomes {tally[label, 'short']}, infeasible {tally[label, 'infeasible']}")


if __name__ == "__main__":
    main()
