#!/bin/bash
# Provoke every near miss we know of, and record each run.
#
#   scripts/provoke-all.sh        one recording of each, into traces/provoked/
#   scripts/provoke-all.sh 5      five more of each, into traces/provoked/r1 .. r5
#
# For each quiet recording the near-miss detector prints the arguments for
# qla_provoke (which threads to watch, what priority to be busy at). Nothing
# here is typed in by hand.
set -e
cd "$(dirname "$0")/.."
QUIET="traces/lucky/*.jsonl.gz traces/h2_condvar_fixed.jsonl.gz traces/h7_mq_fixed.jsonl.gz"
run() {
  for q in $QUIET; do
    w=$(basename "$q" .jsonl.gz)
    args=$(cd analyser && python3 -m qla.nearmiss "../$q" --args)
    secs=3; case "$w" in w*|demo*) secs=4;; esac
    OUT="$1" SECS=$secs scripts/provoke.sh "$w" $args | tail -1
  done
}
if [ -z "$1" ]; then run traces/provoked; else for i in $(seq 1 "$1"); do run "traces/provoked/r$i"; done; fi
