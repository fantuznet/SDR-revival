#!/bin/bash
# sdrbox-live: tools of the SDR box live USB image (image/build-live.sh).
#
#   sdrbox-live status                  what is running from where
#   sudo sdrbox-live persistence [--yes] [--device DISK]
#                                       add a "persistence" partition in the free
#                                       space behind the image on the stick
#   sudo sdrbox-live install [--disk DISK] [--yes-erase] [options]
#                                       install the live system to a disk
#   sudo sdrbox-live credentials        apply sdrbox-credentials.txt (at boot)
#   sdrbox-live selftest                CI boot checks (sdrbox.selftest=<step>)
#
# install options:
#   --disk DISK           target disk, e.g. /dev/nvme0n1 (asked when missing)
#   --yes-erase           do not ask before erasing DISK (needs --disk)
#   --hostname NAME       default: the live hostname (sdrbox)
#   --password-file FILE  password for the user, first line of FILE (else from
#                         sdrbox-credentials.txt, else asked, else random)
#   --ssh-key FILE        public key(s) for the user (repeatable)
#   --serial-console      also log in on the first serial port (headless PCs)
#   --no-reboot           stop when done instead of offering a reboot
#
# Nothing here transmits.
set -euo pipefail

MEDIUM=/run/live/medium
LIVE_ROOT=/run/live/rootfs/filesystem.squashfs
DEBS=/var/lib/sdr-box-live/debs
CRED_NAME=sdrbox-credentials.txt
CFG_LABEL=SDRBOXCFG
PERSIST_LABEL=persistence
TARGET=/mnt/sdrbox-target

say()  { printf '==> %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*" >&2; }
die()  { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; }
need_root() { [[ $EUID -eq 0 ]] || die "Run it with sudo: sudo sdrbox-live $*"; }

live_user() {
  local u
  u="$(getent passwd 1000 | cut -d: -f1)"
  echo "${u:-sdr}"
}

# The disk the live system booted from ("" when copied to RAM or unknown).
medium_disk() {
  local src pk
  src="$(findmnt -no SOURCE "$MEDIUM" 2>/dev/null | head -n1 || true)"
  [[ -b "$src" ]] || { echo ""; return 0; }
  pk="$(lsblk -no PKNAME "$src" 2>/dev/null | head -n1 || true)"
  if [[ -n "$pk" ]]; then echo "/dev/$pk"; else echo "$src"; fi
}

# partdev <disk> <n>: /dev/sda + 3 -> /dev/sda3, /dev/nvme0n1 + 3 -> /dev/nvme0n1p3
partdev() { if [[ "$1" =~ [0-9]$ ]]; then echo "${1}p$2"; else echo "$1$2"; fi; }

wait_for() {  # wait_for <block device>
  for _ in $(seq 1 50); do [[ -b "$1" ]] && return 0; udevadm settle 2>/dev/null || true; sleep 0.2; done
  die "$1 did not appear"
}

# ------------------------------------------------------------------ credentials
CRED_PASSWORD=""; CRED_KEYS=()
read_credentials() {  # fills CRED_PASSWORD and CRED_KEYS from the SDRBOXCFG partition
  local dev mnt line
  udevadm settle --timeout=10 2>/dev/null || true
  dev="$(blkid -L "$CFG_LABEL" 2>/dev/null || true)"
  [[ -n "$dev" ]] || return 0
  mnt="$(mktemp -d)"
  if mount -o ro "$dev" "$mnt" 2>/dev/null; then
    if [[ -f "$mnt/$CRED_NAME" ]]; then
      while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        case "$line" in
          password=?*) CRED_PASSWORD="${line#password=}" ;;
          ssh_key=?*) CRED_KEYS+=("${line#ssh_key=}") ;;
        esac
      done < "$mnt/$CRED_NAME"
    fi
    umount "$mnt"
  fi
  rmdir "$mnt"
}

valid_key() { [[ "$1" =~ ^(ssh-|ecdsa-|sk-)[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ .*)?$ ]]; }

# apply_keys <root> <user> <key>...: authorized_keys; SSH keys-only when any
apply_keys() {
  local root=$1 user=$2 home k n=0; shift 2
  [[ $# -gt 0 ]] || return 0
  home="$root$(chroot "$root" getent passwd "$user" | cut -d: -f6)"
  install -d -m 0700 "$home/.ssh"
  touch "$home/.ssh/authorized_keys"
  for k in "$@"; do
    if valid_key "$k"; then
      grep -qxF "$k" "$home/.ssh/authorized_keys" || printf '%s\n' "$k" >> "$home/.ssh/authorized_keys"
      n=$((n + 1))
    else
      warn "skipped a line that is not an SSH public key"
    fi
  done
  chmod 0600 "$home/.ssh/authorized_keys"
  chroot "$root" chown -R "$user:$user" "$(chroot "$root" getent passwd "$user" | cut -d: -f6)/.ssh"
  if [[ $n -gt 0 ]]; then
    install -d "$root/etc/ssh/sshd_config.d"
    printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > "$root/etc/ssh/sshd_config.d/10-sdr-box.conf"
  fi
}

cmd_credentials() {
  need_root credentials
  local user; user="$(live_user)"
  read_credentials
  apply_keys / "$user" "${CRED_KEYS[@]}"
  [[ ${#CRED_KEYS[@]} -gt 0 ]] && say "SSH keys installed for $user; SSH takes keys only"
  if [[ -n "$CRED_PASSWORD" ]]; then
    printf '%s:%s\n' "$user" "$CRED_PASSWORD" | chpasswd
    say "password set for $user from $CRED_NAME"
  fi
  CRED_PASSWORD=""
  return 0
}

# ------------------------------------------------------------------ status
cmd_status() {
  local disk
  disk="$(medium_disk)"
  cat /etc/sdr-box-live-release 2>/dev/null || echo "SDR box live"
  echo "booted from:   ${disk:-RAM or unknown}"
  if findmnt -rn -o TARGET | grep -q '^/run/live/persistence/'; then
    echo "persistence:   on ($(findmnt -rn -o SOURCE,TARGET | awk '$2 ~ "^/run/live/persistence/" {print $1; exit}'))"
  elif [[ -n "$disk" ]] && lsblk -rno LABEL "$disk" 2>/dev/null | grep -qx "$PERSIST_LABEL"; then
    echo "persistence:   partition present; boot \"Try with persistence\" to use it"
  else
    echo "persistence:   off (sudo sdrbox-live persistence)"
  fi
  echo "dashboard:     http://$(hostname -I 2>/dev/null | awk '{print $1}'):8080"
  systemctl is-active --quiet sdrbox.service && echo "sdrbox:        running" \
    || echo "sdrbox:        waiting for radios (sdrbox-firstboot runs 'sdrbox setup' at boot)"
}

# ------------------------------------------------------------------ persistence
cmd_persistence() {
  need_root persistence
  local yes=0 disk="" pttype free_start free_sectors before after n dev mnt
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --yes) yes=1 ;;
      --device) disk="${2:?}"; shift ;;
      *) die "Unknown option: $1" ;;
    esac
    shift
  done
  [[ -n "$disk" ]] || disk="$(medium_disk)"
  [[ -b "$disk" ]] || die "Cannot tell which stick this is (booted with toram?). Name it: --device /dev/sdX"
  [[ "$(lsblk -dno TYPE "$disk")" == disk ]] || die "$disk is not a whole disk"
  pttype="$(blkid -p -o value -s PTTYPE "$disk" 2>/dev/null || true)"
  [[ "$pttype" == dos ]] || die "$disk has no MBR partition table (got '${pttype:-none}'): is it the SDR box live stick?"
  if lsblk -rno LABEL "$disk" | grep -qx "$PERSIST_LABEL"; then
    say "$disk already has a persistence partition. Reboot and pick \"Try with persistence\"."
    return 0
  fi
  # The largest free region on the disk (sfdisk -F prints start, end, sectors).
  read -r free_start free_sectors < <(sfdisk -F "$disk" 2>/dev/null | awk '$1 ~ /^[0-9]+$/ {print $1, $3}' | sort -k2 -n | tail -n1) || true
  [[ -n "${free_sectors:-}" ]] || die "No free space on $disk behind the image (use a stick of 8 GB or more)"
  (( free_sectors * 512 >= 1024 * 1024 * 1024 )) || die "Only $(( free_sectors / 2048 )) MiB free on $disk; persistence needs 1 GiB or more"
  n=$(sfdisk -d "$disk" | grep -c '^/dev/' || true)
  (( n < 4 )) || die "$disk already has 4 partitions (MBR limit)"

  echo "Stick:  $disk ($(lsblk -dno SIZE,MODEL "$disk" | xargs))"
  echo "Adds a partition of $(( free_sectors / 2048 )) MiB labelled '$PERSIST_LABEL' in the free space"
  echo "behind the image. The image itself and other partitions are not touched."
  if [[ $yes != 1 ]]; then
    read -r -p "Go ahead? [y/N] " reply
    [[ "$reply" =~ ^[yY] ]] || die "Nothing changed."
  fi
  before="$(sfdisk -d "$disk" | grep -c '^/dev/' || true)"
  # The image is mounted from this disk: write the table without asking the
  # kernel to re-read it, then add only the new partition.
  echo "start=$free_start, type=83" | sfdisk --append --no-reread --no-tell-kernel --force -q "$disk" >/dev/null
  after="$(sfdisk -d "$disk" | grep -c '^/dev/' || true)"
  (( after == before + 1 )) || die "sfdisk did not add a partition"
  dev="$(sfdisk -d "$disk" | sed -nE "s|^(/dev/[^ ]+) *: *start= *$free_start,.*|\1|p" | head -n1)"
  [[ -n "$dev" ]] || die "Cannot find the new partition in the table of $disk"
  n="${dev##*[!0-9]}"
  partx -a --nr "$n" "$disk" 2>/dev/null || partx -u "$disk" 2>/dev/null || true
  wait_for "$dev"
  mkfs.ext4 -F -q -L "$PERSIST_LABEL" "$dev"
  mnt="$(mktemp -d)"
  mount "$dev" "$mnt"
  echo "/ union" > "$mnt/persistence.conf"
  umount "$mnt"; rmdir "$mnt"
  sync
  say "Persistence ready on $dev. Reboot and pick \"Try with persistence\" in the boot menu."
}

# ------------------------------------------------------------------ install
cmd_install() {
  need_root install
  local disk="" yes=0 hostname_ password_file="" serial=0 reboot=1 from_menu=0 keys=() f line
  hostname_="$(cat /etc/hostname 2>/dev/null || echo sdrbox)"
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --disk) disk="${2:?}"; shift ;;
      --yes-erase) yes=1 ;;
      --hostname) hostname_="${2:?}"; shift ;;
      --password-file) password_file="${2:?}"; shift ;;
      --ssh-key) f="${2:?}"; shift
        [[ -r "$f" ]] || die "Cannot read $f"
        while IFS= read -r line; do [[ -n "$line" && "$line" != \#* ]] && keys+=("$line"); done < "$f" ;;
      --serial-console) serial=1 ;;
      --no-reboot) reboot=0 ;;
      --from-boot-menu) from_menu=1 ;;
      -h|--help) usage; return 0 ;;
      *) die "Unknown option: $1 (see sdrbox-live --help)" ;;
    esac
    shift
  done
  [[ "$hostname_" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Bad --hostname: $hostname_"
  [[ $yes == 0 || -n "$disk" ]] || die "--yes-erase needs --disk"
  if [[ $from_menu == 1 ]]; then
    clear 2>/dev/null || true
    echo "SDR box installer ($(cat /etc/sdr-box-live-release 2>/dev/null || echo live))"
    echo
  fi
  if ! install_main "$disk" "$yes" "$hostname_" "$password_file" "$serial" "${keys[@]}"; then
    [[ $from_menu == 1 ]] || return 1
    echo; echo "The install did not finish. Log in on another console (Alt+F2) to look around,"
    read -r -p "or press Enter to power off. " _ || true
    systemctl poweroff
    return 1
  fi
  if [[ $reboot == 1 && -t 0 ]]; then
    echo
    read -r -p "Remove the stick, then press Enter to reboot into the installed system. " _ || true
    systemctl reboot
  fi
}

install_main() {
  local disk=$1 yes=$2 hostname_=$3 password_file=$4 serial=$5; shift 5
  local keys=("$@") medium efi=0 user distro_id generated="" password="" reply
  local p_esp p_root uuid_root uuid_esp src kernel_cmdline=""
  user="$(live_user)"
  medium="$(medium_disk)"
  [[ -d /sys/firmware/efi ]] && efi=1
  # shellcheck source=/dev/null
  distro_id="$(. /etc/os-release; echo "${ID:-debian}")"
  src="$LIVE_ROOT"
  [[ -d "$src/etc" ]] || die "Cannot find the live root filesystem at $src"

  # 1. Which disk.
  if [[ -z "$disk" ]]; then
    echo "Disks in this PC (the stick you booted from is not offered):"
    lsblk -dpno NAME,SIZE,MODEL,TRAN -e 7,11 | grep -v "^${medium:-none} " || true
    echo
    read -r -p "Install to which disk (e.g. /dev/sda, /dev/nvme0n1)? " disk
  fi
  [[ -b "$disk" ]] || die "$disk is not a block device"
  [[ "$(lsblk -dno TYPE "$disk")" == disk ]] || die "$disk is not a whole disk"
  [[ "$disk" != "$medium" ]] || die "$disk is the stick this system runs from"
  if lsblk -rno MOUNTPOINT "$disk" | grep -q .; then die "Something on $disk is mounted; unmount it first"; fi
  echo
  echo "Target: $disk ($(lsblk -dno SIZE,MODEL "$disk" | xargs))"
  lsblk -o NAME,SIZE,FSTYPE,LABEL "$disk" | sed 's/^/  /'
  echo
  echo "EVERYTHING ON $disk WILL BE ERASED: partitions, other systems, data."
  if [[ $yes != 1 ]]; then
    read -r -p "Type the disk name ($disk) to erase it and install: " reply
    [[ "$reply" == "$disk" ]] || die "Not confirmed; nothing was changed."
  fi

  # 2. Login for the installed system.
  read_credentials
  keys+=("${CRED_KEYS[@]}")
  if [[ -n "$password_file" ]]; then
    IFS= read -r password < "$password_file" || true
  elif [[ -n "$CRED_PASSWORD" ]]; then
    password="$CRED_PASSWORD"; say "password for $user from $CRED_NAME"
  elif [[ -t 0 && $yes != 1 ]]; then
    local again
    while :; do
      read -r -s -p "Password for $user on the installed system (empty: none): " password; echo
      [[ -z "$password" ]] && break
      read -r -s -p "Again: " again; echo
      [[ "$password" == "$again" ]] && break
      echo "They differ; try again."
    done
  fi
  CRED_PASSWORD=""
  if [[ -z "$password" && ${#keys[@]} -eq 0 ]]; then
    generated="$(head -c 12 /dev/urandom | base64 | tr -d '/+=' | cut -c1-12)"
    password="$generated"
  fi

  # 3. Partitions: BIOS boot (GRUB on BIOS PCs), EFI system partition, root.
  say "Partitioning $disk"
  wipefs -a -q "$disk"
  sfdisk -q --wipe always "$disk" >/dev/null <<EOF
label: gpt
size=1MiB, type=21686148-6449-6E6F-744E-656564454649, name="bios"
size=512MiB, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="EFI"
type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name="sdrbox-root"
EOF
  partx -u "$disk" 2>/dev/null || true
  udevadm settle 2>/dev/null || true
  p_esp="$(partdev "$disk" 2)"; p_root="$(partdev "$disk" 3)"
  wait_for "$p_esp"; wait_for "$p_root"
  mkfs.vfat -F 32 -n EFI "$p_esp" >/dev/null
  mkfs.ext4 -F -q -L sdrbox-root "$p_root"
  uuid_root="$(blkid -s UUID -o value "$p_root")"; uuid_esp="$(blkid -s UUID -o value "$p_esp")"

  # 4. Copy the system as shipped on the stick (not the live session's changes).
  say "Copying the system (a few minutes)"
  mkdir -p "$TARGET"
  mount "$p_root" "$TARGET"
  trap 'umount -R "$TARGET" 2>/dev/null || true' EXIT
  rsync -aHAX --info=progress2 --exclude='/proc/*' --exclude='/sys/*' --exclude='/dev/*' \
    --exclude='/run/*' --exclude='/tmp/*' --exclude='/mnt/*' "$src/" "$TARGET/"
  mkdir -p "$TARGET/boot/efi"
  mount "$p_esp" "$TARGET/boot/efi"
  for d in dev dev/pts proc sys run; do mount --bind "/$d" "$TARGET/$d"; done
  if [[ $efi == 1 ]]; then mount -t efivarfs efivarfs "$TARGET/sys/firmware/efi/efivars" 2>/dev/null || true; fi

  # 5. From live system to installed system.
  say "Configuring the installed system"
  cat > "$TARGET/etc/fstab" <<EOF
# Written by the SDR box installer (sdrbox-live install)
UUID=$uuid_root  /          ext4  errors=remount-ro  0  1
UUID=$uuid_esp   /boot/efi  vfat  umask=0077         0  1
EOF
  echo "$hostname_" > "$TARGET/etc/hostname"
  sed -i -E "s/^127\.0\.1\.1.*/127.0.1.1\t$hostname_/" "$TARGET/etc/hosts"
  rm -f "$TARGET/etc/sudoers.d/010-sdr-box-live" \
        "$TARGET/etc/lightdm/lightdm.conf.d/50-sdr-box-live.conf" \
        "$TARGET/etc/issue.d/sdr-box-live.issue" "$TARGET/etc/sdr-box-live-release"
  local u
  for u in sdr-live-credentials.service sdr-live-installer.service sdr-live-selftest.service; do
    chroot "$TARGET" systemctl disable "$u" >/dev/null 2>&1 || true
    rm -f "$TARGET/etc/systemd/system/$u"
  done
  rm -f "$TARGET"/home/*/Desktop/sdr-box-live-*.desktop
  chroot "$TARGET" dpkg --purge live-boot live-boot-initramfs-tools >/dev/null 2>&1 || warn "could not remove live-boot"
  : > "$TARGET/etc/machine-id"
  rm -f "$TARGET"/etc/ssh/ssh_host_*

  # Login.
  chroot "$TARGET" passwd -l root >/dev/null
  if [[ -n "$password" ]]; then
    printf '%s:%s\n' "$user" "$password" | chroot "$TARGET" chpasswd
  else
    chroot "$TARGET" passwd -l "$user" >/dev/null
  fi
  apply_keys "$TARGET" "$user" "${keys[@]}"
  if [[ -z "$password" && ${#keys[@]} -gt 0 ]]; then
    # Keys only: nothing to type at sudo (as on the Pi images).
    printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$user" > "$TARGET/etc/sudoers.d/010-sdr-box-nopasswd"
    chmod 0440 "$TARGET/etc/sudoers.d/010-sdr-box-nopasswd"
  fi
  [[ -n "$generated" ]] && chroot "$TARGET" chage -d 0 "$user"
  password=""

  # 6. Boot loader.
  say "Installing GRUB ($([[ $efi == 1 ]] && echo UEFI || echo BIOS))"
  [[ $serial == 1 ]] && kernel_cmdline="console=tty0 console=ttyS0,115200n8"
  cat > "$TARGET/etc/default/grub" <<EOF
# Written by the SDR box installer. Run update-grub after changing it.
GRUB_DEFAULT=0
GRUB_TIMEOUT=3
GRUB_DISTRIBUTOR=\`( . /etc/os-release && echo \${NAME} ) 2>/dev/null || echo Linux\`
GRUB_CMDLINE_LINUX_DEFAULT="quiet"
GRUB_CMDLINE_LINUX="$kernel_cmdline"
EOF
  if [[ $serial == 1 ]]; then
    printf 'GRUB_TERMINAL="console serial"\nGRUB_SERIAL_COMMAND="serial --unit=0 --speed=115200"\n' >> "$TARGET/etc/default/grub"
  fi
  local by_id
  by_id="$(find -L /dev/disk/by-id -samefile "$disk" 2>/dev/null | grep -v -- '-part' | head -n1 || true)"
  printf 'grub-pc grub-pc/install_devices multiselect %s\n' "${by_id:-$disk}" | chroot "$TARGET" debconf-set-selections
  local debset=bios; [[ $efi == 1 ]] && debset=efi
  if compgen -G "$DEBS/$debset/*.deb" >/dev/null; then
    mkdir -p "$TARGET/tmp/sdr-box-debs"
    cp "$DEBS/$debset/"*.deb "$TARGET/tmp/sdr-box-debs/"
    DEBIAN_FRONTEND=noninteractive chroot "$TARGET" sh -c 'dpkg -i /tmp/sdr-box-debs/*.deb' >/dev/null 2>&1 \
      || warn "GRUB packages reported errors; installing GRUB directly"
    rm -rf "$TARGET/tmp/sdr-box-debs"
  fi
  rm -rf "$TARGET/var/lib/sdr-box-live"
  if [[ $efi == 1 ]]; then
    local tgt
    tgt=x86_64-efi; [[ "$(dpkg --print-architecture)" == arm64 ]] && tgt=arm64-efi
    chroot "$TARGET" grub-install --target="$tgt" --efi-directory=/boot/efi --bootloader-id="$distro_id" \
      || chroot "$TARGET" grub-install --target="$tgt" --efi-directory=/boot/efi --bootloader-id="$distro_id" --no-nvram \
      || die "grub-install failed"
    # Also the fallback path, for firmware that forgets boot entries.
    chroot "$TARGET" grub-install --target="$tgt" --efi-directory=/boot/efi --removable --no-nvram >/dev/null 2>&1 \
      || warn "no fallback boot loader in EFI/BOOT"
  else
    chroot "$TARGET" grub-install --target=i386-pc "$disk" || die "grub-install failed"
  fi
  chroot "$TARGET" update-initramfs -u -k all >/dev/null 2>&1 || warn "update-initramfs reported errors"
  chroot "$TARGET" update-grub || die "update-grub failed"
  sync
  umount -R "$TARGET"
  trap - EXIT

  echo
  say "Installed on $disk: $(. /etc/os-release; echo "$PRETTY_NAME"), hostname $hostname_, user $user."
  if [[ -n "$generated" ]]; then
    echo "  Password for $user: $generated  (you must change it at the first login)"
    echo "  Write it down now; it is shown only here."
  fi
  return 0
}

# ------------------------------------------------------------------ selftest
no_hash() { ! getent shadow "$1" | cut -d: -f2 | grep -q '[$]'; }
locked() { getent shadow "$1" | cut -d: -f2 | grep -q '^[!*]'; }
ssh_up() { systemctl is-active --quiet ssh.service || systemctl is-active --quiet ssh.socket; }
persistence_on() { findmnt -rn -o TARGET | grep -q '^/run/live/persistence/'; }
cmd_selftest() {
  local step out=/dev/console rc=0 msg=""
  step="$(tr ' ' '\n' < /proc/cmdline | sed -n 's/^sdrbox\.selftest=//p' | tail -n1)"
  report() { printf 'SDRBOX-SELFTEST %s: %s\n' "$step" "$1" | tee "$out"; }
  check() {  # check <what> <command...>
    local what=$1; shift
    if "$@" >/dev/null 2>&1; then printf '  ok   %s\n' "$what" | tee "$out"
    else printf '  FAIL %s\n' "$what" | tee "$out"; rc=1; msg+="$what; "; fi
  }
  printf 'SDRBOX-SELFTEST %s: start\n' "$step" | tee "$out"
  case "$step" in
    boot)
      local user; user="$(live_user)"
      check "sdrbox runs" sdrbox --version
      check "sdrdsp imports" python3 -c 'import sdrdsp'
      check "rtl_433 installed" command -v rtl_433
      check "multimon-ng installed" command -v multimon-ng
      check "live medium mounted" mountpoint -q "$MEDIUM"
      check "live root filesystem" test -d "$LIVE_ROOT/etc"
      check "SSH host keys made at boot" test -s /etc/ssh/ssh_host_ed25519_key
      check "SSH listening (service or socket)" ssh_up
      check "no password hash for $user" no_hash "$user"
      check "root locked" locked root
      check "first-boot wizard enabled" systemctl is-enabled --quiet sdrbox-firstboot.service
      check "credentials unit ran" systemctl is-active --quiet sdr-live-credentials.service
      check "firewall on (LAN only)" systemctl is-active --quiet sdr-box-firewall.service
      check "GRUB packages for the installer" compgen -G "$DEBS/*/*.deb"
      check "sdrbox-live status" sdrbox-live status
      sdrbox --simulate demo serve --host 127.0.0.1 --port 18080 --no-autostart >/tmp/serve.log 2>&1 &
      local pid=$! ok=1
      for _ in $(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:18080/ && { ok=0; break; }; sleep 1; done
      kill "$pid" 2>/dev/null || true
      check "dashboard answers (simulated radios)" test "$ok" = 0
      systemctl --failed --no-legend --plain | sed 's/^/  failed unit: /' | tee "$out" || true
      if systemctl --failed --no-legend --plain | grep -qE '^(sdr|ssh)'; then rc=1; msg+="SDR box or SSH unit failed; "; fi
      ;;
    persist-create)
      check "persistence partition added" sdrbox-live persistence --yes
      ;;
    persist-write)
      check "persistence mounted" persistence_on
      echo "written by persist-write" > /var/lib/sdr-box-selftest-marker; sync
      check "marker written" test -s /var/lib/sdr-box-selftest-marker
      ;;
    persist-check)
      check "marker survived a reboot" grep -q persist-write /var/lib/sdr-box-selftest-marker
      ;;
    install-bios|install-efi)
      printf 'ci-only-password\n' > /tmp/pw
      check "installed to /dev/vdb" sdrbox-live install --disk /dev/vdb --yes-erase --serial-console \
        --no-reboot --password-file /tmp/pw --hostname sdrbox-ci
      ;;
    *) rc=1; msg="unknown step '$step'" ;;
  esac
  if [[ $rc == 0 ]]; then report PASS; else report "FAIL ($msg)"; fi
  sync
  systemctl --no-block poweroff
}

# ------------------------------------------------------------------ main
cmd="${1:-status}"; [[ $# -gt 0 ]] && shift
case "$cmd" in
  status) cmd_status "$@" ;;
  persistence) cmd_persistence "$@" ;;
  install) cmd_install "$@" ;;
  credentials) cmd_credentials "$@" ;;
  selftest) cmd_selftest "$@" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 2 ;;
esac
