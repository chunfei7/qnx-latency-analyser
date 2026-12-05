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
| Planted bugs ([docs/RESULTS.md](docs/RESULTS.md)) | every bug found each time it fired; durations within 100 µs of the program's own stopwatch; control run clean |
| Repeat runs ([docs/REPEATS.md](docs/REPEATS.md)) | 30 more captures, all pass, 0 false positives |
| QNX `traceprinter` ([docs/CROSSCHECK.md](docs/CROSSCHECK.md)) | every thread event identical; a naive second method gives the same numbers to the microsecond |
| Unit tests (`analyser/tests`) | 12 hand-made traces, one rule each |

## Layout

| Path | What it is |
|---|---|
| `workloads/` | Five small C programs for QNX: four each plant one known timing bug, one is a clean control |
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
python3 -m unittest -v                                              # unit tests
```

## Licence

MIT, see [LICENSE](LICENSE).
