#!/bin/sh
# Builds a bootable USB image of Alpine Linux (diskless, runs from RAM) with Mikrobox Deploy.
#
#   sudo ./scripts/usb/build-image.sh                  # writes mbdeploy-usb.img (2 GiB)
#   sudo ./scripts/usb/build-image.sh --device /dev/sdX  # writes straight to a stick (ERASES IT)
#
# Needs Docker (the build runs in a privileged Alpine container) or a root shell on Alpine.
# Pin versions with ALPINE_VERSION=3.22 ALPINE_RELEASE=3.22.2 MACTELNET_REF=master.
set -eu

ALPINE_VERSION="${ALPINE_VERSION:-3.22}"
ALPINE_RELEASE="${ALPINE_RELEASE:-3.22.2}"
ARCH="${ARCH:-x86_64}"
SIZE_MB="${SIZE_MB:-2048}"
MACTELNET_REF="${MACTELNET_REF:-master}"
OUT="${OUT:-mbdeploy-usb.img}"
DEVICE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --device) DEVICE="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 1 ;;
  esac
done

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
[ "$(id -u)" = 0 ] || { echo "Run as root (sudo)." >&2; exit 1; }

# Re-run ourselves inside Alpine if we are not on Alpine.
if [ ! -f /etc/alpine-release ] && [ -z "${MBD_IN_CONTAINER:-}" ]; then
  command -v docker >/dev/null || { echo "Needs Docker, or run this on Alpine." >&2; exit 1; }
  DEVARGS=""
  [ -n "$DEVICE" ] && DEVARGS="--device $DEVICE"
  OUTDIR="$(cd "$(dirname "$OUT")" && pwd)"
  exec docker run --rm --privileged -v /dev:/dev $DEVARGS \
    -v "$REPO:/src:ro" -v "$OUTDIR:/out" \
    -e MBD_IN_CONTAINER=1 -e ALPINE_VERSION -e ALPINE_RELEASE -e ARCH -e SIZE_MB -e MACTELNET_REF \
    "alpine:$ALPINE_VERSION" sh /src/scripts/usb/build-image.sh \
    ${DEVICE:+--device "$DEVICE"} --out "/out/$(basename "$OUT")"
fi
[ -n "${MBD_IN_CONTAINER:-}" ] && REPO=/src

echo "==> Build tools"
apk add --no-cache alpine-conf syslinux dosfstools sfdisk util-linux mtools curl tar \
  python3 py3-pip build-base autoconf automake libtool gettext-dev openssl-dev linux-headers git >/dev/null

WORK="$(mktemp -d)"
trap 'umount "$WORK/mnt" 2>/dev/null || true; [ -n "${LOOP:-}" ] && losetup -d "$LOOP" 2>/dev/null || true; rm -rf "$WORK"' EXIT
mkdir -p "$WORK/mnt"

echo "==> Alpine $ALPINE_RELEASE ISO"
ISO="alpine-standard-$ALPINE_RELEASE-$ARCH.iso"
URL="https://dl-cdn.alpinelinux.org/alpine/v$ALPINE_VERSION/releases/$ARCH/$ISO"
curl -fsSL -o "$WORK/$ISO" "$URL"
curl -fsSL "$URL.sha256" | (cd "$WORK" && sha256sum -c -)

if [ -n "$DEVICE" ]; then
  TARGET="$DEVICE"
  echo "==> Erasing $DEVICE"
else
  TARGET="$OUT"
  echo "==> Creating $OUT ($SIZE_MB MiB)"
  rm -f "$OUT"; truncate -s "${SIZE_MB}M" "$OUT"
fi
printf 'label: dos\n,,c,*\n' | sfdisk -q "$TARGET"
if [ -n "$DEVICE" ]; then
  partprobe "$DEVICE" 2>/dev/null || sleep 2
  PART="$(lsblk -lnpo NAME "$DEVICE" | sed -n 2p)"
else
  LOOP="$(losetup -fP --show "$OUT")"; PART="${LOOP}p1"
  [ -b "$PART" ] || { partx -a "$LOOP"; sleep 1; }
fi
mkfs.vfat -F 32 -n MBDEPLOY "$PART" >/dev/null

echo "==> Making it bootable (BIOS and UEFI)"
setup-bootable -v "$WORK/$ISO" "$PART"
mount "$PART" "$WORK/mnt"
USB="$WORK/mnt"

echo "==> Packages for the offline apk cache"
mkdir -p "$USB/cache"
PKGS="python3 openssh openssh-server-pam libcrypto3 git nano chrony tzdata usbutils"
apk fetch -R -o "$USB/cache" $PKGS >/dev/null
(cd "$USB/cache" && apk index -o APKINDEX.tar.gz --allow-untrusted *.apk >/dev/null 2>&1 || true)

echo "==> Mikrobox Deploy and its Python libraries"
mkdir -p "$USB/mbdeploy/lib" "$USB/mbdeploy/bin" "$USB/mbdeploy/data/templates"
cp -r "$REPO" "$WORK/src-copy"
python3 -m pip install --quiet --no-cache-dir --break-system-packages --target "$USB/mbdeploy/lib" "$WORK/src-copy[deploy]"
cp "$REPO/scripts/usb/examples/"*.cfg "$USB/mbdeploy/data/templates/" 2>/dev/null || true
cp "$REPO/scripts/usb/examples/"*.json "$USB/mbdeploy/data/templates/" 2>/dev/null || true

echo "==> MAC-Telnet client (MikroTik login by MAC)"
git clone --quiet --depth 1 --branch "$MACTELNET_REF" https://github.com/haakonnessjoen/MAC-Telnet "$WORK/mactelnet"
(cd "$WORK/mactelnet" && ./autogen.sh >/dev/null 2>&1 && ./configure --quiet >/dev/null && make -s >/dev/null)
cp "$WORK/mactelnet/src/mactelnet" "$USB/mbdeploy/bin/"
cp "$WORK/mactelnet/LICENSE" "$USB/mbdeploy/bin/mactelnet-LICENSE" 2>/dev/null || true

echo "==> System overlay (apkovl)"
OVL="$WORK/ovl"
cp -r "$REPO/scripts/usb/overlay" "$OVL"
mkdir -p "$OVL/etc/apk" "$OVL/etc/runlevels/sysinit" "$OVL/etc/runlevels/boot" \
  "$OVL/etc/runlevels/default" "$OVL/etc/runlevels/shutdown"
printf '/media/usb/apks\n/media/usb/cache\n' > "$OVL/etc/apk/repositories"
ln -sf /media/usb/cache "$OVL/etc/apk/cache"
printf 'alpine-base\n%s\n' "$(echo $PKGS | tr ' ' '\n')" > "$OVL/etc/apk/world"
for s in devfs dmesg mdev hwdrivers modloop; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/sysinit/$s"; done
for s in bootmisc hostname hwclock modules sysctl syslog networking seedrng; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/boot/$s"; done
for s in sshd chronyd mbdeploy local; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/default/$s"; done
for s in killprocs mount-ro savecache; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/shutdown/$s"; done
chmod +x "$OVL/etc/init.d/mbdeploy" "$OVL/usr/local/bin/mbdeploy"
tar -C "$OVL" -czf "$USB/mbdeploy.apkovl.tar.gz" --owner=0 --group=0 .

# Boot straight into the overlay from the stick.
for cfg in "$USB/boot/syslinux/syslinux.cfg" "$USB/boot/grub/grub.cfg"; do
  [ -f "$cfg" ] && sed -i 's/modules=loop,squashfs,sd-mod,usb-storage/apkovl=LABEL=MBDEPLOY:mbdeploy.apkovl.tar.gz modules=loop,squashfs,sd-mod,usb-storage,vfat,nls_cp437,nls_iso8859_1/' "$cfg"
done

sync
umount "$USB"
echo "==> Done: ${DEVICE:-$OUT}"
[ -z "$DEVICE" ] && echo "    Write it to a stick with: sudo dd if=$(basename "$OUT") of=/dev/sdX bs=4M conv=fsync status=progress"
