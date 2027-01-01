"""Follow-on experiment: replace the preserved greedy choice with an exact joint-cap optimizer.

Eligibility, scores and caps still come from the preserved `planner.candidates`. Standard library
only; this module does not import the oracle. The snapshot must already be on sys.path.
"""
from fractions import Fraction


def maximise(objective, rows, limits):
    """Exact simplex: maximise over x >= 0 with rows @ x <= limits, where limits >= 0.

    objective[j] is a tuple, compared lexicographically, so later entries only break ties.
    Bland's rule prevents cycling.
    """
    n, m = len(objective), len(rows)
    table = [[Fraction(v) for v in row] + [Fraction(int(i == k)) for k in range(m)]
             + [Fraction(limits[i])] for i, row in enumerate(rows)]
    zero = tuple(Fraction() for _ in objective[0]) if n else ()
    gain = list(objective) + [zero] * m
    basis = list(range(n, n + m))
    while True:
        enter = next((j for j, g in enumerate(gain) if g > zero), None)
        if enter is None:
            break
        _ratio, _variable, leave = min((table[i][-1] / table[i][enter], basis[i], i)
                                       for i in range(m) if table[i][enter] > 0)
        pivot = table[leave][enter]
        table[leave] = [v / pivot for v in table[leave]]
        for i in range(m):
            factor = table[i][enter]
            if i != leave and factor:
                table[i] = [a - factor * b for a, b in zip(table[i], table[leave])]
        factor = gain[enter]
        gain = [tuple(g - f * table[leave][j] for g, f in zip(gain[j], factor)) for j in range(len(gain))]
        basis[leave] = enter
    solution = [Fraction()] * n
    for i, variable in enumerate(basis):
        if variable < n:
            solution[variable] = table[i][-1]
    return solution


def allocate(case, options):
    """Same signature and result shape as planner.allocate. Money is solved in cents."""
    import planner

    options = list(options)
    if any(o["full"] and o["reason"] is None for o in options):
        # Indivisible bookings are not a linear program: keep the preserved behaviour.
        return GREEDY(case, options)
    budget = round(float(case["budget_usd"]) * 100)
    eligible = sorted((o for o in options if o["reason"] is None and o["score"] > 0),
                      key=lambda o: (-o["score"], -o["stats"]["count"], o["key"]))
    if not eligible:
        return [], budget / 100
    shared_ads, dated_cap = planner.shared_cap(case)
    rows, limits = [[1] * len(eligible)], [budget]
    for j, option in enumerate(eligible):
        rows.append([int(j == k) for k in range(len(eligible))])
        limits.append(int(option["cap"] * 100 + 1e-6))
    for scope in sorted({o["key"][0] for o in eligible}):
        rows.append([int(o["key"][0] == scope) for o in eligible])
        limits.append(round(next(o["scope_cap"] for o in eligible if o["key"][0] == scope) * 100))
    if dated_cap:
        rows.append([int(o["key"][1] in shared_ads) for o in eligible])
        limits.append(round(dated_cap[1] * 100))
    objective = [(Fraction(o["score"]), *(Fraction(int(j == k)) for k in range(len(eligible))))
                 for j, o in enumerate(eligible)]
    cents = maximise(objective, rows, limits)
    if any(c.denominator != 1 for c in cents):
        raise ValueError("Optimum is not a whole number of cents")
    allocations = [dict(ad_variant_id=o["key"][1], scope={"scope_id": o["key"][0]},
                        allocation_usd=int(c) / 100) for o, c in zip(eligible, cents) if c]
    return allocations, (budget - int(sum(cents))) / 100


def gated(evaluate):
    """Wrap the preserved checker: funding without a usable outcome report is a plain `fail`."""
    def check(case, plan, trace, evidence):
        import planner

        options = planner.candidates(case, evidence.performance(case))
        unreported = {o["key"] for o in options
                      if o["score"] is None or o["stats"]["primary_status"] != "confirmed"}
        funded = {(a["scope"]["scope_id"], a["ad_variant_id"])
                  for a in plan["allocations_json"] if a["allocation_usd"]}
        if funded & unreported:
            return dict(case_id=case["case_id"], verdict="fail",
                        issues=[f"Funded without a confirmed outcome report: {key}"
                                for key in sorted(funded & unreported)])
        return evaluate(case, plan, trace, evidence)
    return check


def install(patch):
    """Return the two patches (planner.allocate, evaluator.evaluate) for one comparison run."""
    global GREEDY
    import evaluator
    import planner

    GREEDY = planner.allocate
    return (patch.object(planner, "allocate", allocate),
            patch.object(evaluator, "evaluate", gated(evaluator.evaluate)))


GREEDY = None
