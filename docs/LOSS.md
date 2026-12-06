# Lost trace data: does the analyser say so, or guess?

When the kernel's trace buffers fill up, events are lost and the kernel writes a DROPPED marker when logging resumes. The analyser reads that marker. Any delay that touches a stretch with lost events is reported as "cannot tell" and is not explained.

This experiment damages good recordings on purpose. For every recording with a planted bug it deletes all events in a 1 ms window, at every 1 ms step from 2 ms before each delay to 2 ms after it, and writes the marker the kernel would write. That is 1234 damaged copies. Each one is analysed twice:

- **With the check**: the analyser as it is.
- **Without the check**: the same damaged copy with the DROPPED marker taken out, which is what a tool that does not look for lost data sees.

An answer is **right** if it is exactly an answer the complete recording gives (same kind, victim, every thread blamed, blocking chain, start time, and length within 0.02 ms). Each delay is judged on its own. Anything else that names a cause is **wrong**.

A delay is **silently missing** if the complete recording has it and the damaged copy neither explains it, nor flags it, nor gets it wrong: it is simply gone from the report. **Start lost** counts the one case the check cannot catch: the deleted window contained the very event that begins the delay ("H starts waiting"), so nothing in the copy says the thread ever waited.

| Recording | Damaged copies | With the check: right | wrong | cannot tell | silently missing | start lost | Without the check: right | wrong | silently missing or start lost | copies with a wrong answer |
|---|---|---|---|---|---|---|---|---|---|---|
| h2_condvar | 130 | 619 | 0 | 50 | 0 | 5 | 630 | 2 | 18 | 2 of 130 |
| h3_mutex_none | 118 | 559 | 0 | 66 | 0 | 5 | 574 | 1 | 15 | 1 of 118 |
| h4_smp | 116 | 550 | 0 | 44 | 0 | 5 | 551 | 9 | 20 | 5 of 116 |
| h6_mixed | 120 | 558 | 0 | 90 | 0 | 4 | 579 | 5 | 20 | 4 of 120 |
| h7_mq | 130 | 624 | 0 | 40 | 0 | 5 | 632 | 0 | 18 | 0 of 130 |
| w1_sem_inversion | 118 | 557 | 0 | 63 | 0 | 4 | 572 | 0 | 18 | 0 of 118 |
| w2_msg_chain | 121 | 562 | 0 | 82 | 0 | 5 | 584 | 6 | 19 | 6 of 121 |
| w3_same_prio_hog | 285 | 8232 | 0 | 256 | 0 | 0 | 8365 | 75 | 53 | 25 of 285 |
| w4_deadline_miss | 96 | 466 | 0 | 34 | 0 | 5 | 470 | 0 | 10 | 0 of 96 |
| **Total** | **1234** | **12727** | **0** | **725** | **0** | **38** | **12957** | **98** | **191** | **43 of 1234** |

With the check, 1234 damaged copies produced 0 wrong answers and 725 honest "cannot tell"s. 38 delays went missing because the event that begins them was deleted, and 0 went missing for any other reason. Without the check, 43 copies gave at least one wrong answer (98 wrong answers in all) and 191 delays went missing with no warning at all.

The check is cautious: 230 of those 725 "cannot tell"s would have come out right without it. That is the price of never guessing.

## What a wrong answer looks like (without the check)

- h2_condvar: cut at 1020.2 ms: said priority inversion, H_consumer by M_hog and pf purge, lasting 21.5 ms; the complete trace says priority inversion by M_hog, lasting 21.5 ms
- h2_condvar: cut at 1234.2 ms: said priority inversion, H_consumer by M_hog, lasting 21.5 ms; the complete trace says priority inversion by M_hog, lasting 21.5 ms
- h3_mutex_none: cut at 1336.3 ms: said priority inversion, H_control by M_hog, lasting 20.0 ms; the complete trace says priority inversion by M_hog, lasting 19.9 ms
- h4_smp: cut at 1016.5 ms: said priority inversion, H_control by M_hog, lasting 18.7 ms; the complete trace says priority inversion by M_hog and M_hog2, lasting 18.7 ms
- h4_smp: cut at 1018.5 ms: said priority inversion, H_control by M_hog, lasting 18.6 ms; the complete trace says priority inversion by M_hog and M_hog2, lasting 18.6 ms
- h6_mixed: cut at 1021.4 ms: said priority inversion, server by M_hog, lasting 19.0 ms; the complete trace says priority inversion by M_hog, lasting 19.2 ms
- h6_mixed: cut at 1422.4 ms: said priority inversion, server by M_hog, lasting 18.9 ms; the complete trace says priority inversion by M_hog, lasting 19.1 ms
- w2_msg_chain: cut at 1019.3 ms: said priority inversion, H_client by clock (0) and iousb_poll_tq and usbdi_resmgr and proc_pool_thread, lasting 20.5 ms; the complete trace says priority inversion by M_hog, lasting 20.5 ms

## Limits

- If the event that begins a wait is lost, the thread never appears to wait, so that delay cannot be listed even as "cannot tell" (the "start lost" column). The same goes for a delay that lies completely inside a lost stretch. The report still starts with a warning that the trace is incomplete, with how many events were lost and where, and the threads around it show up as "could not be checked".
- A late job is the exception: its end marker carries the job's own stopwatch time, so a late job is still listed as "cannot tell" even when its begin marker is lost.
- The damage here is a clean cut on all CPUs. Real loss is per CPU and can be shorter than one event apart; `traces/lossy/` has two recordings with real loss (made with too few kernel buffers) for comparison.
