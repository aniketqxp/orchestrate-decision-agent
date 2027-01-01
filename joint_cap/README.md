# Joint-cap allocator: a follow-on experiment

A later learning exercise. It is not part of the competition entry, which was never submitted.
The preserved code, `../oracle/` and `../exhibit/` are not edited.

    python -B joint_cap/run.py                      # output saved in evidence.txt
    python -B -m unittest discover -s joint_cap -v

Both need the local snapshot `submission-quality/code.zip`.

## Read it without the code

Open `index.html`. It is one offline file: the crossed-cap case with a greedy playback, the
eight-case table, the enumerated checker results and the runtime cost. `preview.png` is its
first screen as captured in local Chrome.

    python -B joint_cap/build.py          # rebuild from evidence.txt and a fresh run
    python -B joint_cap/build.py --check  # fail if the page is out of date
    node joint_cap/verify.mjs             # browser check, rewrites preview.png

After regenerating `evidence.txt` (its timings change each run), rebuild the page.

## What changes

`adapter.py` patches two functions in memory for the length of a run:

- **Allocator.** The preserved code still decides eligibility, scores and caps. Its greedy loop is
  replaced by an exact simplex (standard library `Fraction`) that solves all caps together.
  Ties follow the preserved order: efficiency, then past outcomes, then name.
- **No-report gate.** A plan funding an option without a confirmed outcome report gets `fail`
  before the preserved checker sees it.

## Results

| Eight invented problems | Preserved | Experiment |
| --- | ---: | ---: |
| Best plan found | 7 | 8 |
| `crossed_caps` expected outcomes (best is 85) | 50 | 85 |
| Allocations breaking a cap or eligibility rule | 0 | 0 |
| Checker crashes over 3,388 enumerated plans | 110 | 0 |

The 110 crashes became `fail`; no other verdict changed. All of those plans broke a rule.

| 300 seeded problems each, same plan as oracle | Greedy | Joint |
| --- | ---: | ---: |
| `mixed`: eligibility, reports, limits and caps vary | 300 | 300 |
| `crossed`: all eligible, shared pair cuts across locations | 243 | 300 |

The `mixed` set does not tell the two apart. The `crossed` set was built to stress the known gap,
so 57 of 300 is **not** an estimate of how often it happens in real cases.

**Runtime** on these two- and three-option problems, one machine, allocator call only: greedy
about 0.005 ms, joint about 0.1 to 1.1 ms. Larger inputs were not timed.

## Limits

- **The checker is no stricter.** It still passes five suboptimal `crossed_caps` plans. The
  experiment changes which plan is proposed, not what counts as `pass`.
- **Indivisible bookings** are passed to the preserved greedy code. No case here exercises them.
- **Whole cents** are guaranteed by the cap structure here (one shared group). With overlapping
  groups the solver could reach fractional cents, and it raises an error instead of rounding.
- **Tested range:** three options at most, one shared pair, cost-per-outcome objective.
  Net-value objectives, capacity limits and model steps were not exercised.
- Expected outcomes assume past efficiency continues. No saved competition run was re-scored.
