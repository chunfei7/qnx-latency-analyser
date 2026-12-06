#!/bin/bash
# The list of programs and how many seconds to trace each one for.
# Used by capture-all.sh and capture-repeat.sh.
PROGRAMS="
w1_sem_inversion:4 w2_msg_chain:4 w3_same_prio_hog:5 w4_deadline_miss:5 w5_control:9
w1_sem_inversion_fixed:4 w2_msg_chain_fixed:4 w3_same_prio_hog_fixed:5 w4_deadline_miss_fixed:5
h1_timeout:3 h2_condvar:3 h3_mutex_none:3 h4_smp:3 h5_rr:3 h6_mixed:3 h7_mq:3
h2_condvar_fixed:3 h3_mutex_none_fixed:3 h4_smp_fixed:3 h6_mixed_fixed:3 h7_mq_fixed:3
"
capture_each() {
  for p in $PROGRAMS; do
    "$(dirname "${BASH_SOURCE[0]}")/capture.sh" "${p%%:*}" "${p##*:}"
  done
}
