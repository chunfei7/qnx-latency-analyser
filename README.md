# QNX latency root-cause analyser

Finds *why* a thread on QNX 8.0 was late, not just *that* it was late.
It reads raw binary `.kev` kernel traces from `tracelogger` (decoded with
QNX's `libtraceparser`), rebuilds every thread's state over time, follows
blocking chains (semaphores, mutexes, MsgSend/MsgReply), and reports the
root cause and how many microseconds each cause cost.

Built for the QNX Global Hackathon (Developer Tooling).

## Layout

| Path | What it is |
|---|---|
| `workloads/` | Five small C programs for QNX: four each plant one known timing bug, one is a clean control |
| `kevdump/` | Runs on QNX: turns a `.kev` trace into JSON Lines using `libtraceparser` |
| `scripts/` | Build and boot the QNX VM in QEMU, capture traces |
| `traces/` | Captured `.kev` traces and their decoded `.jsonl.gz` |

## Quick start

```sh
source ~/qnx800/qnxsdp-env.sh
scripts/vm-build.sh          # build the QNX 8.0 x86_64 QEMU image (once)
scripts/vm-start.sh          # boot it (headless, SSH on localhost:2222)
scripts/capture-all.sh       # build, run each workload under tracelogger, fetch traces
```

## Licence

MIT, see [LICENSE](LICENSE).
