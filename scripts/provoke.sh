#!/bin/bash
# Make a near miss happen on purpose, and record it.
#
#   scripts/provoke.sh <program> <qla_provoke arguments>
#
# The arguments come from the near-miss detector, which prints the whole line:
#   cd analyser && python3 -m qla.nearmiss ../traces/lucky/demo_drone_lucky.jsonl.gz
#
# The program is started by workloads/qla_provoke.c, which is busy at the given
# priority each time the important thread is waiting for the low one. The
# recording goes to traces/provoked/ (or $OUT). SECS sets the recording time.
set -e
W="$1"; shift
[ -n "$W" ] && [ -n "$1" ] || { echo "usage: $0 <program> <qla_provoke arguments>"; exit 2; }
cd "$(dirname "$0")/.."
OUT="${OUT:-traces/provoked}" RUN="./qla_provoke $* --" scripts/capture.sh "$W" "${SECS:-4}"
