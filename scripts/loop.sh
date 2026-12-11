#!/usr/bin/env bash
# Run one task through the task loop unattended.
# usage: scripts/loop.sh T-001 pipeline-dev
set -euo pipefail
TASK=$1; AGENT=$2; MAX=3; LAST_ERR=""
for round in $(seq 1 $MAX); do
  claude -p "You are $AGENT. Do task $TASK per docs/tasks/$TASK.md. Read CLAUDE.md, docs/LOOPS.md and docs/lessons.md first. Follow the Rules in docs/LOOPS.md. Stop when the task is in review."
  if OUT=$(pytest -q 2>&1); then
    claude -p "You are the reviewer and did not write this code. Review task $TASK against docs/tasks/$TASK.md. Reply on the first line with PASS or FAIL, then the exact line to fix." | tee "/tmp/review_$TASK.txt"
    if head -1 "/tmp/review_$TASK.txt" | grep -q '^PASS'; then echo "$TASK passed in round $round"; exit 0; fi
  else
    ERR=$(echo "$OUT" | tail -5)
    if [ "$ERR" = "$LAST_ERR" ]; then echo "BLOCKED: $TASK same failure twice: $ERR"; exit 1; fi
    LAST_ERR=$ERR
  fi
done
echo "BLOCKED: $TASK failed $MAX rounds, needs you"; exit 1
