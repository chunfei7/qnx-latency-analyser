#!/bin/bash
# Run one workload on the QNX VM while tracelogger records a wide-mode .kev
# trace, convert the trace with kevdump (libtraceparser) on the VM, and copy
# both files back into traces/ (or $OUT).
#
#   scripts/capture.sh w1_sem_inversion [seconds]
#
# Needs the VM running (scripts/vm-start.sh) and the binaries built (make).
# RUN="./qla_provoke ... --" starts the workload through a helper (see provoke.sh).
#
# The trace is written to /dev/shmem, which is RAM. Writing it to disk would
# wake the disk driver (devb-eide, priority 21) during the run, and that would
# really delay our threads: the measurement would disturb what it measures.
# The programs themselves must sit on disk (shmem is not executable), so we
# sync before starting to make sure nothing is still waiting to be written.
set -e
source "$(dirname "$0")/vm-env.sh"
W="$1"; SECS="${2:-6}"
[ -n "$W" ] || { echo "usage: $0 <workload> [seconds]"; exit 2; }
BIN="$REPO/build/x86_64"
OUT="${OUT:-$REPO/traces}"; mkdir -p "$OUT"
D=/dev/shmem   # flat: shmem has no subdirectories

ssh "${SSH_OPTS[@]}" root@localhost "rm -rf /tmp/qla; rm -f $D/qla-*; mkdir -p /tmp/qla"
scp -q "${SCP_OPTS[@]}" "$BIN/$W" "$BIN/kevdump" "$BIN/qla_provoke" root@localhost:/tmp/qla/

# -w wide events (gives priorities), -n0 -s N: log for N seconds,
# -k/-b: enough buffers that nothing is dropped. KBUF/TBUF override them,
# e.g. KBUF=2 TBUF=2 to lose data on purpose and test the "can't tell" path.
ssh "${SSH_OPTS[@]}" root@localhost "cd /tmp/qla && sync && sleep 1 && \
  (tracelogger -w -n0 -s $SECS -k ${KBUF:-64} -b ${TBUF:-512} -f $D/qla-$W.kev >/dev/null 2>&1 &) && \
  sleep 1 && $RUN ./$W && \
  while pidin -p tracelogger | grep -q tracelogger; do sleep 1; done; \
  ./kevdump -k $D/qla-$W.kev > $D/qla-$W.jsonl && ls -l $D/qla-$W.*"
scp -q "${SCP_OPTS[@]}" root@localhost:$D/qla-$W.kev "$OUT/$W.kev"
scp -q "${SCP_OPTS[@]}" root@localhost:$D/qla-$W.jsonl "$OUT/$W.jsonl"
ssh "${SSH_OPTS[@]}" root@localhost "rm -f $D/qla-*; rm -rf /tmp/qla"
gzip -f "$OUT/$W.jsonl"
echo "saved $OUT/$W.kev and $OUT/$W.jsonl.gz"
