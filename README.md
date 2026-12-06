# QNX latency root-cause analyser

Finds *why* a thread on QNX 8.0 was late, not just *that* it was late.
It reads raw binary `.kev` kernel traces from `tracelogger` (decoded with
QNX's `libtraceparser`), rebuilds every thread's state over time, follows
blocking chains (semaphores, mutexes, condition variables, message queues,
MsgSend/MsgReply), and reports the root cause, how many microseconds each
cause cost, how to fix it, and how long the delay would be with the fix.

```
[1] PRIORITY INVERSION THROUGH A MESSAGE PASSING - 5 times, 77.37 ms lost
    Victim:  w2_msg_chain/H_client (priority 30)
    Culprit: w2_msg_chain/M_hog (priority 20)
    Chain:   H_client [REPLY] -> srvA [REPLY] -> srvB
    Fix:     Create the server channel without _NTO_CHF_FIXED_PRIORITY so the
             server thread floats to its client's priority.
    What-if: With this fix H_client would have waited about 4.3 ms each time
             instead of 19.8 ms.
```

Three things it does that a trace viewer does not:

* **"Why was I late?" in one sentence.** Click any delay in the timeline (or
  run with `--stories`): *"H_control (priority 30) waited 19.3 ms for a
  semaphore held by L_logger. The work it was waiting for took only 3.9 ms.
  For 15.4 ms of the wait, M_hog (priority 20), which is less important than
  H_control, kept L_logger off the CPU."*
* **What-if, checked against reality.** Every prediction was compared with a
  really fixed and re-run copy of the program: 644 of 655 within 1 ms.
* **It says "cannot tell" when the trace lost events,** instead of guessing.
  In 1,234 deliberately damaged traces it gave 0 wrong answers; the same
  analyser with the check switched off gave 98.

Built for the QNX Global Hackathon (Developer Tooling). The plain-language
walkthrough is in [docs/EXPLAINER.md](docs/EXPLAINER.md).

## How we know it is right

| Check | Result |
|---|---|
| Planted bugs ([docs/RESULTS.md](docs/RESULTS.md)) | 21 programs (9 with a bug, the same 9 with the fix applied, 3 healthy): every bug found each time it fired, with the right culprit and chain; durations within 100 µs of the program's own stopwatch; the 12 healthy and fixed programs report nothing |
| Held-out programs (`workloads/heldout.c`, [explainer section 8](docs/EXPLAINER.md)) | 7 programs were written after the analyser, to break it. They found 3 mistakes, now fixed and unit-tested |
| Repeat runs ([docs/REPEATS.md](docs/REPEATS.md)) | 210 more captures (231 in all). Every planted bug found every time it fired. 1 false alarm in the 132 recordings of healthy programs, described in [explainer section 9](docs/EXPLAINER.md) |
| What-if predictions ([docs/WHATIF.md](docs/WHATIF.md)) | compared with the fixed program really re-run: 644 of 655 within 1 ms (one timer tick of the VM), mean error 0.06 ms |
| Lost trace data ([docs/LOSS.md](docs/LOSS.md)) | 1,234 traces damaged on purpose: 0 wrong answers, 725 honest "cannot tell"; without the check, 98 wrong answers. Two recordings with real kernel event loss are in `traces/lossy/` |
| "Who woke whom" rule ([docs/WAKERS.md](docs/WAKERS.md)) | checked against kernel-call events the analyser never reads: 1,247 of 1,247 wake-ups confirmed |
| QNX `traceprinter` ([docs/CROSSCHECK.md](docs/CROSSCHECK.md)) | trace decoding: all 313,058 thread events of the 21 recordings identical; dropped-event counts identical on the lossy recordings |
| Unit tests (`analyser/tests`) | 24 tests on hand-made traces, one rule each |

Not done: a comparison with Momentics System Profiler (not in our licence).
Limits are listed in [explainer section 10](docs/EXPLAINER.md).

## Layout

| Path | What it is |
|---|---|
| `workloads/` | Small C programs for QNX. `w1`-`w4` each plant one known timing bug and `w5` is a clean control; `heldout.c` builds seven more (`h1`-`h7`) written afterwards to test the analyser; `wfixed.c` and `heldout.c` also build a `_fixed` twin of every bug |
| `kevdump/` | Runs on QNX: turns a `.kev` trace into JSON Lines using `libtraceparser` |
| `analyser/qla/` | The analyser (Python 3, standard library only) |
| `expected/` | What was planted in each workload, for grading, and which program is the fixed twin of which |
| `scripts/` | Build and boot the QNX VM in QEMU, capture traces |
| `traces/` | Captured `.kev` traces and their decoded `.jsonl.gz`; `traces/lossy/` has recordings with lost events |
| `docs/` | Scorecards and the explainer |

## Quick start

```sh
source ~/qnx800/qnxsdp-env.sh
scripts/vm-build.sh          # build the QNX 8.0 x86_64 QEMU image (once)
scripts/vm-start.sh          # boot it (headless, SSH on localhost:2222)
scripts/capture-all.sh       # build, run each workload under tracelogger, fetch traces
scripts/capture-repeat.sh 10 # ten more captures of every program, into traces/runs/

cd analyser
python3 -m qla ../traces/w1_sem_inversion.jsonl.gz                 # text report
python3 -m qla ../traces/w1_sem_inversion.jsonl.gz --stories       # plus one sentence for every delay
python3 -m qla.timeline ../traces/w1_sem_inversion.jsonl.gz -o w1.html   # interactive timeline, one file
python3 -m qla.timeline ../traces/*.jsonl.gz --expected ../expected --site site/   # all traces, needs a web server
python3 -m qla.evaluate ../traces ../expected                       # grade against the planted bugs
python3 -m qla.repeats ../traces/runs ../expected                   # grade the repeat captures
python3 -m qla.whatif ../traces ../expected --runs ../traces/runs   # predictions vs. the fixed twins
python3 -m qla.lossdemo sweep ../traces ../expected                 # damage traces on purpose
python3 -m qla.crosscheck ../traces/*.kev                           # compare with traceprinter
python3 -m qla.wakercheck ../traces/*.jsonl.gz                      # check the waker rule against kernel calls
python3 -m unittest -v                                              # unit tests
```

## Licence

MIT, see [LICENSE](LICENSE).
