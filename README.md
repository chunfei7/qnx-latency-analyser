# QNX latency root-cause analyser

Finds *why* a thread on QNX 8.0 was late, not just *that* it was late.
It reads raw binary `.kev` kernel traces from `tracelogger` (decoded with
QNX's `libtraceparser`), rebuilds every thread's state over time, follows
blocking chains (semaphores, mutexes, MsgSend/MsgReply), and reports the
root cause, how many microseconds each cause cost, and how to fix it.

```
[1] PRIORITY INVERSION THROUGH A MESSAGE PASSING - 5 times, 77.37 ms lost
    Victim:  w2_msg_chain/H_client (priority 30)
    Culprit: w2_msg_chain/M_hog (priority 20)
    Chain:   H_client [REPLY] -> srvA [REPLY] -> srvB
    Fix:     Create the server channel without _NTO_CHF_FIXED_PRIORITY so the
             server thread floats to its client's priority.
```

Built for the QNX Global Hackathon (Developer Tooling). The plain-language
walkthrough is in [docs/EXPLAINER.md](docs/EXPLAINER.md).

## How we know it is right

| Check | Result |
|---|---|
| Planted bugs ([docs/RESULTS.md](docs/RESULTS.md)) | 11 programs: every bug found each time it fired, with the right culprit and chain; durations within 100 µs of the program's own stopwatch; the 3 healthy programs report nothing |
| Held-out programs (`workloads/heldout.c`, [explainer section 8](docs/EXPLAINER.md)) | 6 of the 11 were written after the analyser, to break it. They found 3 mistakes, now fixed and unit-tested |
| "Who woke whom" rule ([docs/WAKERS.md](docs/WAKERS.md)) | checked against kernel-call events the analyser never reads: 649 of 649 wake-ups confirmed |
| Repeat runs ([docs/REPEATS.md](docs/REPEATS.md)) | 55 more captures, all pass, 0 false positives |
| QNX `traceprinter` ([docs/CROSSCHECK.md](docs/CROSSCHECK.md)) | trace decoding: all 187,176 thread events identical, no buffer dropped |
| Unit tests (`analyser/tests`) | 17 tests on hand-made traces, one rule each |

Not done: a comparison with Momentics System Profiler (not in our licence).
Limits are listed in [explainer section 10](docs/EXPLAINER.md).

## Layout

| Path | What it is |
|---|---|
| `workloads/` | Small C programs for QNX. `w1`-`w4` each plant one known timing bug and `w5` is a clean control; `heldout.c` builds six more (`h1`-`h6`) written afterwards to test the analyser |
| `kevdump/` | Runs on QNX: turns a `.kev` trace into JSON Lines using `libtraceparser` |
| `analyser/qla/` | The analyser (Python 3, standard library only) |
| `expected/` | What was planted in each workload, for grading |
| `scripts/` | Build and boot the QNX VM in QEMU, capture traces |
| `traces/` | Captured `.kev` traces and their decoded `.jsonl.gz` |
| `docs/` | Scorecards and the explainer |

## Quick start

```sh
source ~/qnx800/qnxsdp-env.sh
scripts/vm-build.sh          # build the QNX 8.0 x86_64 QEMU image (once)
scripts/vm-start.sh          # boot it (headless, SSH on localhost:2222)
scripts/capture-all.sh       # build, run each workload under tracelogger, fetch traces

cd analyser
python3 -m qla ../traces/w1_sem_inversion.jsonl.gz                 # text report
python3 -m qla.timeline ../traces/w1_sem_inversion.jsonl.gz -o w1.html   # interactive timeline, one file
python3 -m qla.timeline ../traces/*.jsonl.gz --expected ../expected --site site/   # all traces, needs a web server
python3 -m qla.evaluate ../traces ../expected                       # grade against the planted bugs
python3 -m qla.crosscheck ../traces/*.kev                           # compare with traceprinter
python3 -m qla.wakercheck ../traces/*.jsonl.gz                      # check the waker rule against kernel calls
python3 -m unittest -v                                              # unit tests
```

## Licence

MIT, see [LICENSE](LICENSE).
