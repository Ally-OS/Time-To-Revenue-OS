#!/bin/sh
set -eu
umask 077
test "$(id -u)" -ne 0 || { echo "Core requires a non-root UID" >&2; exit 1; }
cd /opt/core
if [ ! -d /data/instance ]; then
    python scripts/core_deploy/runtime.py --root /data/instance install --release release.tar
fi
exec python scripts/core_deploy/runtime.py --root /data/instance serve \
    --release release.tar --ui ui --password-file /run/secrets/core_password --container
