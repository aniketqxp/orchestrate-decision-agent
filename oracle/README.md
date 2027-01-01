# Brute-force oracle for the budget planner

A later learning exercise, separate from the competition work. The entry was never submitted.

`oracle.py` tries every plan in $10 steps and keeps the best one. It imports no agent code.
`compare.py` runs the preserved 490-variant planner and checker (`submission-quality/code.zip`,
SHA-256 `f55384a343da...`) on the same eight invented problems.

    python -B oracle/compare.py
    python -B -m unittest discover -s oracle -v

A fresh clone lacks the snapshot: only the oracle's own test runs there.

## Feasible is not the same as best

- **Feasible:** the plan breaks no rule. **Best:** no feasible plan gets more expected outcomes.
- The checker's `pass` should not be read as "best".

## Results on the 3,388 enumerated plans

| Oracle | Checker pass | Checker fail | Checker crash |
| --- | ---: | ---: | ---: |
| Best | 28 | 0 | 0 |
| Feasible, not best | **5** | 292 | 0 |
| Infeasible | 0 | 2,953 | **110** |

The planner matched the oracle on 7 of 8 problems.

## Finding 1: greedy filling loses when caps cross (`crossed_caps`)

Budget $100. Two locations capped at $50 each. ad_1 and ad_2 share a $50 cap.

| Option | Outcomes per $100 | Planner | Best |
| --- | ---: | ---: | ---: |
| ad_1, east | 100 | $50 | $0 |
| ad_2, west | 90 | $0 | $50 |
| ad_3, east | 80 | $0 | $50 |
| Expected outcomes | | 50 (and $50 unspent) | 85 |

Taking the most efficient option first uses up both the group cap and the east cap.
The checker passes the planner's plan, and four others between it and the best one. Its tests
for unspent money look at one option at a time, so it does not see that moving money
between two options would free room.

A possible fix is to solve the caps jointly (a small linear program) in place of the greedy
pass. It is not applied here.

## Finding 2: a crash where `fail` is expected (`unreported_neighbour`)

Funding an option whose report is not out, next to an eligible one, raises `TypeError` in the
checker. The plan is not passed, but no verdict is returned. First noted in `../exhibit/README.md`.

## Limits

- Eight hand-made problems, two or three options each, $10 steps. No claim beyond them.
- Expected outcomes assume past efficiency continues. That is the planner's assumption too.
- Not covered: indivisible bookings, net-value objectives, capacity limits, creative approval,
  comparisons, or model steps.
- The shared-cap problem uses the only sentence form the preserved parser recognises.
- Whether any saved run contains this cap structure was not examined, so no saved result is
  restated here.
