# What-if: predicted effect of the fix, checked against the real fix

For every delay it explains, the analyser predicts how long that delay would have been with the recommended fix (see `analyser/qla/whatif.py` for the rule: take away the piece that should not be there, keep the rest). The prediction is made from the buggy recording alone.

To check it, every planted bug has a fixed twin: the same program with the fix really applied, run again on the QNX VM. The twin times itself with its own stopwatch. Each row below compares the two, delay by delay (the same round or the same job number), over 11 independent pairs of recordings.

A prediction counts as right if it is within 1.0 ms of what the twin measured. That is one timer tick of this VM: threads that wake on a timer can start up to one tick apart in two runs of the same program, so two runs of the twin itself differ by that much (the "twin's own spread" column shows it).

| Bug | Fix applied in the twin | Delays compared | With the bug (ms, mean) | Predicted with the fix (ms, mean) | Fixed twin measured (ms, mean) | Twin's own spread (ms, min-max) | Mean error (ms) | Worst error (ms) | Within 1.0 ms |
|---|---|---|---|---|---|---|---|---|---|
| h2_condvar | L_producer runs at priority 25, above M_hog | 55 | 21.49 | 6.21 | 6.21 | 6.09-6.73 | -0.00 | -0.64 | 55/55 |
| h3_mutex_none | the mutex uses PTHREAD_PRIO_INHERIT instead of PTHREAD_PRIO_NONE | 55 | 19.13 | 3.79 | 3.77 | 3.17-5.37 | +0.02 | -1.41 | 53/55 |
| h4_smp | the mutex uses PTHREAD_PRIO_INHERIT instead of a semaphore | 50 | 18.97 | 3.72 | 3.61 | 2.20-4.42 | +0.11 | +1.73 | 48/50 |
| h6_mixed | the lock inside the server is a priority-inheritance mutex instead of a semaphore | 55 | 19.60 | 4.08 | 3.91 | 3.35-4.50 | +0.17 | +1.08 | 54/55 |
| h7_mq | L_producer runs at priority 25, above M_hog | 55 | 21.78 | 6.25 | 6.18 | 6.09-6.35 | +0.07 | +0.40 | 55/55 |
| w1_sem_inversion | the semaphore is replaced by a mutex, which lends H_control's priority to L_logger | 55 | 19.41 | 3.92 | 3.72 | 3.12-4.23 | +0.21 | +3.99 | 53/55 |
| w2_msg_chain | srvB's channel no longer has _NTO_CHF_FIXED_PRIORITY, so srvB serves at the client's priority | 55 | 19.76 | 4.30 | 4.27 | 4.16-4.47 | +0.03 | +0.44 | 55/55 |
| w3_same_prio_hog | batch runs at priority 15, below sensor's 20 | 275 | 15.58 | 1.19 | 1.16 | 0.67-1.64 | +0.03 | +1.33 | 271/275 |
| w4_deadline_miss | the slow job is removed, so every job fits its 10 ms deadline | 56 | 15.13 | no scheduling fix exists: the job's own work is 14.39 ms, 4.39 ms over the deadline | 2.78 | - | - | - | not a timing prediction |

**644 of 655 predictions were within 1.0 ms of the real fixed run.** Over all of them the mean error is +0.06 ms and the mean size of the error is 0.33 ms. The fix was predicted to save 15.0 ms per delay on average; it really saved 15.0 ms.

Error = predicted minus measured, so a negative number means the fix helped a little less than predicted.

## Notes

- w4_deadline_miss: the analyser said that no priority or lock change would help, because each late job ran uninterrupted for longer than its deadline. The twin does less work in those jobs (the only possible fix), so there is no predicted time to compare.
- The twin is a separate run, so the comparison can only be as good as two runs of the same program are alike. Two things differ from run to run on this VM. (1) Where the 1 ms timer tick falls: a thread that wakes on a timer starts up to 1 ms earlier or later, so the high-priority thread reaches the lock with more or less of the critical section left. (2) The host can pause the whole VM for a moment, and system threads that are more important than the program run at different moments. The predictions that are more than 1 ms off are of these kinds: for example, in one round of `w1_sem_inversion` the low-priority thread needed 7.9 ms to finish its critical section instead of the usual 4, so the prediction for that round was 8.2 ms, and the twin's round, which had no such pause, measured 4.2 ms.
- The bugs with no timer inside the wait (`h2_condvar`, `h7_mq`, `w2_msg_chain`) show how good the rule itself is: every prediction within 0.7 ms, mean error under 0.1 ms.
- What the rule leaves out is listed at the top of `analyser/qla/whatif.py`.
