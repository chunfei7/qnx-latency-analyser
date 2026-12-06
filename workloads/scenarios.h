/* SPDX-License-Identifier: MIT */
#ifndef QLA_SCENARIOS_H
#define QLA_SCENARIOS_H

/* fixed = 0: planted bug active.  fixed = 1: same work, bug corrected. */
void run_sem_inversion(int fixed);
void name_sem_inversion(const char *low, const char *high, const char *medium);
/* Make the high thread a job with a deadline: after the lock it does 3 ms of
 * work of its own, and the whole round must finish within `us`. 0 (the
 * default) leaves it as it is in w1_sem_inversion. Call before running. */
void deadline_sem_inversion(unsigned us);
void run_msg_chain(int fixed);
void run_same_prio_hog(int fixed);
void run_deadline_miss(int fixed);

#endif
