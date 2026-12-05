#!/bin/bash
# Capture every workload N more times into traces/runs/rK/, to check that the
# results are stable from run to run (not one lucky trace).
#
#   scripts/capture-repeat.sh 5
set -e
cd "$(dirname "$0")/.."
N="${1:-5}"
scripts/vm-start.sh
for k in $(seq 1 "$N"); do
  export OUT="$PWD/traces/runs/r$k"
  scripts/capture.sh w1_sem_inversion 4
  scripts/capture.sh w2_msg_chain     4
  scripts/capture.sh w3_same_prio_hog 5
  scripts/capture.sh w4_deadline_miss 5
  scripts/capture.sh w5_control       9
done
