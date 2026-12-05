/* SPDX-License-Identifier: MIT */
#ifndef QLA_SCENARIOS_H
#define QLA_SCENARIOS_H

/* fixed = 0: planted bug active.  fixed = 1: same work, bug corrected. */
void run_sem_inversion(int fixed);
void run_msg_chain(int fixed);
void run_same_prio_hog(int fixed);
void run_deadline_miss(int fixed);

#endif
