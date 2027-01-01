# Independent decision audit

This read-only audit opens the kickoff SQLite databases and an archived release. It uses its own joins, report selection, monetary arithmetic and optimization. It imports no submission modules. The audit does not run a model or open any media.

## Run on private Kaggle

From the checkout, stage the notebook using the two completed release notebook slugs.

    python audit/stage.py --out .kaggle-independent-audit \
      aniketqxp/hackerrank-orchestrate-quality \
      aniketqxp/hackerrank-orchestrate-challenger

Push the staged private GPU notebook after both mounted sources have published their full artifacts. Each indexed JSON report includes the SHA-256 of the audited CSV, case-level findings and adversarial mutation outcomes.

The notebook verifies the eight-column CSV and case order, checks trace agreement, recovers the exact cutoff snapshots, and recalculates eligibility, guardrails, caps, comparison membership and arm totals. Test price and timing arithmetic use the recorded inputs and the remaining rollout budget. The allocation optimizer compares the recorded buy against an independent linear program in integer cents, or the feasible whole blocks for requests that require one indivisible booking.

The audit can also run inside the challenger notebook before packaging. Pass the mounted incumbent
folder and the challenger working directory as positional arguments. Each folder must contain
the CSV and either the release archive or a sibling `scored_traces.jsonl`. Detected regressions are
reported without failing the audit process.

## Interpret the outputs

- **Hard issues** identify arithmetic failures, inaccessible or stale evidence, unsupported booking, or inconsistent artifact fields. Check each against the source before promotion. The required hard-gate result is zero confirmed errors.
- **Objective gaps** use observed qualifying outcome pace or contribution under the stated terms. The optimizer marks exact free-text creative requirements as unmodeled and pixel/artwork cases as conditional on the archived verification trace. Use an independent reviewer to adjudicate any apparent gap on a conditional case.
- **Missing semantic indicators** route all cases to a targeted reviewer. They indicate that a relevant response element was hard to locate. They are not scored failures and do not determine the better release.
- **Adversarial results** alter actual validated decisions to exercise the audit. A null case ID means the archive lacked an eligible fixture for that mutation. Treat it as untested coverage.

This audit checks that a signed frame is tied to a real delivered segment and an accounted inspection. The semantic correctness of the cue, nuanced test design claims, and credible transfer between campaigns still require expert review. The whole-booking and signed resource patterns are keyed to the kickoff contract wording. Client instructions outside these patterns require qualitative interpretation.

