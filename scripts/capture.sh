#!/bin/bash
# Run one workload on the QNX VM while tracelogger records a wide-mode .kev
# trace, convert the trace with kevdump (libtraceparser) on the VM, and copy
# both files back into traces/.
#
#   scripts/capture.sh w1_sem_inversion [seconds]
#
# Needs the VM running (scripts/vm-start.sh) and the binaries built (make).
set -e
source "$(dirname "$0")/vm-env.sh"
W="$1"; SECS="${2:-6}"
[ -n "$W" ] || { echo "usage: $0 <workload> [seconds]"; exit 2; }
BIN="$REPO/build/x86_64"
OUT="$REPO/traces"; mkdir -p "$OUT"

ssh "${SSH_OPTS[@]}" root@localhost "mkdir -p /tmp/qla && rm -f /tmp/qla/$W.kev /tmp/qla/$W.jsonl"
scp -q "${SCP_OPTS[@]}" "$BIN/$W" "$BIN/kevdump" root@localhost:/tmp/qla/

# -w wide events (gives priorities), -n0 -s N: log for N seconds,
# -k/-b: enough buffers that nothing is dropped.
ssh "${SSH_OPTS[@]}" root@localhost "cd /tmp/qla && \
  (tracelogger -w -n0 -s $SECS -k 64 -b 512 -f /tmp/qla/$W.kev >/tmp/qla/$W.tl.log 2>&1 &) && \
  sleep 1 && ./$W && \
  while pidin -p tracelogger >/dev/null 2>&1 && pidin -p tracelogger | grep -q tracelogger; do sleep 1; done; \
  ./kevdump -k /tmp/qla/$W.kev > /tmp/qla/$W.jsonl && ls -l /tmp/qla/$W.*"
scp -q "${SCP_OPTS[@]}" root@localhost:/tmp/qla/$W.kev root@localhost:/tmp/qla/$W.jsonl "$OUT/"
gzip -f "$OUT/$W.jsonl"
echo "saved $OUT/$W.kev and $OUT/$W.jsonl.gz"
