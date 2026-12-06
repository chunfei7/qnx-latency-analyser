#!/bin/bash
# Capture every program N more times into traces/runs/rK/, to check that the
# results are stable from run to run (not one lucky trace).
#
#   scripts/capture-repeat.sh 5        rounds 1..5
#   scripts/capture-repeat.sh 10 6     rounds 6..10 (continue an earlier batch)
set -e
cd "$(dirname "$0")/.."
N="${1:-5}"; FROM="${2:-1}"
scripts/vm-start.sh
source scripts/programs.sh
for k in $(seq "$FROM" "$N"); do
  export OUT="$PWD/traces/runs/r$k"
  capture_each
done
