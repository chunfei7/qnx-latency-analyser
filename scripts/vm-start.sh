#!/bin/bash
# Boot the QNX 8.0 VM in QEMU (headless) with KVM and user-mode networking.
# SSH is forwarded from localhost:2222 to the VM's port 22, so no sudo or
# network bridge is needed.
set -e
source "$(dirname "$0")/vm-env.sh"
cd "$VM_DIR"
if [ -f output/qemu.pid ] && kill -0 "$(cat output/qemu.pid)" 2>/dev/null; then
  echo "VM already running (pid $(cat output/qemu.pid))"; exit 0
fi
KVM=(-cpu max)
[ -w /dev/kvm ] && KVM=(-enable-kvm -cpu host)
qemu-system-x86_64 -smp 2 "${KVM[@]}" -m 1G \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -netdev user,id=net0,hostfwd=tcp:127.0.0.1:${SSH_PORT}-:22 \
  -device virtio-net-pci,netdev=net0 \
  -kernel output/ifs.bin \
  -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-pci,rng=rng0 \
  -display none -monitor none -serial file:output/qemu.out \
  -pidfile output/qemu.pid -daemonize
echo -n "Waiting for SSH"
for i in $(seq 1 60); do
  if ssh "${SSH_OPTS[@]}" root@localhost true 2>/dev/null; then echo " ready."; exit 0; fi
  echo -n "."; sleep 2
done
echo " timed out; see $VM_DIR/output/qemu.out"; exit 1
