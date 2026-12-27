#!/bin/bash
# sdrbox-live: tools of the SDR box live USB image (image/build-live.sh).
#
#   sdrbox-live status                  what is running from where
#   sudo sdrbox-live persistence [--yes] [--device DISK]
#                                       add a "persistence" partition in the free
#                                       space behind the image on the stick
#   sudo sdrbox-live persistence --file DIR [--size MIB] [--yes]
#                                       or a "persistence" file on another disk
#                                       (ext4, FAT up to 4 GiB, NTFS), e.g. the
#                                       data disk: --file /srv/sdr
#   sudo sdrbox-live install [--disk DISK] [--yes-erase] [options]
#                                       install the live system to a disk
#   sudo sdrbox-live credentials        apply sdrbox-credentials.txt (at boot)
#   sudo sdrbox-live install-candidates the disks the installer would offer
#   sudo sdrbox-live data-disk [--list]  use a USB disk for recordings, decoded
#                                       messages, logs and settings (label
#                                       SDRBOX-DATA; keeps the files on it)
#   sdrbox-live selftest                CI boot checks (sdrbox.selftest=<step>)
#
# install options:
#   --disk DISK           target disk, e.g. /dev/nvme0n1 (asked when missing)
#   --yes-erase           do not ask before erasing DISK (needs --disk)
#   --erase-existing      with --yes-erase: also erase a disk that already has
#                         partitions or file systems (refused otherwise)
#   --hostname NAME       default: the live hostname (sdrbox)
#   --password-file FILE  password for the user, first line of FILE (else from
#                         sdrbox-credentials.txt, else asked, else random)
#   --ssh-key FILE        public key(s) for the user (repeatable)
#   --serial-console      also log in on the first serial port (headless PCs)
#   --profile auto|none|FILE
#                         settings for the installed system (sdrbox profile):
#                         auto (default) carries this live session's stations,
#                         keys, time zone, keyboard and extra packages over;
#                         FILE uses a saved profile; none installs it plain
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
  src="$(readlink -e -- "$src")"
  pk="$(lsblk -dno PKNAME "$src")"
  if [[ -n "$pk" ]]; then echo "/dev/$pk"; else echo "$src"; fi
}

# Resolve /dev/disk/by-* before comparing names or deriving partition paths.
whole_disk() {
  local dev name
  dev="$(readlink -e -- "$1")" || die "Cannot resolve $1"
  [[ -b "$dev" ]] || die "$1 is not a block device"
  name="$(lsblk -dno KNAME "$dev")" || die "Cannot identify $dev"
  [[ "$dev" == "/dev/$name" && "$(lsblk -dno TYPE "$dev")" == disk ]] || die "$1 is not a whole disk"
  printf '%s\n' "$dev"
}

check_install_disk() {
  local disk=$1 medium=$2 tree labels row
  [[ "$disk" != "$medium" ]] || die "$disk is the stick this system runs from"
  labels="$(lsblk -rn -o LABEL "$disk")" || die "Cannot inspect labels on $disk"
  if grep -qxE "SDRBOX_LIVE|$CFG_LABEL" <<< "$labels"; then die "$disk contains live media"; fi
  if grep -qxE "SDRBOX-DATA|$PERSIST_LABEL" <<< "$labels"; then
    die "$disk is an SDR box data or persistence disk; pick another disk (or relabel it first)"
  fi
  # A failed probe, stacked devices (e.g. an active LVM volume), swap and
  # mounted filesystems all disqualify a target. Never infer 'free' from EOF.
  tree="$(lsblk -rn -o TYPE,MOUNTPOINTS "$disk")" || die "Cannot inspect mounts on $disk"
  while IFS= read -r row; do
    [[ "$row" =~ ^(disk|part)[[:space:]]*$ ]] || die "Cannot confirm $disk is unused ($row)"
  done <<< "$tree"
}

# check_install_size <disk>: writable and big enough; fails closed when the
# size cannot be read.
check_install_size() {
  local disk=$1 need bytes ro
  ro="$(cat "/sys/class/block/${disk##*/}/ro" 2>/dev/null)" || die "Cannot read whether $disk is read-only"
  [[ "$ro" == 0 ]] || die "$disk is read-only"
  bytes="$(blockdev --getsize64 "$disk" 2>/dev/null)" || die "Cannot read the size of $disk"
  [[ "$bytes" =~ ^[0-9]+$ ]] || die "Cannot read the size of $disk"
  need="$(min_install_bytes)"
  (( bytes >= need )) || die "$disk is too small: the system needs at least $(( need / 1073741824 )) GiB"
}

# The smallest disk worth installing to: the unpacked system, twice over for
# updates and recordings, and the boot partitions; at least 8 GiB.
min_install_bytes() {
  local sys=0 need
  [[ -r "$MEDIUM/live/filesystem.size" ]] && sys="$(tr -dc 0-9 < "$MEDIUM/live/filesystem.size")"
  [[ -n "$sys" && "$sys" -gt 0 ]] || sys="$(df -B1 --output=used "$LIVE_ROOT" 2>/dev/null | tail -n1 | tr -dc 0-9)"
  need=$(( ${sys:-0} * 2 + 1073741824 ))
  (( need >= 8589934592 )) || need=8589934592
  echo "$need"
}

# disk_has_data <disk>: partitions or any file system / RAID / LVM signature.
disk_has_data() {
  [[ -n "$(lsblk -rn -o NAME "$1" | sed 1d)" ]] && return 0
  [[ -n "$(wipefs -n -O TYPE --noheadings "$1" 2>/dev/null)" ]]
}

# The stick this system booted from, also after toram unmounted it: the disk
# whose partitions carry the live image's labels.
live_media_disks() {
  local m
  m="$(medium_disk)"; [[ -n "$m" ]] && echo "$m"
  lsblk -rnpo PKNAME,LABEL 2>/dev/null | awk -v c="$CFG_LABEL" '$2 == "SDRBOX_LIVE" || $2 == c {print $1}'
  lsblk -rdnpo NAME,LABEL 2>/dev/null | awk '$2 == "SDRBOX_LIVE" {print $1}'
}

# install_candidates: one line per disk that could take the install:
# "<dev>|<size>|<model>|<serial>|<transport>|<used: what is on it, or empty>"
install_candidates() {
  local skip dev size model serial tran rm_ what min
  skip="$(live_media_disks | sort -u)"
  min="$(min_install_bytes)"
  while read -r dev; do
    grep -qxF "$dev" <<< "$skip" && continue
    [[ "$(cat "/sys/class/block/${dev##*/}/ro" 2>/dev/null || echo 0)" == 0 ]] || continue
    (( $(blockdev --getsize64 "$dev" 2>/dev/null || echo 0) >= min )) || continue
    lsblk -rn -o LABEL "$dev" 2>/dev/null | grep -xE "SDRBOX-DATA|$PERSIST_LABEL" >/dev/null && continue
    size="$(lsblk -dno SIZE "$dev" | xargs)"; model="$(lsblk -dno MODEL "$dev" | xargs)"
    serial="$(lsblk -dno SERIAL "$dev" | xargs)"; tran="$(lsblk -dno TRAN "$dev" | xargs)"
    rm_="$(lsblk -dno RM "$dev" | xargs)"; [[ "$rm_" == 1 && -z "$tran" ]] && tran=removable
    what=""
    if disk_has_data "$dev"; then
      what="$(lsblk -Pn -o FSTYPE,LABEL "$dev" | sed 1d \
        | sed -nE 's/^FSTYPE="([^"]+)" LABEL="([^"]*)"$/\1 \2/p' | awk '{printf "%s%s ", $1, (NF > 1 ? " (" $2 ")" : "")}')"
      what="${what:-partitions/signatures} "
    fi
    printf '%s|%s|%s|%s|%s|%s\n' "$dev" "$size" "${model:-?}" "${serial:-?}" "${tran:-?}" "${what% }"
  done < <(lsblk -dpno NAME,TYPE -e 1,7,11 2>/dev/null | awk '$2 == "disk" && $1 !~ /^\/dev\/(zram|loop)/ {print $1}')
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
  local dev mnt line medium
  udevadm settle --timeout=10 2>/dev/null || true
  medium="$(medium_disk)"
  [[ -n "$medium" ]] || return 0
  dev="$(blkid -c /dev/null -t "LABEL=$CFG_LABEL" -o device 2>/dev/null)" || return 0
  [[ -n "$dev" ]] || return 0
  if [[ "$dev" != "$(partdev "$medium" 3)" ]]; then
    warn "Ignoring ambiguous credentials or credentials from a different device"
    return 0
  fi
  mnt="$(mktemp -d)"
  if mount -t vfat -o ro,nodev,nosuid,noexec "$dev" "$mnt" 2>/dev/null; then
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

valid_key() {
  [[ "$1" =~ ^(ssh-|ecdsa-|sk-)[A-Za-z0-9@.-]+\ [A-Za-z0-9+/=]+(\ .*)?$ ]] &&
    ssh-keygen -l -f - <<< "$1" >/dev/null 2>&1
}

read_password_file() {
  local value
  [[ -f "$1" && -r "$1" ]] || die "Cannot read password file $1"
  value="$(head -n1 -- "$1")" || die "Cannot read password file $1"
  value="${value%$'\r'}"
  [[ "$value" =~ [^[:space:]] ]] || die "Empty password in $1"
  printf '%s' "$value"
}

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

sdrbox_data_disk() { findmnt -rn -o SOURCE /srv/sdr 2>/dev/null | head -n1 || true; }

# ------------------------------------------------------------------ status
cmd_status() {
  local disk
  disk="$(medium_disk)"
  cat /etc/sdr-box-live-release 2>/dev/null || echo "SDR box live"
  echo "booted from:   ${disk:-RAM or unknown}"
  if findmnt -rn -o TARGET | grep '^/run/live/persistence/' >/dev/null; then
    echo "persistence:   on ($(findmnt -rn -o SOURCE,TARGET | awk '$2 ~ "^/run/live/persistence/" {print $1; exit}'))"
  elif [[ -n "$disk" ]] && lsblk -rno LABEL "$disk" 2>/dev/null | grep -x "$PERSIST_LABEL" >/dev/null; then
    echo "persistence:   partition present; boot \"Try with persistence\" to use it"
  else
    echo "persistence:   off (sudo sdrbox-live persistence)"
  fi
  if [[ -n "$(sdrbox_data_disk)" ]]; then
    echo "data disk:     $(sdrbox_data_disk) on /srv/sdr (recordings and profiles survive power-off)"
  else
    echo "data disk:     none (recordings stay in RAM; a USB disk keeps them: sudo sdrbox-live data-disk)"
  fi
  echo "memory:        $(free -m | awk '/^Mem:/ {print $2 " MiB RAM, " $7 " MiB available"}'), swap: $(awk 'NR > 1 {print $1}' /proc/swaps | xargs -r -n1 basename | paste -sd, - | sed 's/^$/none/')"
  echo "root fs:       $(cat "$MEDIUM/live/filesystem.comp" 2>/dev/null || echo xz) squashfs$(grep -qw toram /proc/cmdline && echo ', copied to RAM')"
  echo "dashboard:     https://$(hostname):8080 (verify the self-signed certificate)"
  if ! systemctl is-active --quiet sdrbox.service; then
    echo "sdrbox:        not running (journalctl -u sdrbox -u sdrbox-firstboot)"
  elif [[ -e /etc/sdrbox/.configured ]]; then echo "sdrbox:        running"
  else echo "sdrbox:        running, no radios set up yet (\"Find radios\" on the dashboard looks for them)"; fi
}

# ------------------------------------------------------------------ persistence
disk_sequence() {
  local id
  id="$(cat "/sys/class/block/${1##*/}/diskseq")" || die "Cannot identify $1"
  [[ "$id" =~ ^[0-9]+$ ]] || die "Missing disk sequence for $1"
  echo "$id"
}

check_live_layout() {
  local disk=$1 efi cfg
  efi="$(partdev "$disk" 2)"; cfg="$(partdev "$disk" 3)"
  [[ "$(blockdev --getss "$disk")" == 512 && "$(blkid -p -o value -s PTTYPE "$disk")" == dos ]] ||
    die "Expected a live stick with a 512-byte sector MBR"
  [[ "$(blkid -p -o value -s LABEL "$disk")" == SDRBOX_LIVE &&
     "$(blkid -p -o value -s LABEL "$efi")" == SDRBOXEFI &&
     "$(blkid -p -o value -s LABEL "$cfg")" == "$CFG_LABEL" ]] ||
    die "$disk lacks the expected live ISO, EFI and configuration partitions"
}

check_new_partition() {
  local dev=$1 disk=$2 start=$3 sectors=$4
  [[ "$(lsblk -dno PKNAME "$dev")" == "${disk##*/}" &&
     "$(lsblk -dnro START "$dev")" == "$start" &&
     "$(blockdev --getsz "$dev")" == "$sectors" ]] ||
    die "$dev does not match the new partition geometry"
}

cmd_persistence() {
  need_root persistence
  local yes=0 disk="" medium free_start free_sectors before after dev mnt file="" size=""
  local cfg cfg_start cfg_sectors diskseq
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --yes) yes=1 ;;
      --device) disk="${2:?}"; shift ;;
      --file) file="${2:?}"; shift ;;
      --size) size="${2:?}"; shift ;;
      *) die "Unknown option: $1" ;;
    esac
    shift
  done
  [[ -d "$LIVE_ROOT/etc" ]] || die "Persistence must be set up from a live session"
  if [[ -n "$file" ]]; then
    [[ -z "$disk" ]] || die "Choose either --file or --device"
    persistence_file "$file" "$size" "$yes"
    return
  fi
  medium="$(medium_disk)"
  [[ -n "$disk" ]] || disk="$medium"
  [[ -n "$disk" ]] || die "Cannot tell which stick this is (booted with toram?). Name it: --device /dev/sdX"
  disk="$(whole_disk "$disk")"
  [[ -z "$medium" || "$disk" == "$medium" ]] || die "$disk is not the current live stick"
  diskseq="$(disk_sequence "$disk")"
  check_live_layout "$disk"
  if lsblk -rno LABEL "$disk" | grep -x "$PERSIST_LABEL" >/dev/null; then
    say "$disk already has a persistence partition. Reboot and pick \"Try with persistence\"."
    return 0
  fi
  before="$(sfdisk -d "$disk" | grep '^/dev/')"
  dev="$(partdev "$disk" 4)"
  [[ "$(wc -l <<< "$before")" == 3 && ! -e "$dev" ]] || die "Expected three live partitions on $disk"
  # Only use space after the third partition. Never format a pre-existing gap.
  cfg="$(partdev "$disk" 3)"
  cfg_start="$(lsblk -dnro START "$cfg")"
  cfg_sectors="$(blockdev --getsz "$cfg")"
  [[ "$cfg_start" =~ ^[0-9]+$ && "$cfg_sectors" =~ ^[0-9]+$ ]] || die "Cannot read $cfg geometry"
  read -r free_start free_sectors < <(LC_ALL=C sfdisk -F "$disk" |
    awk -v end="$((cfg_start + cfg_sectors))" '$1 ~ /^[0-9]+$/ && $1 >= end {print $1, $3}') ||
    die "No free space on $disk behind the image (use a stick of 8 GB or more)"
  [[ "$free_sectors" =~ ^[0-9]+$ ]] || die "Invalid free space on $disk"
  (( free_sectors * 512 >= 1024 * 1024 * 1024 )) || die "Only $(( free_sectors / 2048 )) MiB free on $disk; persistence needs 1 GiB or more"

  echo "Stick:  $disk ($(lsblk -dno SIZE,MODEL "$disk" | xargs))"
  echo "Adds a partition of $(( free_sectors / 2048 )) MiB labelled '$PERSIST_LABEL' in the free space"
  echo "behind the image. The image itself and other partitions are not touched."
  if [[ $yes != 1 ]]; then
    read -r -p "Go ahead? [y/N] " reply
    [[ "$reply" =~ ^[yY] ]] || die "Nothing changed."
  fi
  [[ "$(disk_sequence "$disk")" == "$diskseq" && "$(sfdisk -d "$disk" | grep '^/dev/')" == "$before" ]] ||
    die "Live stick or partition table changed"
  # The image is mounted from this disk: write the table without asking the
  # kernel to re-read it, then add only the new partition.
  echo "start=$free_start, size=$free_sectors, type=83" |
    sfdisk --append --no-reread --no-tell-kernel --force -q "$disk" >/dev/null
  after="$(sfdisk -d "$disk" | grep '^/dev/')"
  [[ "$(wc -l <<< "$after")" == 4 && "$(head -n3 <<< "$after")" == "$before" ]] ||
    die "Unexpected partition table after appending to $disk"
  partx -a --nr 4 "$disk" 2>/dev/null || partx -u --nr 4 "$disk"
  wait_for "$dev"
  [[ "$(disk_sequence "$disk")" == "$diskseq" ]] || die "Live stick changed"
  check_new_partition "$dev" "$disk" "$free_start" "$free_sectors"
  mkfs.ext4 -F -q -L "$PERSIST_LABEL" "$dev"
  mnt="$(mktemp -d)"
  mount "$dev" "$mnt"
  echo "/ union" > "$mnt/persistence.conf"
  umount "$mnt"; rmdir "$mnt"
  sync
  say "Persistence ready on $dev. Reboot and pick \"Try with persistence\" in the boot menu."
}

# persistence_file <folder on the disk> <MiB or ""> <yes>: a file called
# "persistence" at the top of that disk's filesystem, which live-boot finds
# at boot ("Try with persistence") like a partition. No repartitioning.
check_file_destination() {
  local dir=$1 top=$2
  [[ "$(realpath -es -- "$dir")" == "$(realpath -e -- "$dir")" ]] || die "Refusing symlinked folder $dir"
  case "$top" in
    /|/boot|/boot/*|/usr|/usr/*|/var|/var/*|/home|/home/*|/run/live|/run/live/*)
      die "$top is a system mount, not a data disk" ;;
  esac
  [[ ! -e "$top/persistence" && ! -L "$top/persistence" ]] || die "$top/persistence already exists"
}

persistence_file() (
  local dir=$1 size=$2 yes=$3 src fstype top free_mib max img mnt parent disk labels diskseq tmp
  [[ -d "$dir" ]] || die "$dir is not a folder"
  read -r src fstype top < <(findmnt -rn -o SOURCE,FSTYPE,TARGET -T "$dir") || die "Cannot tell which disk holds $dir"
  check_file_destination "$dir" "$top"
  [[ -b "$src" ]] || die "$dir is not on a disk ($src)"
  parent="$(lsblk -dnro PKNAME "$src")"
  disk="$(whole_disk "${parent:+/dev/}${parent:-$src}")"
  diskseq="$(disk_sequence "$disk")"
  labels="$(lsblk -rn -o LABEL "$disk")"
  [[ "$disk" != "$(medium_disk)" ]] || die "Choose a disk other than the live stick"
  if grep -qxE "SDRBOX_LIVE|SDRBOXEFI|$CFG_LABEL" <<< "$labels"; then die "$disk contains boot media"; fi
  case "$fstype" in
    ext2|ext3|ext4|xfs|btrfs) max=$((64 * 1024)) ;;
    vfat) max=4095 ;;
    ntfs|ntfs3|fuseblk) max=$((64 * 1024)) ;;
    *) die "live-boot cannot use a persistence file on $fstype (use ext4, FAT or NTFS)" ;;
  esac
  img="$top/persistence"
  free_mib=$(( $(df --output=avail -B1M "$top" | tail -n1) - 256 ))
  if [[ -z "$size" ]]; then size=$(( free_mib < 8192 ? free_mib : 8192 )); fi
  [[ "$size" =~ ^[0-9]+$ ]] || die "Bad --size: $size (MiB)"
  (( size > max )) && size=$max
  if (( size < 256 )); then die "Need at least 256 MiB for persistence (free: $free_mib MiB)"; fi
  (( size <= free_mib )) || die "Only $free_mib MiB free on $src"
  echo "Disk:   $src ($fstype) mounted on $top"
  echo "Makes $img: $size MiB, an ext4 image that keeps this live system's changes."
  if [[ $yes != 1 ]]; then
    read -r -p "Go ahead? [y/N] " reply
    [[ "$reply" =~ ^[yY] ]] || die "Nothing changed."
  fi
  check_file_destination "$dir" "$top"
  cd -- "$top"
  [[ "$(findmnt -rn -o SOURCE -T .)" == "$src" && "$(disk_sequence "$disk")" == "$diskseq" ]] ||
    die "The data disk changed"
  # Build privately. Never open an existing persistence file for writing.
  tmp="$(mktemp -d .sdrbox-persistence.XXXXXXXX)"
  cd -- "$tmp"
  mnt="$(mktemp -d)"
  trap 'if mountpoint -q "$mnt"; then umount "$mnt" || exit 1; fi
        rmdir -- "$mnt"; rm -f -- persistence; cd ..; rmdir -- "$tmp"' EXIT
  fallocate -l "${size}M" persistence 2>/dev/null || dd if=/dev/zero of=persistence bs=1M count="$size" status=none
  mkfs.ext4 -F -q -L "$PERSIST_LABEL" persistence
  mount -o loop persistence "$mnt"
  echo "/ union" > "$mnt/persistence.conf"
  umount "$mnt"
  mv -nT -- persistence ../persistence
  [[ ! -e persistence ]] || die "$img appeared during creation"
  sync
  say "Persistence file ready on $src. Keep the disk plugged in, reboot and pick \"Try with persistence\"."
)

# ------------------------------------------------------------------ data disk
# data_disk_candidates: "<partition>|<fstype>|<label>|<size>|<model>|<bus>" for
# each file system on a disk other than the boot stick.
data_disk_candidates() {
  local skip name type fstype label size pk disk line
  skip="$(live_media_disks | sort -u)"
  # Parsed, never evaluated: labels come from whatever disk is plugged in.
  local re='^NAME="([^"]*)" TYPE="([^"]*)" FSTYPE="([^"]*)" LABEL="([^"]*)" SIZE="([^"]*)" PKNAME="([^"]*)"$'
  while IFS= read -r line; do
    [[ "$line" =~ $re ]] || continue
    name="${BASH_REMATCH[1]}" type="${BASH_REMATCH[2]}" fstype="${BASH_REMATCH[3]}"
    label="${BASH_REMATCH[4]}" size="${BASH_REMATCH[5]}" pk="${BASH_REMATCH[6]}"
    [[ "$type" == part || "$type" == disk ]] && [[ -n "$fstype" ]] || continue
    [[ "$fstype" =~ ^(ext[234]|vfat|exfat|ntfs|ntfs3|btrfs|xfs)$ ]] || continue
    disk="${pk:-$name}"
    grep -qxF "$disk" <<< "$skip" && continue
    [[ "$label" == "$PERSIST_LABEL" || "$label" == "$CFG_LABEL" || "$label" == SDRBOX_LIVE ]] && continue
    printf '%s|%s|%s|%s|%s|%s\n' "$name" "$fstype" "${label:--}" "$size" \
      "$(lsblk -dno MODEL "$disk" 2>/dev/null | xargs)" "$(lsblk -dno TRAN "$disk" 2>/dev/null | xargs)"
  done < <(lsblk -Ppno NAME,TYPE,FSTYPE,LABEL,SIZE,PKNAME -e 1,7,11 2>/dev/null)
}

cmd_data_disk() {
  need_root data-disk
  local list=0 cands=() i n dev fs lb sz mo tr
  [[ "${1:-}" == --list ]] && list=1
  mapfile -t cands < <(data_disk_candidates)
  if [[ $list == 1 ]]; then printf '%s\n' "${cands[@]}"; return 0; fi
  cat <<'TXT'
A USB disk keeps what a live session would otherwise lose at power off, and
spares the stick (and the RAM) the constant writing: recordings, decoded
messages, logs, caches, and the settings profile that the next live boot (or
an install) picks up. A disk labelled SDRBOX-DATA is mounted on /srv/sdr as
soon as it is plugged in. The stick itself is better kept for reading.
TXT
  echo
  sdrbox storage status 2>/dev/null | sed 's/^/  /' || true
  echo
  (( ${#cands[@]} > 0 )) || { echo "No file system on another disk found. Plug in a USB disk (ext4, FAT or exFAT) and run this again."; return 1; }
  echo "File systems on other disks (the boot stick is not offered):"
  for i in "${!cands[@]}"; do
    IFS='|' read -r dev fs lb sz mo tr <<< "${cands[$i]}"
    printf '  %d) %-14s %-6s label %-14s %8s  %s %s\n' $((i + 1)) "$dev" "$fs" "$lb" "$sz" "$mo" "$tr"
  done
  echo
  read -r -p "Label which one SDRBOX-DATA (files stay)? Number (Enter cancels): " n
  [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 1 && n <= ${#cands[@]} )) || { echo "Nothing changed."; return 0; }
  dev="${cands[$((n - 1))]%%|*}"
  sdrbox storage prepare "$dev" || die "Could not label $dev"
  sdrbox storage mount --device "$dev" || warn "Not mounted yet: unplug and plug it in again"
  sdrbox storage status | sed 's/^/  /' || true
  echo
  echo "To start from an empty disk instead (ERASES it): sudo sdrbox storage prepare $dev --format ext4 --yes"
}

# ------------------------------------------------------------------ install
cmd_install() {
  need_root install
  local disk="" yes=0 hostname_ password_file="" serial=0 reboot=1 keys=() f line count
  hostname_="$(cat /etc/hostname 2>/dev/null || echo sdrbox)"
  PROFILE=auto; KEEP_HOSTNAME=0; INSTALL_MENU=0; INSTALL_MOUNTED=0; ERASE_EXISTING=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --disk) disk="${2:?}"; shift ;;
      --yes-erase) yes=1 ;;
      --erase-existing) ERASE_EXISTING=1 ;;
      --hostname) hostname_="${2:?}"; KEEP_HOSTNAME=1; shift ;;
      --profile) PROFILE="${2:?}"; shift ;;
      --password-file) password_file="${2:?}"; shift ;;
      --ssh-key) f="${2:?}"; shift
        [[ -f "$f" && -r "$f" ]] || die "Cannot read $f"
        count=${#keys[@]}
        while IFS= read -r line || [[ -n "$line" ]]; do
          line="${line%$'\r'}"
          [[ -z "$line" || "$line" == \#* ]] || keys+=("$line")
        done < "$f"
        (( ${#keys[@]} > count )) || die "No SSH key in $f" ;;
      --serial-console) serial=1 ;;
      --no-reboot) reboot=0 ;;
      --from-boot-menu) INSTALL_MENU=1 ;;
      -h|--help) usage; return 0 ;;
      *) die "Unknown option: $1 (see sdrbox-live --help)" ;;
    esac
    shift
  done
  [[ "$hostname_" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "Bad --hostname: $hostname_"
  [[ $yes == 0 || -n "$disk" ]] || die "--yes-erase needs --disk"
  INSTALL_TEMP="$(mktemp -d)"
  trap 'install_cleanup "$?"' EXIT
  if [[ "$PROFILE" != auto && "$PROFILE" != none ]]; then
    [[ -f "$PROFILE" ]] || die "Cannot read $PROFILE"
    # Install exactly the bytes checked here, even on removable media.
    cp -- "$PROFILE" "$INSTALL_TEMP/profile.tar.gz"
    PROFILE="$INSTALL_TEMP/profile.tar.gz"
    sdrbox profile show "$PROFILE" >/dev/null || die "Not a readable sdrbox profile"
    sdrbox restore "$PROFILE" --verify >/dev/null || die "Profile integrity check failed"
  fi
  if [[ $INSTALL_MENU == 1 ]]; then
    clear 2>/dev/null || true
    echo "SDR box installer ($(cat /etc/sdr-box-live-release 2>/dev/null || echo live))"
    echo
  fi
  # Calling a function inside 'if !' disables errexit throughout that function.
  install_main "$disk" "$yes" "$hostname_" "$password_file" "$serial" "${keys[@]}"
  trap - EXIT
  install_cleanup 0
  if [[ $reboot == 1 && -t 0 ]]; then
    echo
    read -r -p "Remove the stick, then press Enter to reboot into the installed system. " _ || true
    systemctl reboot
  fi
}

install_cleanup() {
  local rc=$1
  if [[ $INSTALL_MOUNTED == 1 ]]; then umount -R "$TARGET" || warn "Check mounts under $TARGET"; fi
  rm -f -- "$INSTALL_TEMP/profile.tar.gz"
  rmdir -- "$INSTALL_TEMP"
  if [[ $rc != 0 && $INSTALL_MENU == 1 ]]; then
    echo "The install did not finish. Log in on another console (Alt+F2) to look around."
    read -r -p "Press Enter to power off. " _ || true
    systemctl poweroff
  fi
}

# The settings of this live session (or a saved profile) for the installed
# system: stations, SSH public keys, time zone, keyboard, extra packages
# (installed at its first boot, once online). Never a password.
install_profile() {
  local prof="$INSTALL_TEMP/profile.tar.gz" args=(--no-packages)
  [[ $KEEP_HOSTNAME == 1 ]] && args+=(--keep-hostname)
  case "$PROFILE" in
    none) return 0 ;;
    auto) sdrbox profile export "$prof" --name "$(hostname)" >/dev/null || { warn "could not export this session's profile"; return 0; } ;;
    *) prof="$PROFILE" ;;
  esac
  say "Settings from profile ($PROFILE)"
  if ! sdrbox profile apply "$prof" --root "$TARGET" "${args[@]}" | sed 's/^/  /'; then
    [[ "$PROFILE" == auto ]] || die "Requested profile failed to apply"
    warn "Automatic profile not applied"
  fi
}

install_main() {
  local disk=$1 yes=$2 hostname_=$3 password_file=$4 serial=$5; shift 5
  local keys=("$@") medium efi=0 user distro_id generated="" password="" reply
  local p_esp p_root uuid_root uuid_esp src kernel_cmdline="" key diskseq
  user="$(live_user)"
  medium="$(medium_disk)"
  [[ -d /sys/firmware/efi ]] && efi=1
  # shellcheck source=/dev/null
  distro_id="$(. /etc/os-release; echo "${ID:-debian}")"
  src="$LIVE_ROOT"
  [[ -d "$src/etc" ]] || die "Cannot find the live root filesystem at $src"

  # 1. Which disk. Never the stick this runs from (also after toram), a
  #    data or persistence disk, a read-only or too small disk.
  if [[ -z "$disk" ]]; then
    local cands=() i n
    mapfile -t cands < <(install_candidates)
    (( ${#cands[@]} > 0 )) || die "No disk to install to (the boot stick, data disks and disks under $(( $(min_install_bytes) / 1073741824 )) GiB are not offered)"
    echo "Disks that can take the install (the boot stick and SDR box data disks are not offered):"
    echo
    for i in "${!cands[@]}"; do
      IFS='|' read -r d sz mo se tr wh <<< "${cands[$i]}"
      printf '  %d) %-14s %8s  %-24s serial %-20s %s\n' $((i + 1)) "$d" "$sz" "$mo" "$se" "$tr"
      if [[ -n "$wh" ]]; then printf '       in use: %s\n' "$wh"; else printf '       empty\n'; fi
    done
    echo
    read -r -p "Install to which disk? Number (Enter cancels): " n
    [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 1 && n <= ${#cands[@]} )) || die "Nothing chosen; nothing was changed."
    disk="${cands[$((n - 1))]%%|*}"
  fi
  disk="$(whole_disk "$disk")"
  check_install_disk "$disk" "$medium"
  check_install_size "$disk"
  local live_disk
  for live_disk in $(live_media_disks); do
    [[ "$disk" != "$live_disk" ]] || die "$disk is the stick this system booted from"
  done
  diskseq="$(disk_sequence "$disk")"
  local used=0 by_id
  disk_has_data "$disk" && used=1
  by_id="$(find -L /dev/disk/by-id -samefile "$disk" 2>/dev/null | grep -v -- '-part' | grep -v '/wwn-' | head -n1 || true)"
  echo
  echo "Target:  $disk"
  echo "  model  $(lsblk -dno MODEL "$disk" | xargs)   size $(lsblk -dno SIZE "$disk" | xargs)   serial $(lsblk -dno SERIAL "$disk" | xargs)"
  echo "  bus    $(lsblk -dno TRAN "$disk" | xargs)${by_id:+   id ${by_id##*/}}"
  if [[ "$(lsblk -dno TRAN "$disk" | xargs)" == usb ]]; then
    echo "  NOTE: this is a USB disk. An internal disk is faster and frees USB bandwidth for the radios."
  fi
  if [[ $used == 1 ]]; then
    echo "  It is NOT empty:"
    lsblk -o NAME,SIZE,FSTYPE,LABEL,PARTLABEL "$disk" | sed 's/^/    /'
    [[ $yes != 1 || $ERASE_EXISTING == 1 ]] ||
      die "$disk has partitions or file systems; add --erase-existing to erase it unattended"
  else
    echo "  It is empty (no partitions, no file systems)."
  fi
  echo
  echo "EVERYTHING ON $disk WILL BE ERASED: partitions, other systems, data."
  if [[ $yes != 1 ]]; then
    read -r -p "Type the disk name ($disk) to erase it and install: " reply
    [[ "$reply" == "$disk" ]] || die "Not confirmed; nothing was changed."
  fi

  # 2. Login for the installed system.
  read_credentials
  keys+=("${CRED_KEYS[@]}")
  for key in "${keys[@]}"; do valid_key "$key" || die "Invalid SSH public key"; done
  if [[ -n "$password_file" ]]; then
    password="$(read_password_file "$password_file")"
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
  check_install_disk "$disk" "$medium"
  [[ "$(disk_sequence "$disk")" == "$diskseq" ]] || die "Target disk changed"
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
  INSTALL_MOUNTED=1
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
  rm -f "$TARGET"/home/*/Desktop/sdr-box-live-*.desktop \
        "$TARGET/usr/lib/systemd/system-generators/sdr-box-live-generator"
  chroot "$TARGET" dpkg --purge live-boot live-boot-initramfs-tools >/dev/null 2>&1 || warn "could not remove live-boot"
  # The live journal follows the data disk (sdr-sd-card journal-link); an
  # installed system keeps its journal on its own disk.
  if [[ -L "$TARGET/var/log/journal" ]]; then
    rm -f "$TARGET/var/log/journal"
    install -d -m 2755 -g systemd-journal "$TARGET/var/log/journal" 2>/dev/null || install -d -m 2755 "$TARGET/var/log/journal"
  fi
  install_profile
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
  # The live root filesystem carries no initramfs (the ISO has its own lean
  # one): make the installed system's usual one.
  if compgen -G "$TARGET/boot/initrd.img-*" >/dev/null; then
    chroot "$TARGET" update-initramfs -u -k all || die "update-initramfs failed"
  else
    chroot "$TARGET" update-initramfs -c -k all || die "update-initramfs failed"
  fi
  chroot "$TARGET" update-grub || die "update-grub failed"
  sync
  umount -R "$TARGET"
  INSTALL_MOUNTED=0

  echo
  say "Installed on $disk: $(. /etc/os-release; echo "$PRETTY_NAME"), hostname $hostname_, user $user."
  if [[ -n "$generated" ]]; then
    echo "  Password for $user: $generated  (you must change it at the first login)"
    echo "  Write it down now; it is shown only here."
  fi
  return 0
}

# ------------------------------------------------------------------ selftest
no_hash() { ! getent shadow "$1" | cut -d: -f2 | grep '[$]' >/dev/null; }
locked() { getent shadow "$1" | cut -d: -f2 | grep '^[!*]' >/dev/null; }
ssh_up() { systemctl is-active --quiet ssh.service || systemctl is-active --quiet ssh.socket; }
wait_for() {  # wait_for <seconds> <command...>: retry once a second until it succeeds
  local n=$1; shift
  for _ in $(seq 1 "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done
  "$@"
}
ssh_ready() {  # host keys and a listener on port 22, given up to 90 s after boot
  wait_for 90 test -s /etc/ssh/ssh_host_ed25519_key && wait_for 90 ssh_up && wait_for 30 ssh_listens
}
ssh_listens() { command -v ss >/dev/null || return 0; ss -Hltn 'sport = :22' | grep . >/dev/null; }
toram_on() {  # live-boot copied the medium to a tmpfs and moved it onto $MEDIUM
  [[ "$(findmnt -n -o FSTYPE "$MEDIUM" 2>/dev/null)" == tmpfs ]]
}
persistence_on() { findmnt -rn -o TARGET | grep '^/run/live/persistence/' >/dev/null; }
profile_unit_ok() {
  systemctl is-enabled --quiet sdrbox-profile.service && ! systemctl is-failed --quiet sdrbox-profile.service
}
dashboard_without_radios() {  # the real service, over HTTPS with its own certificate and token
  curl -fsS --cacert /etc/sdrbox/tls/server.crt -H "Authorization: Bearer $(cat /etc/sdrbox/token)" \
    https://127.0.0.1:8080/api/firstrun | grep -F '"pending":true' >/dev/null
}
wait_mounted() {  # wait_mounted <dir>: up to 60 s for a data disk on it
  for _ in $(seq 1 60); do [[ -f "$1/.sdrbox-data" ]] && mountpoint -q "$1" && return 0; sleep 1; done
  return 1
}
# boot_metrics: lines "SDRBOX-METRIC <name>=<value>" for CI's performance
# table (scripts/ci/live-boot-test.sh). The self-test is itself part of the
# boot, so systemd-analyze would still say "not finished": read the
# timestamps directly instead.
mono() { systemctl show -P "$2" "$1" 2>/dev/null || echo 0; }
boot_metrics() {
  local us mu f k v
  metric() { printf 'SDRBOX-METRIC %s=%s\n' "$1" "$2"; }
  us=$(systemctl show -P UserspaceTimestampMonotonic)
  mu=$(mono multi-user.target ActiveEnterTimestampMonotonic)
  # Kernel and initramfs (live-boot finding the stick, mounting the squashfs,
  # and copying it to RAM with toram) until systemd starts on the live root.
  metric kernel_initrd_s "$(awk -v u="$us" 'BEGIN{printf "%.1f", u/1e6}')"
  metric to_multi_user_s "$(awk -v m="$mu" 'BEGIN{printf "%.1f", m/1e6}')"
  metric userspace_s "$(awk -v u="$us" -v m="$mu" 'BEGIN{printf "%.1f", (m-u)/1e6}')"
  # RAM in use after boot (MemTotal - MemAvailable): programs, the page
  # cache that cannot be dropped, and everything written to the RAM overlay.
  awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2}
       END{printf "SDRBOX-METRIC mem_total_mib=%d\nSDRBOX-METRIC mem_used_mib=%d\n", t/1024, (t-a)/1024}' /proc/meminfo
  metric tmpfs_overlay_mib "$(df -m --output=used /run/live/overlay 2>/dev/null | tail -n1 | tr -d ' ' || echo 0)"
  for f in vmlinuz initrd.img filesystem.squashfs; do
    [[ -f "$MEDIUM/live/$f" ]] && metric "${f%%.*}_mib" $(( $(stat -c %s "$MEDIUM/live/$f") / 1048576 ))
  done
  metric units_started "$(systemctl list-units --no-legend --plain --state=active | wc -l)"
  # The ten slowest units to start (activating -> active), seconds.
  systemctl show -p Id -p InactiveExitTimestampMonotonic -p ActiveEnterTimestampMonotonic '*' 2>/dev/null \
    | awk -F= '/^Id=/{id=$2} /^InactiveExit/{s=$2} /^ActiveEnter/{if (s > 0 && $2 > s) printf "%.2f %s\n", ($2-s)/1e6, id}' \
    | sort -rn | head -n 10 | while read -r v k; do metric "slow:$k" "$v"; done
  # The last units to become active before multi-user.target: the end of
  # the critical chain (seconds since the kernel started).
  systemctl show -p Id -p ActiveEnterTimestampMonotonic '*' 2>/dev/null \
    | awk -F= -v m="$mu" '/^Id=/{id=$2} /^ActiveEnter/{if ($2 > 0 && $2 <= m) printf "%.2f %s\n", $2/1e6, id}' \
    | sort -rn | head -n 12 | while read -r v k; do metric "late:$k" "$v"; done
}
boot_arg() { tr ' ' '\n' < "$2" | sed -n "s/^sdrbox\\.$1=//p" | tail -n1; }  # boot_arg <name> <cmdline file>
report() { printf 'SDRBOX-SELFTEST %s: %s\n' "$step" "$1" | tee "$out"; }
# selftest_limit <cmdline file>: with sdrbox.selftest-limit=<seconds since the
# start of the system>, a test that is still running then says so on the
# console and powers the machine off, instead of ending without a word.
selftest_limit() {
  local limit left
  limit="$(boot_arg selftest-limit "$1")"
  [[ "$limit" =~ ^[0-9]+$ ]] || return 0
  left=$((limit - $(cut -d. -f1 /proc/uptime)))
  (
    [[ $left -le 0 ]] || sleep "$left"
    report "FAIL (still running $limit s after the start of the system)"
    systemctl --no-block poweroff
  ) &
}
# Decide and report from the same list, even if a unit restarts during the
# check. Keep space for SDR box and SSH failures independently of other units.
selftest_units() {
  local units unit
  local -a failed=()
  units=$(timeout -k 5 30 systemctl --failed --no-legend --plain --no-pager |
    awk '$1 ~ /^(sdr|ssh)/ { if (++ours <= 16) print $1; next }
         NF && ++others <= 16 { print $1 }') || {
    echo "  FAIL could not list failed units"
    return 1
  }
  while read -r unit; do
    [[ -n "$unit" ]] || continue
    echo "  failed unit: $unit"
    if [[ $unit == sdr* || $unit == ssh* ]]; then failed+=("$unit"); fi
  done <<< "$units"
  (( ${#failed[@]} )) || return 0
  # Show the exit reason even when this is a helper, not the dashboard.
  timeout -k 5 30 systemctl show --no-pager -p Id -p Result -p ExecMainCode -p ExecMainStatus \
    -- "${failed[@]}" | sed '/^$/d; s/^/  unit result: /' || true
  return 1
}
cmd_selftest() {
  local step out=/dev/console rc=0 msg=""
  step="$(boot_arg selftest /proc/cmdline)"
  check() {  # check <what> <command...>
    local what=$1; shift
    if "$@" >/dev/null 2>&1; then printf '  ok   %s\n' "$what" | tee "$out"
    else printf '  FAIL %s\n' "$what" | tee "$out"; rc=1; msg+="$what; "; fi
  }
  printf 'SDRBOX-SELFTEST %s: start\n' "$step" | tee "$out"
  selftest_limit /proc/cmdline
  case "$step" in
    boot)
      local user; user="$(live_user)"
      boot_metrics | tee "$out"
      check "sdrbox runs" sdrbox --version
      check "sdrdsp imports" python3 -c 'import sdrdsp'
      check "rtl_433 installed" command -v rtl_433
      check "multimon-ng installed" command -v multimon-ng
      check "readsb runs (ADS-B)" sh -c 'readsb --version 2>&1 | grep -qi readsb'
      check "ADS-B helpers find their libraries (airspy_adsb, bladeRF_adsb)" \
        sh -c '! ldd /usr/local/bin/airspy_adsb /usr/local/bin/bladeRF_adsb | grep -q "not found"'
      check "firmware tools (hackrf, airspy, bladeRF, dfu-util)" \
        sh -c 'command -v hackrf_spiflash && command -v airspy_spiflash && command -v bladeRF-cli && command -v dfu-util'
      check "sdrbox firmware list --offline" sh -c 'sdrbox firmware list --offline | grep -q bladerf-adsb'
      check "live medium mounted" mountpoint -q "$MEDIUM"
      check "live root filesystem" test -d "$LIVE_ROOT/etc"
      # SSH may still be starting when this runs (Ubuntu: socket activation),
      # so wait for it rather than checking once.
      check "SSH host keys made at boot" wait_for 90 test -s /etc/ssh/ssh_host_ed25519_key
      check "SSH listening (service or socket)" ssh_ready
      if ! ssh_up; then
        systemctl status --no-pager ssh.service ssh.socket sdr-ssh-hostkeys.service 2>&1 \
          | sed 's/^/  ssh: /' | tee "$out" || true
      fi
      check "no password hash for $user" no_hash "$user"
      check "root locked" locked root
      check "first-boot wizard enabled" systemctl is-enabled --quiet sdrbox-firstboot.service
      check "credentials unit ran" systemctl is-active --quiet sdr-live-credentials.service
      check "firewall on (LAN only)" systemctl is-active --quiet sdr-box-firewall.service
      check "GRUB packages for the installer" compgen -G "$DEBS/*/*.deb"
      check "sdrbox-live status" sdrbox-live status
      check "Vulkan GPU accelerator installed" test -f /usr/lib/sdrdsp/libsdrdsp-vk.so
      check "sdrdsp accel works (GPU or CPU fallback)" timeout 120 sdrdsp accel
      check "zram swap on" grep -q '^/dev/zram' /proc/swaps
      check "boot-time profile unit enabled, not failed" profile_unit_ok
      check "data disk udev rule" test -f /usr/lib/udev/rules.d/61-sdr-box-storage.rules
      check "data-disk helper does not offer the boot stick" sh -c '! sdrbox-live data-disk --list | grep -q "^/dev/vda"'
      check "live-only boot tuning active (apt timers masked)" sh -c 'systemctl show -P LoadState apt-daily.timer | grep -qxE "masked|not-found"'
      check "no automatic updates in the live session" sh -c 'for u in apt-daily-upgrade.timer unattended-upgrades.service; do [ "$(systemctl show -P LoadState $u)" = masked ] || exit 1; done'
      check "journal capped for the live session" test -f /run/systemd/journald.conf.d/zz-sdr-box-live.conf
      check "journal follows the data disk (link to /run/sdr-box-journal)" test -L /var/log/journal
      check "no hwdb/ldconfig rebuild at boot" sh -c '! systemctl is-active --quiet systemd-hwdb-update.service && ! systemctl is-active --quiet ldconfig.service'
      sdrbox --simulate demo serve --host 127.0.0.1 --port 18080 --no-autostart >/tmp/serve.log 2>&1 &
      local pid=$! ok=1
      for _ in $(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:18080/ && { ok=0; break; }; sleep 1; done
      kill "$pid" 2>/dev/null || true
      check "dashboard answers (simulated radios)" test "$ok" = 0
      check "dashboard runs without radios and offers to find some" wait_for 60 dashboard_without_radios
      systemctl is-active --quiet sdrbox.service || systemctl status --no-pager -n 20 sdrbox.service | sed 's/^/  sdrbox: /' | tee "$out" || true
      if ! selftest_units | tee "$out"; then rc=1; msg+="SDR box or SSH unit check failed; "; fi
      ;;
    toram)
      # Booted with toram: the whole root filesystem was copied to RAM, so the
      # stick could be pulled out now.
      boot_metrics | tee "$out"
      check "root filesystem served from RAM" toram_on
      check "sdrbox runs" sdrbox --version
      # The stick may be unmounted now; the installer must still know it.
      check "installer does not offer the boot stick" sh -c '! sdrbox-live install-candidates | grep -q "^/dev/vda|"'
      check "installer refuses the boot stick" sh -c '! sdrbox-live install --disk /dev/vda --yes-erase --no-reboot --profile none </dev/null'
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
    data-save)
      # A FAT disk labelled SDRBOX-DATA (/dev/vdc) holds recordings and the profile.
      check "data disk mounted on /srv/sdr" wait_mounted /srv/sdr
      check "data disk layout" test -d /srv/sdr/captures -a -d /srv/sdr/profiles -a -f /srv/sdr/.sdrbox-data
      check "sdr may write to it" runuser -u "$(live_user)" -- touch /srv/sdr/captures/selftest-capture.marker
      echo "# selftest-profile-marker" >> /etc/sdrbox/stations.yaml
      ln -sf /usr/share/zoneinfo/Europe/Zurich /etc/localtime; echo Europe/Zurich > /etc/timezone
      check "sdrbox storage save" sdrbox storage save
      check "boot profile on the disk" test -s /srv/sdr/profiles/sdrbox-profile.tar.gz
      check "persistence file on the data disk" sdrbox-live persistence --file /srv/sdr --size 512 --yes
      check "sdrbox storage eject" sdrbox storage eject
      ;;
    data-check)
      # A fresh RAM-only boot with the same disk: the profile comes back.
      check "data disk mounted on /srv/sdr" wait_mounted /srv/sdr
      check "recording from the last session still there" test -f /srv/sdr/captures/selftest-capture.marker
      check "profile applied at boot (stations)" grep -q selftest-profile-marker /etc/sdrbox/stations.yaml
      check "profile applied at boot (time zone)" grep -qx Europe/Zurich /etc/timezone
      check "profile marked applied" test -s /var/lib/sdrbox-profile/profile.applied
      check "persistence not used (RAM-only boot)" sh -c '! findmnt -rn -o TARGET | grep -q "^/run/live/persistence/"'
      check "installer does not offer the data disk" sh -c '! sdrbox-live install-candidates | grep -q "^/dev/vdb|"'
      check "data-disk helper lists the data disk" sh -c 'sdrbox-live data-disk --list | grep -q "|SDRBOX-DATA|"'
      check "installer refuses the data disk" sh -c '! sdrbox-live install --disk /dev/vdb --yes-erase --no-reboot --profile none </dev/null'
      ;;
    data-persist)
      check "persistence from the file on the data disk" persistence_on
      check "data disk mounted on /srv/sdr as well" wait_mounted /srv/sdr
      ;;
    install-bios|install-efi)
      # The live session's settings go to the installed system (--profile auto).
      echo "# install-profile-marker" >> /etc/sdrbox/stations.yaml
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
  install-candidates) need_root install-candidates; install_candidates ;;
  data-disk) cmd_data_disk "$@" ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 2 ;;
esac
