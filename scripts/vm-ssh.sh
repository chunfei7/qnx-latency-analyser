#!/bin/bash
# Run a command on the VM as root (or open a shell with no arguments).
source "$(dirname "$0")/vm-env.sh"
exec ssh "${SSH_OPTS[@]}" root@localhost "$@"
