#!/bin/bash
# Convert any tracelogger .kev file into the .jsonl.gz the analyser reads.
# The decoding is done by kevdump (QNX libtraceparser) on the QNX VM, so the
# VM must be running (scripts/vm-start.sh) and kevdump built (make -C kevdump).
#
#   scripts/convert-kev.sh path/to/trace.kev [more.kev ...]
#
# Writes path/to/trace.jsonl.gz next to each input.
set -e
source "$(dirname "$0")/vm-env.sh"
[ -n "$1" ] || { echo "usage: $0 <trace.kev> [...]"; exit 2; }
D=/data/qla-convert        # on disk: a trace can be larger than free RAM
ssh "${SSH_OPTS[@]}" root@localhost "rm -rf $D; mkdir -p $D"
scp -q "${SCP_OPTS[@]}" "$REPO/build/x86_64/kevdump" root@localhost:$D/
for f in "$@"; do
  out="${f%.kev}.jsonl.gz"
  scp -q "${SCP_OPTS[@]}" "$f" root@localhost:$D/in.kev
  # the decoded text is streamed back, so it never has to fit on the VM
  ssh "${SSH_OPTS[@]}" root@localhost "cd $D && ./kevdump -k in.kev; rm in.kev" | gzip > "$out"
  echo "$out ($(zcat "$out" | wc -l) lines)"
done
ssh "${SSH_OPTS[@]}" root@localhost "rm -rf $D"
