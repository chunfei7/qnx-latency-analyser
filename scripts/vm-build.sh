#!/bin/bash
# (Re)build the QNX 8.0 x86_64 QEMU image with mkqnximage.
# Needs: source ~/qnx800/qnxsdp-env.sh
set -e
source "$(dirname "$0")/vm-env.sh"
[ -f "$SSH_KEY" ] || ssh-keygen -q -t ed25519 -N '' -C qnxvm -f "$SSH_KEY"
mkdir -p "$VM_DIR" && cd "$VM_DIR"
mkqnximage --type=qemu --arch=x86_64 --cpu=2 --ram=1G --hostname=qnxlat \
  --ssh-ident="$SSH_KEY.pub" --secure-procfs=no --noprompt --force --build
