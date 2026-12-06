# Repeat runs: is the answer stable?

Each workload was captured 10 more times, each a fresh run on the QNX VM, and every trace was graded exactly like `docs/RESULTS.md`.

| Workload | Planted cause | Runs passed | Found / times the bug fired, per run | Worst timing error vs. self-measured (us) | Culprit's share (us, min-max) | Real but not planted | False positives |
|---|---|---|---|---|---|---|---|
| h1_timeout | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h2_condvar | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 57 | 15071-16174 | 0 | 0 |
| h2_condvar_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h3_mutex_none | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 18 | 15086-15802 | 0 | 0 |
| h3_mutex_none_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h4_smp | priority inversion by M_hog and M_hog2 | 10/10 | 5/5, 5/5, 4/4, 5/5, 4/4, 4/4, 4/4, 5/5, 5/5, 4/4 | 105 | 14903-16182 | 0 | 0 |
| h4_smp_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h5_rr | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h6_mixed | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 43 | 15051-17724 | 0 | 0 |
| h6_mixed_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| h7_mq | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 20 | 15043-16595 | 0 | 0 |
| h7_mq_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| w1_sem_inversion | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 17 | 15057-19060 | 0 | 0 |
| w1_sem_inversion_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| w2_msg_chain | priority inversion by M_hog | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 146 | 15071-16858 | 0 | 0 |
| w2_msg_chain_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| w3_same_prio_hog | same priority starvation by batch | 10/10 | 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5, 5/5 | - | - | 0 | 0 |
| w3_same_prio_hog | deadline miss by batch | 10/10 | 25/25, 25/25, 25/25, 25/25, 25/25, 25/25, 25/25, 25/25, 25/25, 25/25 | 116 | - | 0 | 0 |
| w3_same_prio_hog_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| w4_deadline_miss | deadline miss by itself | 10/10 | 5/5, 5/5, 5/5, 5/5, 6/5, 5/5, 5/5, 5/5, 5/5, 5/5 | 72 | - | 1 | 0 |
| w4_deadline_miss_fixed | none (healthy) | 10/10 | - | - | - | 0 | 0 |
| w5_control | none (healthy) | 10/10 | - | - | - | 0 | 0 |

## Real but not planted (confirmed by the program's own stopwatch)

- r5, w4_deadline_miss: 1 more late job(s) of ctrl_loop that nobody planted. The program's own stopwatch confirms each was late. The analyser says the job's own work took longer than usual, which is all that can be seen from inside a VM when the host pauses it.
