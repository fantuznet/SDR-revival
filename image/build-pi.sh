#!/usr/bin/env bash
# Build a Raspberry Pi 3 / Pi 4 SD-card image of the SDR box edge node.
#
#   sudo image/build-pi.sh <raspios|ubuntu> [options]
#   image/build-pi.sh <raspios|ubuntu> --render-only DIR   (cloud-init files only, for CI)
#
# Starts from the official 64-bit image (checksum pinned below): Raspberry Pi
# OS Lite (Debian 13 "trixie") or Ubuntu Server 26.04 for Raspberry Pi. Both
# boot on the Pi 3, 3B+, 4, 400, CM4 and Zero 2 W. The script grows the root
# partition, installs the edge-node software inside the image
# (scripts/01-install.sh --edge, readsb via 06-adsb.sh), creates the login
# user and writes cloud-init files to the boot partition for hostname,
# timezone and Wi-Fi. The result is an .img.xz to write to a microSD card
# (Raspberry Pi Imager "Use custom", balenaEtcher or dd). See image/README.md.
#
# Building needs root (loop devices, mount, chroot) and an arm64 host, or an
# x86 host with qemu-user-static registered for aarch64 (much slower). The
# GitHub workflow pi-image.yml builds on an arm64 runner.
#
# Options:
#   --img FILE             use this upstream .img.xz instead of downloading (still verified)
#   --out DIR              output directory (default: dist/image)
#   --cache DIR            download cache (default: ~/.cache/sdr-box-iso)
#   --hostname NAME        default: sdrbox-pi
#   --user NAME            default: sdr
#   --password-hash HASH   crypt(3) hash (openssl passwd -6); default: generate a
#                          random password, print it, expire it at first login
#   --ssh-key FILE         public key for the user (repeatable); turns SSH
#                          password login off
#   --first-boot-credentials
#                          for published images: no password or key inside;
#                          the owner writes them into sdrbox-credentials.txt on
#                          the card's boot partition before the first boot
#   --timezone TZ          default: Etc/UTC
#   --keymap XKB           default: us (e.g. ch for Swiss German)
#   --country CC           Wi-Fi regulatory domain, default: CH
#   --wifi-ssid SSID       join this Wi-Fi network (Ethernet is always on)
#   --wifi-password-file F file holding the Wi-Fi password (first line)
#   --no-packages          leave the software out: the Pi installs it over the
#                          network at its first boot (smaller, faster build)
#   --no-adsb              do not build readsb into the image
#   --no-kiosk             leave the touch kiosk out (cage, browser, sdr-kiosk.service;
#                          see docs/kiosk.md). With it, sdrbox-kiosk.txt on the boot
#                          partition turns it on, off or picks the panel
#   --grow MIB             extra space for the software (default: 2048)
#   --no-compress          keep the .img (no .xz)
#   --render-only DIR      write user-data, network-config and meta-data to DIR and stop
#   -h, --help
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

# ------------------------------------------------------------------ pinned images
# Raspberry Pi OS Lite 64-bit: name and SHA-256 from
# https://www.raspberrypi.com/software/operating-systems/ (release 2026-12-24).
RASPIOS_DATE="2026-12-24"
RASPIOS_IMG="${RASPIOS_DATE}-raspios-trixie-arm64-lite.img.xz"
RASPIOS_SHA256="32c714792587ada27dc9fb56fce9fe6f5232705d2321635ee6866078427e8e34"
RASPIOS_URLS=(
  "https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-${RASPIOS_DATE}/${RASPIOS_IMG}"
)
# Ubuntu Server for Raspberry Pi: from
# https://cdimage.ubuntu.com/releases/26.04.1/release/SHA256SUMS.
UBUNTU_PI_VERSION="26.04.1"
UBUNTU_PI_IMG="ubuntu-${UBUNTU_PI_VERSION}-preinstalled-server-arm64+raspi.img.xz"
UBUNTU_PI_SHA256="d59ef9c6e85b906995501f166d00726ab80b59be7b65cdeac0fa31b996053e13"
UBUNTU_PI_URLS=(
  "https://cdimage.ubuntu.com/releases/${UBUNTU_PI_VERSION}/release/${UBUNTU_PI_IMG}"
  "https://old-releases.ubuntu.com/releases/${UBUNTU_PI_VERSION}/${UBUNTU_PI_IMG}"
)

# ------------------------------------------------------------------ helpers
say()  { printf '==> %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*" >&2; }
die()  { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
usage() { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; }

# ------------------------------------------------------------------ arguments
DISTRO="${1:-}"
case "$DISTRO" in
  raspios|ubuntu) shift ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

LOCAL_IMG=""; OUT_DIR="$REPO/dist/image"; CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/sdr-box-iso"
HOSTNAME_="sdrbox-pi"; USERNAME="sdr"; PASSWORD_HASH=""; SSH_KEY_FILES=()
TIMEZONE="Etc/UTC"; KEYMAP="us"; COUNTRY="CH"; WIFI_SSID=""; WIFI_PASSWORD_FILE=""
PACKAGES=1; ADSB=1; KIOSK=1; GROW_MIB=2048; COMPRESS=1; RENDER_ONLY=""; FIRST_BOOT_CREDENTIALS=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --img) LOCAL_IMG="${2:?}"; shift ;;
    --out) OUT_DIR="${2:?}"; shift ;;
    --cache) CACHE="${2:?}"; shift ;;
    --hostname) HOSTNAME_="${2:?}"; shift ;;
    --user) USERNAME="${2:?}"; shift ;;
    --password-hash) PASSWORD_HASH="${2:?}"; shift ;;
    --ssh-key) SSH_KEY_FILES+=("${2:?}"); shift ;;
    --timezone) TIMEZONE="${2:?}"; shift ;;
    --keymap) KEYMAP="${2:?}"; shift ;;
    --country) COUNTRY="${2:?}"; shift ;;
    --wifi-ssid) WIFI_SSID="${2:?}"; shift ;;
    --wifi-password-file) WIFI_PASSWORD_FILE="${2:?}"; shift ;;
    --first-boot-credentials) FIRST_BOOT_CREDENTIALS=1 ;;
    --no-packages) PACKAGES=0 ;;
    --no-adsb) ADSB=0 ;;
    --no-kiosk) KIOSK=0 ;;
    --grow) GROW_MIB="${2:?}"; shift ;;
    --no-compress) COMPRESS=0 ;;
    --render-only) RENDER_ONLY="${2:?}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (see --help)" ;;
  esac
  shift
done

# Values end up in YAML and shell: keep them boring.
[[ "$HOSTNAME_" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Bad --hostname: $HOSTNAME_"
[[ "$USERNAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "Bad --user: $USERNAME"
[[ "$USERNAME" != root ]] || die "--user root is not allowed"
[[ "$TIMEZONE" =~ ^[A-Za-z0-9_+/-]+$ ]] || die "Bad --timezone: $TIMEZONE"
[[ "$KEYMAP" =~ ^[a-z]{2,8}$ ]] || die "Bad --keymap: $KEYMAP"
[[ "$COUNTRY" =~ ^[A-Z]{2}$ ]] || die "Bad --country: $COUNTRY"
[[ "$GROW_MIB" =~ ^[0-9]{1,6}$ ]] || die "Bad --grow: $GROW_MIB"
[[ -z "$PASSWORD_HASH" || "$PASSWORD_HASH" =~ ^[A-Za-z0-9./\$=,-]+$ || "$PASSWORD_HASH" == '!' ]] \
  || die "Bad --password-hash (expected crypt(3) output)"

if [[ $FIRST_BOOT_CREDENTIALS == 1 ]]; then
  [[ -z "$PASSWORD_HASH" && ${#SSH_KEY_FILES[@]} -eq 0 ]] \
    || die "--first-boot-credentials takes no --password-hash or --ssh-key: the owner sets them on the card"
  PASSWORD_HASH='!'   # locked until the first boot sets it
fi

SSH_KEYS=()
for f in "${SSH_KEY_FILES[@]}"; do
  [[ -r "$f" ]] || die "Cannot read --ssh-key $f"
  while IFS= read -r line; do
    [[ -z "$line" || "$line" == \#* ]] && continue
    [[ "$line" =~ ^(ssh-|ecdsa-|sk-)[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ [^\"\\]*)?$ ]] || die "Not a public key line in $f"
    SSH_KEYS+=("$line")
  done < "$f"
done

WIFI_PASSWORD=""
if [[ -n "$WIFI_SSID" ]]; then
  [[ -n "$WIFI_PASSWORD_FILE" ]] || die "--wifi-ssid needs --wifi-password-file (an open network is not supported)"
  [[ -r "$WIFI_PASSWORD_FILE" ]] || die "Cannot read $WIFI_PASSWORD_FILE"
  IFS= read -r WIFI_PASSWORD < "$WIFI_PASSWORD_FILE" || true
  [[ ${#WIFI_SSID} -le 32 ]] || die "--wifi-ssid is longer than 32 bytes"
  [[ ${#WIFI_PASSWORD} -ge 8 && ${#WIFI_PASSWORD} -le 63 ]] || die "Wi-Fi password must be 8 to 63 characters"
  for v in "$WIFI_SSID" "$WIFI_PASSWORD"; do
    [[ "$v" =~ ^[[:print:]]+$ ]] || die "Wi-Fi name and password must be printable characters"
  done
elif [[ -n "$WIFI_PASSWORD_FILE" ]]; then
  die "--wifi-password-file needs --wifi-ssid"
fi

# ------------------------------------------------------------------ rendering
yaml_quote() { # double-quoted YAML scalar
  local s=${1//\\/\\\\}
  s=${s//\"/\\\"}
  printf '"%s"' "$s"
}

prepare_values() {
  SSH_PWAUTH=true; [[ ${#SSH_KEYS[@]} -gt 0 ]] && SSH_PWAUTH=false
  RENDERER=""
  # Raspberry Pi OS manages the network with NetworkManager, Ubuntu Server with networkd.
  [[ $DISTRO == raspios ]] && RENDERER=$'  renderer: NetworkManager\n'
  WIFI=""
  if [[ -n "$WIFI_SSID" ]]; then
    WIFI="  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: \"$COUNTRY\"
      access-points:
        $(yaml_quote "$WIFI_SSID"):
          password: $(yaml_quote "$WIFI_PASSWORD")"
  fi
  INSTANCE_ID="sdrbox-pi-${INSTANCE_STAMP:-$(date -u +%Y%m%d%H%M%S)}"
}

# render <template> <outfile>: replace @NAME@ placeholders; fail on leftovers.
render() {
  local out
  shopt -u patsub_replacement 2>/dev/null || true
  out="$(cat "$1")"
  out="${out//@HOSTNAME@/$HOSTNAME_}"
  out="${out//@USERNAME@/$USERNAME}"
  out="${out//@TIMEZONE@/$TIMEZONE}"
  out="${out//@KEYMAP@/$KEYMAP}"
  out="${out//@SSH_PWAUTH@/$SSH_PWAUTH}"
  out="${out//@INSTANCE_ID@/$INSTANCE_ID}"
  out="${out//@RENDERER@/$RENDERER}"
  # Last: the Wi-Fi name or password could contain text that looks like a placeholder.
  if grep -qE '@[A-Z_]+@' <<<"${out//@WIFI@/}"; then die "Unrendered placeholder in $1"; fi
  out="${out//@WIFI@/$WIFI}"
  printf '%s\n' "$out" > "$2"
}

render_cloud_init() { # render_cloud_init <dir>
  render "$HERE/pi/user-data.in" "$1/user-data"
  render "$HERE/pi/network-config.in" "$1/network-config"
  render "$HERE/pi/meta-data.in" "$1/meta-data"
  if [[ $FIRST_BOOT_CREDENTIALS == 1 ]]; then
    render "$HERE/pi/sdrbox-credentials.txt" "$1/sdrbox-credentials.txt"
  fi
  if [[ $KIOSK == 1 ]]; then
    install -m 0644 "$HERE/kiosk/sdrbox-kiosk.txt" "$1/sdrbox-kiosk.txt"
  fi
}

if [[ -n "$RENDER_ONLY" ]]; then
  INSTANCE_STAMP=render
  prepare_values
  mkdir -p "$RENDER_ONLY"
  render_cloud_init "$RENDER_ONLY"
  say "Rendered the $DISTRO cloud-init files into $RENDER_ONLY"
  exit 0
fi

# ------------------------------------------------------------------ host checks
[[ $EUID -eq 0 ]] || die "Building the image needs root (loop devices, mount, chroot): run it with sudo"
for t in curl xz sha256sum sfdisk losetup e2fsck resize2fs mount umount chroot git; do
  have "$t" || die "Missing $t (apt install curl xz-utils fdisk e2fsprogs mount git)"
done
case "$(uname -m)" in
  aarch64|arm64) ;;
  *) [[ -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]] \
       || die "Not an arm64 host and no qemu-aarch64 binfmt: apt install qemu-user-static binfmt-support" ;;
esac

# ------------------------------------------------------------------ password
EXPIRE_PASSWORD=0; GENERATED_PASSWORD=""
if [[ -z "$PASSWORD_HASH" ]]; then
  have openssl || die "Missing openssl (or pass --password-hash)"
  GENERATED_PASSWORD="$(openssl rand -base64 12 | tr -d '/+=' | cut -c1-14)"
  PASSWORD_HASH="$(printf '%s' "$GENERATED_PASSWORD" | openssl passwd -6 -stdin)"
  EXPIRE_PASSWORD=1
fi
prepare_values

# ------------------------------------------------------------------ upstream image
case "$DISTRO" in
  raspios) IMG_NAME="$RASPIOS_IMG"; UP_VERSION="$RASPIOS_DATE"; WANT_SHA="$RASPIOS_SHA256"; URLS=("${RASPIOS_URLS[@]}") ;;
  ubuntu)  IMG_NAME="$UBUNTU_PI_IMG"; UP_VERSION="$UBUNTU_PI_VERSION"; WANT_SHA="$UBUNTU_PI_SHA256"; URLS=("${UBUNTU_PI_URLS[@]}") ;;
esac
mkdir -p "$CACHE" "$OUT_DIR"

fetch() { # fetch <dest> <url>...
  local dest=$1 url; shift
  for url in "$@"; do
    say "Downloading $url"
    if curl --fail --location --retry 3 --continue-at - -o "$dest.part" "$url"; then
      mv "$dest.part" "$dest"; return 0
    fi
    rm -f "$dest.part"
  done
  return 1
}

if [[ -n "$LOCAL_IMG" ]]; then
  SRC_IMG="$LOCAL_IMG"
else
  SRC_IMG="$CACHE/$IMG_NAME"
  [[ -f "$SRC_IMG" ]] || fetch "$SRC_IMG" "${URLS[@]}" || die "Could not download $IMG_NAME"
fi
printf '%s  %s\n' "$WANT_SHA" "$SRC_IMG" | sha256sum --check --status || die "Checksum mismatch for $SRC_IMG (expected $WANT_SHA)"
say "sha256 OK: $(basename "$SRC_IMG")"

# ------------------------------------------------------------------ working copy
REPO_VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$REPO/sdrbox/pyproject.toml" | head -n1)"
VARIANT=""; [[ $PACKAGES == 0 ]] && VARIANT="-netinstall"
OUT="$OUT_DIR/sdr-box-${REPO_VERSION:-dev}-pi-${DISTRO}-${UP_VERSION}-arm64${VARIANT}.img"
rm -f "$OUT" "$OUT.xz"
say "Unpacking to $OUT"
xz -dc -T0 "$SRC_IMG" > "$OUT"
truncate -s "+${GROW_MIB}M" "$OUT"
# Partition 2 (the root file system) takes the new space.
echo ", +" | sfdisk --no-reread --no-tell-kernel -q -N 2 "$OUT"

MNT="$(mktemp -d)"; LOOP=""
cleanup() {
  set +e
  if [[ -n "$MNT" ]] && mountpoint -q "$MNT"; then
    [[ -L "$MNT/etc/resolv.conf.sdrbox" || -e "$MNT/etc/resolv.conf.sdrbox" ]] && mv -fT "$MNT/etc/resolv.conf.sdrbox" "$MNT/etc/resolv.conf"
    rm -f "$MNT/usr/sbin/policy-rc.d"
    umount -R "$MNT"
  fi
  [[ -n "$LOOP" ]] && losetup -d "$LOOP"
  rmdir "$MNT" 2>/dev/null
}
trap cleanup EXIT

LOOP="$(losetup --find --show --partscan "$OUT")"
for _ in $(seq 20); do [[ -b "${LOOP}p2" ]] && break; sleep 0.5; done
[[ -b "${LOOP}p1" && -b "${LOOP}p2" ]] || die "No partitions on $LOOP"
e2fsck -fy "${LOOP}p2" >/dev/null || [[ $? -le 1 ]] || die "e2fsck failed on the root file system"
resize2fs "${LOOP}p2" >/dev/null

mount "${LOOP}p2" "$MNT"
# Both systems mount the FAT boot partition at /boot/firmware (fstab); the
# Ubuntu image ships without the empty mount point.
grep -qE '[[:space:]]/boot/firmware[[:space:]]' "$MNT/etc/fstab" || die "/etc/fstab has no /boot/firmware: not a Pi image?"
mkdir -p "$MNT/boot/firmware"
mount "${LOOP}p1" "$MNT/boot/firmware"
for d in dev dev/pts proc sys; do mount --bind "/$d" "$MNT/$d"; done
mount -t tmpfs tmpfs "$MNT/run"
mount -t tmpfs tmpfs "$MNT/tmp"

# Name resolution for apt inside the image, restored afterwards (Ubuntu's is
# a symlink into /run).
mv -fT "$MNT/etc/resolv.conf" "$MNT/etc/resolv.conf.sdrbox" 2>/dev/null || true
cp -L /etc/resolv.conf "$MNT/etc/resolv.conf"
# No service starts inside the chroot.
printf '#!/bin/sh\nexit 101\n' > "$MNT/usr/sbin/policy-rc.d"; chmod 0755 "$MNT/usr/sbin/policy-rc.d"

# ------------------------------------------------------------------ payload
say "Copying the repository and the setup script into the image"
install -d -m 0755 "$MNT/opt/sdr-box/src" "$MNT/opt/sdr-box/media"
if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  git -C "$REPO" archive --format=tar HEAD | tar -x -C "$MNT/opt/sdr-box/src"
else
  tar -c -C "$REPO" --exclude=./dist --exclude=./.git . | tar -x -C "$MNT/opt/sdr-box/src"
fi
install -m 0755 "$HERE/pi/chroot-setup.sh" "$HERE/pi/first-boot-credentials.sh" "$MNT/opt/sdr-box/media/"
install -m 0644 "$HERE/pi/sdr-image-credentials.service" "$HERE/pi/sdr-box-pi-firmware.conf" "$MNT/opt/sdr-box/media/"
printf '%s\n' "${SSH_KEYS[@]}" > "$MNT/opt/sdr-box/media/authorized_keys"
chmod 0600 "$MNT/opt/sdr-box/media/authorized_keys"
{
  printf 'SDRBOX_IMAGE_DISTRO=%q\n' "$DISTRO"
  printf 'SDRBOX_IMAGE_USER=%q\n' "$USERNAME"
  printf 'SDRBOX_IMAGE_HOSTNAME=%q\n' "$HOSTNAME_"
  printf 'SDRBOX_IMAGE_PASSWORD_HASH=%q\n' "$PASSWORD_HASH"
  printf 'SDRBOX_IMAGE_EXPIRE_PASSWORD=%q\n' "$EXPIRE_PASSWORD"
  printf 'SDRBOX_IMAGE_PACKAGES=%q\n' "$PACKAGES"
  printf 'SDRBOX_IMAGE_ADSB=%q\n' "$ADSB"
  printf 'SDRBOX_IMAGE_KIOSK=%q\n' "$KIOSK"
  printf 'SDRBOX_IMAGE_FIRST_BOOT_CREDENTIALS=%q\n' "$FIRST_BOOT_CREDENTIALS"
  printf 'SDRBOX_IMAGE_UPSTREAM=%q\n' "$IMG_NAME"
} > "$MNT/opt/sdr-box/media/image.env"
chmod 0600 "$MNT/opt/sdr-box/media/image.env"

say "Setting up inside the image (this takes a while)"
chroot "$MNT" /bin/bash /opt/sdr-box/media/chroot-setup.sh
# The hash is in /etc/shadow now; keep no second copy.
rm -f "$MNT/opt/sdr-box/media/image.env" "$MNT/opt/sdr-box/media/authorized_keys" \
  "$MNT/opt/sdr-box/media/first-boot-credentials.sh" "$MNT/opt/sdr-box/media/sdr-image-credentials.service" \
  "$MNT/opt/sdr-box/media/sdr-box-pi-firmware.conf"

say "Writing the cloud-init files to the boot partition"
render_cloud_init "$MNT/boot/firmware"

if [[ $PACKAGES == 1 ]]; then
  say "Checking the installed software"
  chroot "$MNT" sdrbox --version
  chroot "$MNT" SoapySDRUtil --info | grep -iE 'module|version' | head -n 20 || true
  [[ $ADSB == 0 ]] || chroot "$MNT" /usr/local/bin/readsb --version 2>&1 | head -n1 || true
  [[ $KIOSK == 0 ]] || chroot "$MNT" /usr/lib/sdr-box/kiosk/sdr-kiosk --status || true
fi
df -h "$MNT" | tail -n1

# Free blocks back to zeros, so the image compresses well.
have fstrim && fstrim "$MNT" 2>/dev/null || true
cleanup
trap - EXIT

if [[ $COMPRESS == 1 ]]; then
  say "Compressing (xz)"
  xz -T0 -6 "$OUT"
  OUT="$OUT.xz"
fi
(cd "$OUT_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
if [[ -n "$GENERATED_PASSWORD" ]]; then
  umask 077
  printf 'user: %s\npassword: %s\n(you must change it at first login)\n' "$USERNAME" "$GENERATED_PASSWORD" > "${OUT%.xz}.credentials.txt"
fi

echo
say "Done: $OUT"
say "Checksum: $OUT.sha256"
[[ -n "$GENERATED_PASSWORD" ]] && say "Login: $USERNAME / $GENERATED_PASSWORD (also in $(basename "${OUT%.xz}").credentials.txt; expires at first login)"
say "Write it to a microSD card (8 GB or more): see image/README.md. Then: ssh $USERNAME@$HOSTNAME_.local"
