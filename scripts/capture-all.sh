#!/bin/bash
# Build everything, then capture a trace of each program in turn:
# the planted bugs (w1-w4, h2-h4, h6, h7), their fixed twins (*_fixed),
# and the healthy programs (w5, h1, h5). The list is in programs.sh.
set -e
cd "$(dirname "$0")/.."
source ~/qnx800/qnxsdp-env.sh >/dev/null
make -s -C workloads && make -s -C kevdump
scripts/vm-start.sh
source scripts/programs.sh
capture_each
