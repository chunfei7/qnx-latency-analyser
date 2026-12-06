#!/bin/bash
# Build everything, then capture a trace of each workload in turn.
set -e
cd "$(dirname "$0")/.."
source ~/qnx800/qnxsdp-env.sh >/dev/null
make -s -C workloads && make -s -C kevdump
scripts/vm-start.sh
scripts/capture.sh w1_sem_inversion 4
scripts/capture.sh w2_msg_chain     4
scripts/capture.sh w3_same_prio_hog 5
scripts/capture.sh w4_deadline_miss 5
scripts/capture.sh w5_control       9
# held-out scenarios (workloads/heldout.c)
for h in h1_timeout h2_condvar h3_mutex_none h4_smp h5_rr h6_mixed; do
  scripts/capture.sh $h 3
done
