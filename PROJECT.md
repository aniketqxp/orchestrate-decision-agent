# Orchestrate decision agent

An agent that decides where a marketing agency should spend its clients' remaining ad budgets, and keeps the evidence for each decision. Built for the HackerRank Orchestrate contest, December 2026.

## Run and check

- Run: see `README.md`. `problem_statement.md` is the contest brief.
- Check: `python scripts/check.py`. It runs the tests and opens the exhibit. No test needs a model. Work joins only if nothing here that passes today stops passing.

## Where things live

- Current version: this public repo. Every task starts from it, and finished work goes straight into it.
- Old unsorted changes: kept privately by the owner, not in this repo.
- Data: The contest data is in `dataset/`. Bulk run outputs (`audits/`, `submission*`) stay on the owner's computer.

## Decisions

- 2027-01-01: The contest's own repo belongs to interviewstreet. Nothing is pushed there.
- 2027-01-01: The stricter checker in `decision_agent/`, written on a separate branch, is now part of the current version.

## Tried, not kept

