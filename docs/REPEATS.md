# Repeat runs: is the answer stable?

Each workload was captured 5 more times, each a fresh run on the QNX VM, and every trace was graded exactly like `docs/RESULTS.md`.

| Workload | Planted cause | Runs passed | Found / times the bug fired, per run | Worst timing error vs. self-measured (us) | Culprit's share (us, min-max) | Real but not planted | False positives |
|---|---|---|---|---|---|---|---|
| w1_sem_inversion | priority inversion by M_hog | 5/5 | 5/5, 5/5, 5/5, 5/5, 5/5 | 11 | 15037-15739 | 0 | 0 |
| w2_msg_chain | priority inversion by M_hog | 5/5 | 5/5, 5/5, 5/5, 5/5, 5/5 | 98 | 15063-15630 | 0 | 0 |
| w3_same_prio_hog | same priority starvation by batch | 5/5 | 5/5, 5/5, 5/5, 5/5, 5/5 | - | - | 0 | 0 |
| w3_same_prio_hog | deadline miss by batch | 5/5 | 25/25, 25/25, 25/25, 25/25, 25/25 | 16 | - | 0 | 0 |
| w4_deadline_miss | deadline miss by itself | 5/5 | 5/5, 5/5, 5/5, 5/5, 5/5 | 41 | - | 0 | 0 |
| w5_control | none (control) | 5/5 | - | - | - | 0 | 0 |

## Real but not planted (confirmed by the program's own stopwatch)

- none
