# Loops

## Rules every session follows
1. `git pull --rebase` if your branch tracks origin, then read CLAUDE.md, docs/PIPELINE.md, this file, docs/lessons.md, docs/decisions.md and docs/progress/STATUS.md.
2. Claim a task: set `State: in_progress` and `Session: <your session name>` in its task file, run `scripts/status.sh --write`, commit.
3. Edit only the files the task lists. Need another file? Write a BLOCKED line instead.
4. After every milestone: append to the task file's Log and to docs/progress/<role>.md (`date time | session | what changed | next`), keep "Next 3 actions" at the end of the log current.
5. Finish: `State: review`, regenerate STATUS.md, commit to your feat/* branch (the orchestrator pushes it). Only the reviewer sets `done`.
6. Decisions another session needs go in docs/decisions.md.
7. Never hand-edit STATUS.md. Never push (the orchestrator does). Never read .env.

## Product loop (runtime Critic)
Per shot: render -> contact sheet -> Critic verdict. Reject -> Scene builder changes ONE thing per the fix_note -> re-render. Max 2 retries; then ship the best-scoring attempt, flagged on the dashboard.

## Task loop
build -> run tests -> reviewer -> PASS, or FAIL with the exact line to fix.
Max 3 rounds. Same test failing with the same message twice in a row = stop and escalate; do not burn round 3 on the same idea.

## Escalation message (write it in your task file and your progress log; status.sh surfaces it)
BLOCKED: <task id> | tried: <what, one line per round> | failing: <exact error or line> | need: <decision or file access>

## Phase loop
A phase is done only when all its tasks are done, `pytest -q` passes, and (from Phase 1) `python -m studio.smoke` renders a 20-second film.
Then the orchestrator runs two independent reviewers on different models. Both PASS -> the orchestrator records the gate in docs/decisions.md (`Current gate:` line) and opens the next phase. Any FAIL -> fix tasks are created. Workers never open a phase themselves.

## Learning loop
At the end of each phase append to `docs/lessons.md`: what broke, why, and the rule that prevents it.
Session prompts for the next phase read `docs/lessons.md` first.

## Never
- Push anything, delete files outside your task, or read `.env`.
- Spend past BUDGET_INR or a tier's cap_inr.
- Mark your own task done.
