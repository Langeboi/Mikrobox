#!/bin/sh
# Boots the USB image in QEMU as a USB stick and waits until the web UI answers.
#   ./scripts/usb/boot-test.sh mbdeploy-usb.img [bios|uefi]
set -eu
IMG="$1"
FIRMWARE="${2:-bios}"
PORT="${PORT:-8080}"
TIMEOUT="${TIMEOUT:-600}"
LOG="${LOG:-boot-$FIRMWARE.log}"

ACCEL="-accel tcg"
[ -w /dev/kvm ] && ACCEL="-accel kvm"
FW=""
if [ "$FIRMWARE" = uefi ]; then
  for f in /usr/share/ovmf/OVMF.fd /usr/share/OVMF/OVMF_CODE.fd /usr/share/qemu/OVMF.fd; do
    [ -f "$f" ] && { FW="-bios $f"; break; }
  done
  [ -n "$FW" ] || { echo "OVMF firmware not found" >&2; exit 1; }
fi

qemu-system-x86_64 $ACCEL -m 1024 -smp 2 $FW -snapshot \
  -device qemu-xhci -drive id=stick,if=none,format=raw,file="$IMG" \
  -device usb-storage,drive=stick,bootindex=0 \
  -netdev user,id=n0,hostfwd=tcp::$PORT-:80 -device virtio-net-pci,netdev=n0 \
  -display none -serial file:"$LOG" &
QEMU=$!
trap 'kill $QEMU 2>/dev/null || true' EXIT

end=$(( $(date +%s) + TIMEOUT ))
while [ "$(date +%s)" -lt "$end" ]; do
  if out="$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/api/platforms" 2>/dev/null)"; then
    echo "Web UI is up after $(( TIMEOUT - (end - $(date +%s)) ))s ($FIRMWARE):"
    echo "$out" | head -c 300; echo
    curl -fsS --max-time 5 "http://127.0.0.1:$PORT/" | grep -c "Mikrobox Deploy" >/dev/null && echo "Index page OK"
    curl -fsS --max-time 5 "http://127.0.0.1:$PORT/api/templates" && echo
    exit 0
  fi
  kill -0 $QEMU 2>/dev/null || { echo "QEMU exited"; break; }
  sleep 5
done
echo "Web UI did not come up ($FIRMWARE). Serial console log:" >&2
tail -n 150 "$LOG" >&2 || true
exit 1
