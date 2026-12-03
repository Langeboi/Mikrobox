#!/bin/sh
# Builds ONE flashable USB image: Alpine Linux (diskless, runs from RAM) that boots straight
# into Mikrobox Deploy. Flash it with Etcher, Rufus (DD mode) or dd. Works offline: every
# package the stick needs is on the stick.
#
#   ./scripts/usb/build-image.sh                     # -> mbdeploy-usb.img
#   ./scripts/usb/build-image.sh --out /tmp/x.img
#   sudo ./scripts/usb/build-image.sh --device /dev/sdX   # also write it to a stick (ERASES IT)
#
# Needs Docker (or an Alpine machine). No root, loop devices or privileged containers: the
# FAT filesystem is built inside a plain file with mtools.
# Pin the Alpine branch with ALPINE_TAG=3.22 (a Docker tag of the alpine image; default latest).
set -eu

ALPINE_TAG="${ALPINE_TAG:-latest}"
ARCH="${ARCH:-x86_64}"
SIZE_MB="${SIZE_MB:-1536}"
MACTELNET_REF="${MACTELNET_REF:-master}"
OUT="${OUT:-mbdeploy-usb.img}"
DEVICE=""
LABEL=MBDEPLOY

while [ $# -gt 0 ]; do
  case "$1" in
    --device) DEVICE="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 1 ;;
  esac
done

REPO="$(cd "$(dirname "$0")/../.." && pwd)"

# Not on Alpine: run the build in an Alpine container, then (optionally) write the stick here.
if [ ! -f /etc/alpine-release ] && [ -z "${MBD_IN_CONTAINER:-}" ]; then
  command -v docker >/dev/null || { echo "Needs Docker, or run this on Alpine." >&2; exit 1; }
  OUTDIR="$(mkdir -p "$(dirname "$OUT")" && cd "$(dirname "$OUT")" && pwd)"
  docker run --rm -v "$REPO:/src:ro" -v "$OUTDIR:/out" \
    -e MBD_IN_CONTAINER=1 -e ARCH -e SIZE_MB -e MACTELNET_REF \
    "alpine:$ALPINE_TAG" sh /src/scripts/usb/build-image.sh --out "/out/$(basename "$OUT")"
  if [ -n "$DEVICE" ]; then
    [ "$(id -u)" = 0 ] || { echo "Writing to $DEVICE needs root (sudo)." >&2; exit 1; }
    echo "==> Writing $OUT to $DEVICE"
    dd if="$OUT" of="$DEVICE" bs=4M conv=fsync status=progress
  fi
  exit 0
fi
[ -n "${MBD_IN_CONTAINER:-}" ] && REPO=/src

RELEASE="$(cat /etc/alpine-release)"            # e.g. 3.22.2
BRANCH="v$(echo "$RELEASE" | cut -d. -f1,2)"    # e.g. v3.22
echo "==> Alpine $RELEASE ($ARCH)"

apk add --no-cache syslinux dosfstools mtools sfdisk xorriso curl abuild \
  python3 py3-pip build-base autoconf automake libtool gettext-dev openssl-dev linux-headers bsd-compat-headers git >/dev/null

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"   # becomes the stick's filesystem
mkdir -p "$STAGE"

echo "==> Alpine ISO"
ISO="alpine-standard-$RELEASE-$ARCH.iso"
URL="https://dl-cdn.alpinelinux.org/alpine/$BRANCH/releases/$ARCH/$ISO"
curl -fsSL -o "$WORK/$ISO" "$URL"
curl -fsSL "$URL.sha256" | (cd "$WORK" && sha256sum -c -)
xorriso -osirrox on -indev "$WORK/$ISO" -extract / "$STAGE" >/dev/null 2>&1
chmod -R u+w "$STAGE"
rm -rf "$STAGE/boot/syslinux/isolinux.bin" "$STAGE/boot/syslinux/boot.cat"

echo "==> Offline package repository"
PKGS="python3 openssh git nano chrony tzdata usbutils libcrypto3 libintl"
REPODIR="$STAGE/mbrepo/$ARCH"
mkdir -p "$REPODIR"
apk update >/dev/null
apk fetch --no-cache -R -o "$REPODIR" $PKGS >/dev/null
export PACKAGER="Mikrobox Deploy <noreply@localhost>"
abuild-keygen -n -a -q >/dev/null 2>&1 || abuild-keygen -n -a
KEY="$(ls ~/.abuild/*.rsa | head -1)"
apk index --no-warnings -o "$REPODIR/APKINDEX.tar.gz" "$REPODIR"/*.apk
abuild-sign -k "$KEY" "$REPODIR/APKINDEX.tar.gz" >/dev/null

echo "==> Mikrobox Deploy and its Python libraries"
mkdir -p "$STAGE/mbdeploy/lib" "$STAGE/mbdeploy/bin" "$STAGE/mbdeploy/data/templates"
cp -r "$REPO" "$WORK/src"
rm -rf "$WORK/src/.git"
python3 -m pip install --quiet --no-cache-dir --break-system-packages --no-compile \
  --target "$STAGE/mbdeploy/lib" "$WORK/src[deploy]"
cp "$REPO"/scripts/usb/examples/* "$STAGE/mbdeploy/data/templates/"

echo "==> MAC-Telnet client"
git clone --quiet --depth 1 --branch "$MACTELNET_REF" https://github.com/haakonnessjoen/MAC-Telnet "$WORK/mactelnet"
(cd "$WORK/mactelnet" && ./autogen.sh >build.log 2>&1 && LIBS=-lintl ./configure --quiet --disable-nls >>build.log 2>&1 \
  && make >>build.log 2>&1) || { tail -n 60 "$WORK/mactelnet/build.log"; exit 1; }
cp "$WORK/mactelnet/src/mactelnet" "$STAGE/mbdeploy/bin/"
cp "$WORK/mactelnet/LICENSE" "$STAGE/mbdeploy/bin/mactelnet-LICENSE"

echo "==> System overlay"
OVL="$WORK/ovl"
cp -r "$REPO/scripts/usb/overlay" "$OVL"
mkdir -p "$OVL/etc/apk/keys" "$OVL/etc/runlevels/sysinit" "$OVL/etc/runlevels/boot" \
  "$OVL/etc/runlevels/default" "$OVL/etc/runlevels/shutdown"
cp "$KEY.pub" "$OVL/etc/apk/keys/"
cp /etc/apk/keys/* "$OVL/etc/apk/keys/"
printf '/media/usb/apks\n/media/usb/mbrepo\n' > "$OVL/etc/apk/repositories"
printf 'alpine-base\n' > "$OVL/etc/apk/world"
for p in $PKGS; do echo "$p" >> "$OVL/etc/apk/world"; done
for s in devfs dmesg mdev hwdrivers modloop; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/sysinit/$s"; done
for s in bootmisc hostname hwclock modules sysctl syslog networking seedrng; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/boot/$s"; done
for s in sshd chronyd mbdeploy local; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/default/$s"; done
for s in killprocs mount-ro savecache; do ln -sf /etc/init.d/$s "$OVL/etc/runlevels/shutdown/$s"; done
chmod +x "$OVL/etc/init.d/mbdeploy" "$OVL/usr/local/bin/mbdeploy" "$OVL/etc/local.d/"*.start
tar -C "$OVL" -czf "$STAGE/mbdeploy.apkovl.tar.gz" --owner=0 --group=0 .

echo "==> Boot menu"
for cfg in "$STAGE/boot/syslinux/syslinux.cfg" "$STAGE/boot/grub/grub.cfg"; do
  [ -f "$cfg" ] || continue
  # Load the drivers a USB stick needs. The overlay (mbdeploy.apkovl.tar.gz in the stick's
  # root) is found automatically by Alpine's initramfs.
  sed -i -E "s#modules=([^ ]*)#modules=\1,usb-storage,vfat,nls_cp437,nls_iso8859_1#" "$cfg"
  sed -i -E "s#--label \"[^\"]*\"#--label $LABEL#; s#--label [^ \"]+#--label $LABEL#" "$cfg"
  sed -i -E 's/^(TIMEOUT|timeout) .*/\1 1/; s/^set timeout=.*/set timeout=1/' "$cfg"
  echo "--- $cfg"; cat "$cfg"
done
[ -f "$STAGE/boot/syslinux/syslinux.cfg" ] || cp "$STAGE/boot/syslinux/isolinux.cfg" "$STAGE/boot/syslinux/syslinux.cfg" 2>/dev/null || true
# The ISO's EFI boot image hard-codes the CD; on a stick the FAT copy is used instead.
echo "$LABEL" > "$STAGE/.mbdeploy"

echo "==> Building the image ($SIZE_MB MiB)"
USED_MB=$(( $(du -sm "$STAGE" | cut -f1) + 64 ))
[ "$USED_MB" -lt "$SIZE_MB" ] || { echo "Content ($USED_MB MiB) does not fit in $SIZE_MB MiB; raise SIZE_MB." >&2; exit 1; }
PART="$WORK/part.img"
PART_START=2048                                   # sectors (1 MiB)
PART_SECTORS=$(( SIZE_MB * 2048 - PART_START ))
truncate -s $(( PART_SECTORS * 512 )) "$PART"
mkfs.vfat -F 32 -n "$LABEL" "$PART" >/dev/null
export MTOOLS_SKIP_CHECK=1
(cd "$STAGE" && mcopy -s -i "$PART" ./* ::/ && mcopy -i "$PART" .mbdeploy ::/)
for f in "$STAGE"/.boot_repository "$STAGE"/.alpine-release; do
  [ -e "$f" ] && mcopy -o -i "$PART" "$f" ::/
done
syslinux --install --directory /boot/syslinux "$PART"

rm -f "$OUT"
truncate -s "${SIZE_MB}M" "$OUT"
printf 'label: dos\nstart=%s, type=c, bootable\n' "$PART_START" | sfdisk -q "$OUT"
dd if=/usr/share/syslinux/mbr.bin of="$OUT" bs=440 count=1 conv=notrunc 2>/dev/null
dd if="$PART" of="$OUT" bs=1M seek=1 conv=notrunc 2>/dev/null
echo "==> Done: $OUT"
