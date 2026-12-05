#!/bin/bash
source "$(dirname "$0")/vm-env.sh"
cd "$VM_DIR"
if [ -f output/qemu.pid ]; then kill "$(cat output/qemu.pid)" 2>/dev/null || true; rm -f output/qemu.pid; echo stopped; fi
