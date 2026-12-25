#!/usr/bin/env bash
# Build a USB installer image that sets up the SDR box by itself.
#
#   image/build-iso.sh <debian|ubuntu> --erase-disk-ok [options]
#   image/build-iso.sh <debian|ubuntu> --render-only DIR      (configs only, for CI)
#
# Downloads the pinned upstream installer ISO (checksum verified), adds the
# unattended config (Debian preseed or Ubuntu autoinstall), our .debs, the
# repository source and a boot entry, and writes a hybrid BIOS + UEFI ISO that
# can be written to a USB stick with dd. See image/README.md.
#
# THE RESULTING STICK ERASES THE DISK OF THE PC IT INSTALLS ON. Building needs
# --erase-disk-ok. By default the installer asks before writing to the disk.
# --no-confirm pre-answers the disk confirmation questions.
#
# Options:
#   --erase-disk-ok        required to build an ISO: you understand what it does
#   --no-confirm           zero-touch: no question at boot (asks you to type
#                          "erase" now; non-interactive: SDRBOX_IMAGE_NO_CONFIRM=erase)
#   --debs DIR             .deb files to put on the image (default: dist/ if it has any)
#   --build-debs           run scripts/build-debs.sh first, if it exists
#   --iso FILE             use this upstream ISO instead of downloading (still verified)
#   --out DIR              output directory (default: dist/image)
#   --cache DIR            download cache (default: ~/.cache/sdr-box-iso)
#   --hostname NAME        default: sdrbox
#   --user NAME            default: sdr
#   --password-hash HASH   crypt(3) hash (openssl passwd -6); default: generate a
#                          random password, print it, expire it at first login
#   --ssh-key FILE         public key for the user (repeatable)
#   --timezone TZ          default: Etc/UTC
#   --keymap XKB           default: us (e.g. ch for Swiss German)
#   --country CC           default: CH (Debian installer country)
#   --render-only DIR      write the rendered config files to DIR and stop
#   -h, --help
set -euo pipefail

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

# ------------------------------------------------------------------ pinned ISOs
# Ubuntu: checksum from https://releases.ubuntu.com/26.04/SHA256SUMS.
UBUNTU_VERSION="26.04.1"
UBUNTU_ISO="ubuntu-${UBUNTU_VERSION}-live-server-amd64.iso"
UBUNTU_SHA256="cc8a95cde20f6ced61a322420de00f10cc3c90ced545daa46cb9c1a117f1d927"
UBUNTU_URLS=(
  "https://releases.ubuntu.com/26.04/${UBUNTU_ISO}"
  "https://old-releases.ubuntu.com/releases/26.04/${UBUNTU_ISO}"
)

# Debian: the ISO is checked against SHA256SUMS, whose signature is checked
# against the Debian CD signing key (fingerprint from
# https://www.debian.org/CD/verify). Set DEBIAN_SHA256 to also pin the hash.
DEBIAN_VERSION="13.2.0"
DEBIAN_ISO="debian-${DEBIAN_VERSION}-amd64-netinst.iso"
DEBIAN_SHA256="${SDRBOX_DEBIAN_SHA256:-}"
DEBIAN_CD_KEY_FPR="DF9B9C49EAA9298432589D76DA87E80D6294BE9B"
DEBIAN_BASES=(
  "https://cdimage.debian.org/debian-cd/${DEBIAN_VERSION}/amd64/iso-cd"
  "https://cdimage.debian.org/cdimage/archive/${DEBIAN_VERSION}/amd64/iso-cd"
)

BOOT_LABEL="SDR box: automatic install (ERASES DISK)"

# ------------------------------------------------------------------ helpers
say()  { printf '==> %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*" >&2; }
die()  { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
usage() { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; }

# ------------------------------------------------------------------ arguments
DISTRO="${1:-}"
case "$DISTRO" in
  debian|ubuntu) shift ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

ERASE_OK=0; NO_CONFIRM=0; DEBS_DIR=""; BUILD_DEBS=0; LOCAL_ISO=""
OUT_DIR="$REPO/dist/image"; CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/sdr-box-iso"
HOSTNAME_="sdrbox"; USERNAME="sdr"; PASSWORD_HASH=""; SSH_KEY_FILES=()
TIMEZONE="Etc/UTC"; KEYMAP="us"; COUNTRY="CH"; RENDER_ONLY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --erase-disk-ok) ERASE_OK=1 ;;
    --no-confirm) NO_CONFIRM=1 ;;
    --debs) DEBS_DIR="${2:?}"; shift ;;
    --build-debs) BUILD_DEBS=1 ;;
    --iso) LOCAL_ISO="${2:?}"; shift ;;
    --out) OUT_DIR="${2:?}"; shift ;;
    --cache) CACHE="${2:?}"; shift ;;
    --hostname) HOSTNAME_="${2:?}"; shift ;;
    --user) USERNAME="${2:?}"; shift ;;
    --password-hash) PASSWORD_HASH="${2:?}"; shift ;;
    --ssh-key) SSH_KEY_FILES+=("${2:?}"); shift ;;
    --timezone) TIMEZONE="${2:?}"; shift ;;
    --keymap) KEYMAP="${2:?}"; shift ;;
    --country) COUNTRY="${2:?}"; shift ;;
    --render-only) RENDER_ONLY="${2:?}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1 (see --help)" ;;
  esac
  shift
done

# Values end up in installer configs and boot menus: keep them boring.
[[ "$HOSTNAME_" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Bad --hostname: $HOSTNAME_"
[[ "$USERNAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "Bad --user: $USERNAME"
[[ "$TIMEZONE" =~ ^[A-Za-z0-9_+/-]+$ ]] || die "Bad --timezone: $TIMEZONE"
[[ "$KEYMAP" =~ ^[a-z]{2,8}$ ]] || die "Bad --keymap: $KEYMAP"
[[ "$COUNTRY" =~ ^[A-Z]{2}$ ]] || die "Bad --country: $COUNTRY"
[[ -z "$PASSWORD_HASH" || "$PASSWORD_HASH" =~ ^[A-Za-z0-9./\$=,-]+$ ]] || die "Bad --password-hash (expected crypt(3) output)"

SSH_KEYS=()
for f in "${SSH_KEY_FILES[@]}"; do
  [[ -r "$f" ]] || die "Cannot read --ssh-key $f"
  while IFS= read -r line; do
    [[ -z "$line" || "$line" == \#* ]] && continue
    [[ "$line" =~ ^(ssh-|ecdsa-|sk-)[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ [^\"\\]*)?$ ]] || die "Not a public key line in $f"
    SSH_KEYS+=("$line")
  done < "$f"
done

# ------------------------------------------------------------------ rendering
# render <template> <outfile>: replace @NAME@ placeholders; fail on leftovers.
render() {
  local tpl out
  # bash 5.2+ would expand '&' in a replacement to the matched text (an SSH
  # key comment may contain one); take replacements literally.
  shopt -u patsub_replacement 2>/dev/null || true
  tpl="$(cat "$1")"
  out="${tpl//@HOSTNAME@/$HOSTNAME_}"
  out="${out//@USERNAME@/$USERNAME}"
  out="${out//@PASSWORD_HASH@/$PASSWORD_HASH}"
  out="${out//@TIMEZONE@/$TIMEZONE}"
  out="${out//@KEYMAP@/$KEYMAP}"
  out="${out//@COUNTRY@/$COUNTRY}"
  out="${out//@PARTMAN_CONFIRM@/$PARTMAN_CONFIRM}"
  out="${out//@SSH_KEYS_YAML@/$SSH_KEYS_YAML}"
  if grep -qE '@[A-Z_]+@' <<<"$out"; then die "Unrendered placeholder in $1"; fi
  printf '%s\n' "$out" > "$2"
}

prepare_values() {
  if [[ $NO_CONFIRM == 1 ]]; then
    PARTMAN_CONFIRM='d-i partman-lvm/device_remove_lvm boolean true
d-i partman-md/device_remove_md boolean true
d-i partman-lvm/confirm boolean true
d-i partman-lvm/confirm_nooverwrite boolean true
d-i partman-partitioning/confirm_write_new_label boolean true
d-i partman/confirm boolean true
d-i partman/confirm_nooverwrite boolean true'
  else
    PARTMAN_CONFIRM='# Keep all partitioning confirmations interactive.'
  fi
  local k
  SSH_KEYS_YAML="["
  for k in "${SSH_KEYS[@]}"; do SSH_KEYS_YAML+="\"$k\", "; done
  SSH_KEYS_YAML="${SSH_KEYS_YAML%, }]"
}

if [[ -n "$RENDER_ONLY" ]]; then
  # Configs only. A locked placeholder hash unless one was given.
  [[ -n "$PASSWORD_HASH" ]] || PASSWORD_HASH='!'
  prepare_values
  mkdir -p "$RENDER_ONLY"
  case "$DISTRO" in
    debian) render "$HERE/debian/preseed.cfg.in" "$RENDER_ONLY/preseed.cfg" ;;
    ubuntu) render "$HERE/ubuntu/autoinstall.yaml.in" "$RENDER_ONLY/autoinstall.yaml" ;;
  esac
  say "Rendered $DISTRO config into $RENDER_ONLY"
  exit 0
fi

# ------------------------------------------------------------------ guard rails
if [[ $ERASE_OK != 1 ]]; then
  cat >&2 <<EOF
[FAIL] Refusing to build without --erase-disk-ok.

The stick this builds INSTALLS $DISTRO AND ERASES THE WHOLE DISK of the PC it
boots on, if you pick the "$BOOT_LABEL" entry.
Re-run with --erase-disk-ok once you have read image/README.md.
EOF
  exit 2
fi
if [[ $NO_CONFIRM == 1 ]]; then
  if [[ -t 0 ]]; then
    printf 'A --no-confirm stick wipes a disk with NO question asked at boot.\n'
    read -r -p 'Type "erase" to build it: ' reply
    [[ "$reply" == erase ]] || die "Not confirmed."
  else
    [[ "${SDRBOX_IMAGE_NO_CONFIRM:-}" == erase ]] || die "--no-confirm needs SDRBOX_IMAGE_NO_CONFIRM=erase when not run from a terminal."
  fi
fi

for t in xorriso curl sha256sum md5sum; do have "$t" || die "Missing $t (apt install xorriso curl coreutils)"; done
[[ $DISTRO != debian || -n "$LOCAL_ISO" && -n "$DEBIAN_SHA256" ]] || have gpg || die "Missing gpg (needed to verify the Debian checksums)"

# ------------------------------------------------------------------ password
EXPIRE_PASSWORD=0; GENERATED_PASSWORD=""
if [[ -z "$PASSWORD_HASH" ]]; then
  have openssl || die "Missing openssl (or pass --password-hash)"
  GENERATED_PASSWORD="$(openssl rand -base64 12 | tr -d '/+=' | cut -c1-14)"
  PASSWORD_HASH="$(printf '%s' "$GENERATED_PASSWORD" | openssl passwd -6 -stdin)"
  EXPIRE_PASSWORD=1
fi
prepare_values

# ------------------------------------------------------------------ upstream ISO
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

verify_sha() { # verify_sha <file> <sha256>
  printf '%s  %s\n' "$2" "$1" | sha256sum --check --status || die "Checksum mismatch for $1 (expected $2)"
  say "sha256 OK: $(basename "$1")"
}

debian_signed_sha() { # print the sha256 of $DEBIAN_ISO from the signed SHA256SUMS
  local gh base; gh="$(mktemp -d)"
  for base in "${DEBIAN_BASES[@]}"; do
    if curl -fsSL --retry 3 -o "$gh/SHA256SUMS" "$base/SHA256SUMS" && curl -fsSL --retry 3 -o "$gh/SHA256SUMS.sign" "$base/SHA256SUMS.sign"; then
      break
    fi
  done
  [[ -s "$gh/SHA256SUMS.sign" ]] || die "Could not download Debian SHA256SUMS and its signature"
  GNUPGHOME="$gh" gpg --batch --quiet --keyserver hkps://keyring.debian.org --recv-keys "$DEBIAN_CD_KEY_FPR" >&2 \
    || GNUPGHOME="$gh" gpg --batch --quiet --keyserver hkps://keyserver.ubuntu.com --recv-keys "$DEBIAN_CD_KEY_FPR" >&2 \
    || die "Could not fetch the Debian CD signing key $DEBIAN_CD_KEY_FPR"
  GNUPGHOME="$gh" gpg --batch --status-fd 1 --verify "$gh/SHA256SUMS.sign" "$gh/SHA256SUMS" 2>/dev/null \
    | grep "^\[GNUPG:\] VALIDSIG $DEBIAN_CD_KEY_FPR " >/dev/null || die "Bad signature on Debian SHA256SUMS"
  awk -v f="$DEBIAN_ISO" '$2 == f || $2 == "*"f {print $1}' "$gh/SHA256SUMS"
  rm -rf "$gh"
}

case "$DISTRO" in
  ubuntu) ISO_NAME="$UBUNTU_ISO"; UP_VERSION="$UBUNTU_VERSION"; WANT_SHA="$UBUNTU_SHA256"; URLS=("${UBUNTU_URLS[@]}") ;;
  debian) ISO_NAME="$DEBIAN_ISO"; UP_VERSION="$DEBIAN_VERSION"; WANT_SHA="$DEBIAN_SHA256"; URLS=()
          for b in "${DEBIAN_BASES[@]}"; do URLS+=("$b/$DEBIAN_ISO"); done ;;
esac

# With --iso and a pinned SDRBOX_DEBIAN_SHA256 the pin alone is trusted (offline builds).
if [[ $DISTRO == debian && ( -z "$LOCAL_ISO" || -z "$WANT_SHA" ) ]]; then
  signed="$(debian_signed_sha)"
  [[ -n "$signed" ]] || die "$DEBIAN_ISO is not listed in the signed SHA256SUMS"
  [[ -z "$WANT_SHA" || "$WANT_SHA" == "$signed" ]] || die "Pinned DEBIAN_SHA256 differs from the signed SHA256SUMS"
  WANT_SHA="$signed"
fi

if [[ -n "$LOCAL_ISO" ]]; then
  ISO="$LOCAL_ISO"
else
  ISO="$CACHE/$ISO_NAME"
  [[ -f "$ISO" ]] || fetch "$ISO" "${URLS[@]}" || die "Could not download $ISO_NAME"
fi
verify_sha "$ISO" "$WANT_SHA"

# ------------------------------------------------------------------ payload
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
P="$STAGE/sdrbox"; mkdir -p "$P/debs" "$P/src"

if [[ $BUILD_DEBS == 1 ]]; then
  if [[ -x "$REPO/scripts/build-debs.sh" ]]; then
    say "Building .debs with scripts/build-debs.sh"
    "$REPO/scripts/build-debs.sh"
  else
    warn "scripts/build-debs.sh not found; building the image without .debs"
  fi
fi
if [[ -z "$DEBS_DIR" && -d "$REPO/dist" ]]; then DEBS_DIR="$REPO/dist"; fi
shopt -s nullglob
debs=()
[[ -n "$DEBS_DIR" ]] && debs=("$DEBS_DIR"/*.deb)
shopt -u nullglob
if [[ ${#debs[@]} -gt 0 ]]; then
  cp -- "${debs[@]}" "$P/debs/"
  say "Adding ${#debs[@]} .deb(s): $(cd "$P/debs" && ls | tr '\n' ' ')"
else
  warn "No .debs found; the image runs scripts/01-install.sh at first boot instead"
fi

if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  git -C "$REPO" archive --format=tar.gz -o "$P/src/sdr-box-src.tar.gz" HEAD
else
  tar -czf "$P/src/sdr-box-src.tar.gz" -C "$REPO" --exclude=./dist --exclude=./.git .
fi

cp "$HERE/common/late-command.sh" "$HERE/common/target-setup.sh" "$P/"
printf '%s\n' "${SSH_KEYS[@]}" > "$P/authorized_keys"
cat > "$P/image.env" <<EOF
SDRBOX_IMAGE_USER=$USERNAME
SDRBOX_IMAGE_EXPIRE_PASSWORD=$EXPIRE_PASSWORD
SDRBOX_IMAGE_DISTRO=$DISTRO
SDRBOX_IMAGE_UPSTREAM=$ISO_NAME
EOF

MAPS=(-map "$P" /sdrbox)
CHANGED=()   # ISO paths (without leading /) whose md5sum.txt entry must be refreshed

extract() { xorriso -osirrox on -indev "$ISO" -extract "$1" "$2" >/dev/null 2>&1; }
iso_has() { xorriso -indev "$ISO" -find "$1" -maxdepth 0 >/dev/null 2>&1; }

# add_grub_entry <grub.cfg> <linux line> <initrd line> <timeout or "">
add_grub_entry() {
  local cfg=$1 linux=$2 initrd=$3 timeout=$4 entry
  entry="menuentry \"$BOOT_LABEL\" {
	set gfxpayload=keep
	$linux
	$initrd
}
"
  awk -v e="$entry" 'BEGIN{done=0} !done && /^menuentry/ {printf "%s\n", e; done=1} {print}' "$cfg" > "$cfg.new"
  grep -vE '^\s*set (default|timeout)=' "$cfg.new" > "$cfg"
  rm "$cfg.new"
  { echo "set default=0"; echo "set timeout=${timeout:--1}"; cat "$cfg"; } > "$cfg.new"
  mv "$cfg.new" "$cfg"
}

TIMEOUT=""; [[ $NO_CONFIRM == 1 ]] && TIMEOUT=5
mkdir -p "$STAGE/boot/grub"
extract /boot/grub/grub.cfg "$STAGE/boot/grub/grub.cfg" || die "No /boot/grub/grub.cfg on $ISO_NAME"
chmod u+w "$STAGE/boot/grub/grub.cfg"

case "$DISTRO" in
  ubuntu)
    render "$HERE/ubuntu/autoinstall.yaml.in" "$STAGE/autoinstall.yaml"
    MAPS+=(-map "$STAGE/autoinstall.yaml" /autoinstall.yaml)
    kernel="$(awk '$1=="linux"{print $2; exit}' "$STAGE/boot/grub/grub.cfg")"
    initrd="$(awk '$1=="initrd"{print $2; exit}' "$STAGE/boot/grub/grub.cfg")"
    [[ -n "$kernel" && -n "$initrd" ]] || die "Could not find the kernel in the Ubuntu grub.cfg"
    # "autoinstall" skips Subiquity's "Continue with autoinstall?" question.
    args=""; [[ $NO_CONFIRM == 1 ]] && args="autoinstall"
    add_grub_entry "$STAGE/boot/grub/grub.cfg" "linux $kernel $args ---" "initrd $initrd" "$TIMEOUT"
    MAPS+=(-map "$STAGE/boot/grub/grub.cfg" /boot/grub/grub.cfg)
    CHANGED+=(boot/grub/grub.cfg)
    ;;
  debian)
    render "$HERE/debian/preseed.cfg.in" "$P/preseed.cfg"
    args="auto=true priority=critical preseed/file=/cdrom/sdrbox/preseed.cfg locale=en_US.UTF-8 keyboard-configuration/xkb-keymap=$KEYMAP hostname=$HOSTNAME_ domain=local"
    # UEFI: GRUB
    add_grub_entry "$STAGE/boot/grub/grub.cfg" "linux /install.amd/vmlinuz $args --- quiet" "initrd /install.amd/initrd.gz" "$TIMEOUT"
    MAPS+=(-map "$STAGE/boot/grub/grub.cfg" /boot/grub/grub.cfg)
    CHANGED+=(boot/grub/grub.cfg)
    # BIOS: isolinux, if this release still has it
    if iso_has /isolinux/menu.cfg; then
      mkdir -p "$STAGE/isolinux"
      for f in isolinux.cfg menu.cfg gtk.cfg txt.cfg; do
        if extract "/isolinux/$f" "$STAGE/isolinux/$f"; then chmod u+w "$STAGE/isolinux/$f"; fi
      done
      # vesamenu (isolinux.cfg "default vesamenu.c32") boots the "menu default"
      # entry when the timeout runs out.
      cat > "$STAGE/isolinux/sdrbox.cfg" <<EOF
label sdrbox
	menu label ^$BOOT_LABEL
	menu default
	kernel /install.amd/vmlinuz
	append $args initrd=/install.amd/initrd.gz --- quiet
EOF
      awk 'BEGIN{done=0} !done && /^include / && !/stdmenu/ {print "include sdrbox.cfg"; done=1} {print}' \
        "$STAGE/isolinux/menu.cfg" > "$STAGE/isolinux/menu.cfg.new" && mv "$STAGE/isolinux/menu.cfg.new" "$STAGE/isolinux/menu.cfg"
      for f in gtk.cfg txt.cfg; do
        # Ours is the highlighted entry and the timeout target, not "Graphical install".
        [[ -f "$STAGE/isolinux/$f" ]] && sed -i -E '/^\s*(menu default|default )/d' "$STAGE/isolinux/$f"
      done
      if [[ -f "$STAGE/isolinux/isolinux.cfg" ]]; then
        sed -i -E '/^[[:space:]]*(timeout|totaltimeout)[[:space:]]/Id' "$STAGE/isolinux/isolinux.cfg"
        printf '\ntimeout %s\n' "$(( ${TIMEOUT:-0} * 10 ))" >> "$STAGE/isolinux/isolinux.cfg"
      fi
      for f in "$STAGE"/isolinux/*.cfg; do
        MAPS+=(-map "$f" "/isolinux/$(basename "$f")"); CHANGED+=("isolinux/$(basename "$f")")
      done
    else
      warn "No isolinux on this ISO: the boot entry is added for UEFI only"
    fi
    ;;
esac

# Keep md5sum.txt honest for the files we replaced, so the media check passes.
if extract /md5sum.txt "$STAGE/md5sum.txt"; then
  chmod u+w "$STAGE/md5sum.txt"
  for rel in "${CHANGED[@]}"; do
    src="$STAGE/$rel"; [[ -f "$src" ]] || continue
    sum="$(md5sum "$src" | cut -d' ' -f1)"
    awk -v p="./$rel" -v s="$sum" '$2==p {print s"  "p; next} {print}' "$STAGE/md5sum.txt" > "$STAGE/md5sum.new"
    mv "$STAGE/md5sum.new" "$STAGE/md5sum.txt"
  done
  MAPS+=(-map "$STAGE/md5sum.txt" /md5sum.txt)
fi

# ------------------------------------------------------------------ write ISO
REPO_VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$REPO/sdrbox/pyproject.toml" | head -n1)"
SUFFIX=""; [[ $NO_CONFIRM == 1 ]] && SUFFIX="-noconfirm"
OUT="$OUT_DIR/sdr-box-${REPO_VERSION:-dev}-${DISTRO}-${UP_VERSION}-amd64${SUFFIX}.iso"
rm -f "$OUT"
say "Writing $OUT"
# "-boot_image any replay" keeps the upstream El Torito (BIOS) and EFI boot
# setup and the hybrid MBR/GPT, so the result boots from USB on both.
xorriso -indev "$ISO" -outdev "$OUT" "${MAPS[@]}" -boot_image any replay
(cd "$OUT_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

if [[ -n "$GENERATED_PASSWORD" ]]; then
  umask 077
  printf 'user: %s\npassword: %s\n(you must change it at first login)\n' "$USERNAME" "$GENERATED_PASSWORD" > "$OUT.credentials.txt"
fi

echo
say "Done: $OUT"
say "Checksum: $OUT.sha256"
[[ -n "$GENERATED_PASSWORD" ]] && say "Login: $USERNAME / $GENERATED_PASSWORD (also in $(basename "$OUT").credentials.txt; expires at first login)"
say "Write it to a stick: see image/README.md. Boot entry: \"$BOOT_LABEL\""
