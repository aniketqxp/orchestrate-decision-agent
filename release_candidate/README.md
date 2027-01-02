# Review-Ready Static Release Candidate

**Status:** Review-ready local static package. **Not deployed.** Requires explicit owner approval before any production deployment.

## Provenance

- **Canonical repository:** `hackerrank-orchestrate-december26`
- **Source commit:** `16710097c69412d9d6815c9ff7e9f592bcdd6c9d` (`pip/decision-agent-de-4a4c67` / `current`)
- **Earlier branch context:** `exhibit/decision-retrospective` (`5500358`), `fix/decision-checker-robustness` (`3a595d8`)
- **Source directories used:**
  - `joint_cap/index.html` → `joint-cap.html` (verbatim copy)
  - `joint_cap/preview.png` → `preview.png` (verbatim copy)
  - `exhibit/index.html` (`DATA.scenarios` and `DATA.snapshot` **only**; `DATA.metrics` completely stripped) → `scenarios.html`
- **New wrapper:** `index.html` (concise workflow narrative, navigation, embedded `preview.png`, scope/exclusion notice)

Note: Tracking IDs `#260/#466/#475/#883` do not appear in this repository's git log or markdown files; no mapping to those IDs is fabricated here.

## Files

| File | Description |
| --- | --- |
| `index.html` | Landing page with workflow narrative, genuine screenshot preview, links to both offline demos, and exclusions/limits summary |
| `joint-cap.html` | Verbatim copy of owner-authored `joint_cap/index.html` (interactive crossed-caps greedy vs exact solver & checker comparison) |
| `scenarios.html` | Standalone synthetic-only explorer over the 36 invented scenarios from `exhibit/index.html` |
| `preview.png` | Verbatim copy of genuine existing screenshot `joint_cap/preview.png` |
| `MANIFEST.json` | Machine-readable manifest with SHA-256 hashes, byte sizes, source paths, and audit status |
| `README.md` | This file |

## Exclusions & Compliance

- Zero contest-supplied text, dataset rows, briefs, images, assets, or files (`dataset/`, `problem_statement.md`).
- Zero historical 500-case run metrics, evaluation reports, CSV hashes, or review-reason tables (`exhibit/index.html` `metrics` block and `exhibit/screenshot.png` are excluded).
- Zero official score or placement claims; the entry was never submitted.
- Zero external network requests; strict Content-Security-Policy headers (`default-src 'none'`).
- Zero paid calls, no new repository, no changes to contest history or existing source directories.

## Test & Verification Notes

- `python -S -B -m unittest discover -s tests -v`: 17/17 passed (isolated hardened checker tests, stdlib only).
- `python -B -m unittest discover -s oracle -v`: 1 passed (`test_hand_answers`), 5 skipped (`submission-quality/code.zip` absent from worktree).
- `python -B -m unittest discover -s joint_cap -v`: 5 skipped (`submission-quality/code.zip` absent from worktree).
- `python scripts/check.py` (via `uv` + PyPI): blocked in offline sandbox (PyPI 403).
- Headless Chrome verification inside the Windows terminal sandbox exits with `2147483651` (sandbox nesting), so the genuine existing `joint_cap/preview.png` is used rather than regenerating a screenshot with `--no-sandbox`.
