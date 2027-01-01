# Decision retrospective (private, offline)

Open `index.html` in a browser. The entry was never submitted, so there is no score or placement.

**What:** an agent that funds only the ad and location pairs that dated evidence supports, and leaves the rest unspent.

**How:** the preserved planner and checker run over invented inputs (36 combinations). The page only looks up their results.

**How well:** saved automated case outcomes for eight full-run variants. These are not decision accuracy.

## Rebuild and check

Run from the checkout root. These need the local, uncommitted run artifacts
(`submission-quality/code.zip`, the saved run folders and, for replay, `dataset/`),
so a fresh clone can open the page but cannot rebuild it.

    python exhibit/build.py          # writes index.html
    python exhibit/build.py --check  # fails if index.html differs from a fresh build
    python -B exhibit/replay.py      # replays the 490 variant from saved traces
    node exhibit/verify.mjs          # headless Chrome checks, writes screenshot.png

## Provenance

- Reported variant: `.kaggle-orchestrate-release/quality/run1`, 490 pass / 10 review / 0 fail.
  Its CSV matches `submission-quality/output.csv`; code snapshot `code.zip` SHA-256 `f55384a343da...`.
- Baseline: `baseline_eval`, 474 / 26 / 0, zero model calls. No code snapshot was saved.
- The root `output.csv` and `submission/` are an earlier 500 / 0 / 0 snapshot with a different checker.
- The working `code/` differs from every saved archive and has no saved full run.
  `planner.py` and `evidence.py` match the 490 snapshot; `agent.py` and `evaluator.py` do not.

## Known limits

- The checker shares `candidates()` with the planner, so a shared wrong assumption passes both.
- Defect in the preserved checker (not fixed here): if a plan funds a pair whose outcome is not yet
  reported while another pair is eligible, `evaluate` raises `TypeError` comparing against a `None`
  score instead of returning `fail`. The saved runs record no failures. The page's negative control
  uses scored pairs only.
- `audit/content-review.md` records a 12-case manual audit of the 490 variant.
- Challenge data and briefs are not copied here. The scenario inputs are invented.
