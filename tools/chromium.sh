#!/bin/bash
# Boot systemd in a gVisor sandbox and run Chromium (Carbonyl) in it.
# Ctrl-C closes Chromium and removes the sandbox.
#
#   sudo tools/chromium.sh [URL]
#
# Run the systemd scene first. It exports the image to
# /var/tmp/gvisor-demo/systemd-chromium/rootfs.
set -euo pipefail
if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi

URL=${1:-https://www.youtube.com/watch?v=Aq5WXmQQooo}
CID=chromium-$$
WORK=$(mktemp -d /tmp/gvdemo-chromium.XXXXXX)
cd "$(dirname "$0")/.."

r() {
  runsc --root="$WORK/state" --network=host --in-sandbox-cgroup=v2 \
    --allow-suid "$@"
}

cleanup() {
  r delete -force "$CID" >/dev/null 2>&1 || true
  umount -l "$WORK/state/null-netns" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

if [[ ! -x .venv/bin/python ]]; then
  echo "No .venv: run sudo ./demo.py once first." >&2
  exit 1
fi
.venv/bin/python -I -B -c '
import sys
sys.path.insert(0, ".")
from gvdemo.rootdir import root_only_dir
from gvdemo.scenes.systemd import ROOTFS, make_systemd_bundle
root_only_dir(ROOTFS.parents[1])
make_systemd_bundle(sys.argv[1])' "$WORK"

echo "Booting systemd in gVisor…"
r run --bundle "$WORK/bundles/systemd" -detach "$CID"
until [[ $(r exec "$CID" systemctl is-system-running 2>/dev/null) =~ \
         running|degraded ]]; do
  sleep 0.2
done

r exec "$CID" systemd-run --pty --quiet --wait --unit=chromium \
  carbonyl --no-sandbox --autoplay-policy=no-user-gesture-required "$URL" ||
  true
# Reset Carbonyl's screen modes.
printf '\e[?1049l\e[?1000l\e[?1002l\e[?1003l\e[?1006l\e[?25h'
