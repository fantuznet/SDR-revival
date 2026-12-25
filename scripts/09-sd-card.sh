#!/usr/bin/env bash
# SD-card low-write mode: an SD card (or eMMC) wears out from many small
# writes, and a Raspberry Pi runs from one. This keeps the busy writers in RAM
# and batches the rest. The Raspberry Pi images have it built in; any other
# box can run it too. Safe to re-run. Details: docs/raspberry-pi.md.
#
# Usage: sudo ./09-sd-card.sh [install]   turn it on (a reboot finishes it)
#        sudo ./09-sd-card.sh remove      back to the distribution defaults
#        ./09-sd-card.sh status           what is on, where the journal goes
#        sudo ./09-sd-card.sh journal-link
#                                         only the journal part: in RAM, and on
#                                         the USB data disk when one is plugged in
# Installed as /usr/bin/sdr-sd-card by the sdrbox package.
#
# What install does:
#   journal      in RAM (48 MB); kept on the USB data disk (SDRBOX-DATA) while
#                one is plugged in: /var/log/journal links to /run/sdr-box-journal
#   rsyslog      off (the journal already has everything)
#   /tmp         tmpfs
#   root fs      noatime, commit=60 (ext4 writes its journal once a minute)
#   page cache   dirty pages written after 60 s instead of 30 s
#   swap         no swap file on the card (zram only)
#   timers       apt lists refreshed weekly instead of twice a day, no man-db rebuild
# A power cut can lose up to about a minute of writes. Recordings, decoded
# messages and logs belong on a USB disk anyway: sudo sdrbox storage prepare.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

ROOT="${SDR_SD_ROOT:-}"   # tests and image builds: act on this tree instead of /
JOURNALD="$ROOT/etc/systemd/journald.conf.d/zz-sdr-box-sd-card.conf"
SYSCTL="$ROOT/etc/sysctl.d/60-sdr-box-sd-card.conf"
APT_TIMER="$ROOT/etc/systemd/system/apt-daily.timer.d/sdr-box-sd-card.conf"
SWAP_CONF="$ROOT/etc/rpi/swap.conf.d/sdr-box-sd-card.conf"
FSTAB="$ROOT/etc/fstab"
JLINK="$ROOT/var/log/journal"
JRUN=/run/sdr-box-journal
MARK="# sdr-box sd-card"

booted() { [[ -z "$ROOT" && -d /run/systemd/system ]]; }
sctl() { if [[ -n "$ROOT" ]]; then systemctl --root="$ROOT" "$@"; else systemctl "$@"; fi; }
unit_exists() {
  local u
  for u in "$ROOT"/{etc,usr/lib,lib}/systemd/system/"$1"; do [[ -e "$u" ]] && return 0; done
  return 1
}

journal_link() {
  [[ -L "$JLINK" && "$(readlink "$JLINK")" == "$JRUN" ]] && { ok "journal: already linked to $JRUN"; return; }
  if [[ -d "$JLINK" && ! -L "$JLINK" ]]; then
    booted && journalctl --relinquish-var 2>/dev/null || true
    if [[ -n "$(ls -A "$JLINK" 2>/dev/null)" ]] && booted; then
      # Keep what was logged so far, but never write there again.
      rm -rf "$JLINK.before-sd-card"
      mv "$JLINK" "$JLINK.before-sd-card"
      warn "old journal kept in /var/log/journal.before-sd-card (delete it when you no longer need it)"
    else
      rm -rf "$JLINK"
    fi
  fi
  mkdir -p "$(dirname "$JLINK")"
  ln -sfn "$JRUN" "$JLINK"
  ok "journal: in RAM; on the USB data disk while one is mounted (sdrbox storage)"
}

fstab_tune() {
  [[ -f "$FSTAB" ]] || { warn "no $FSTAB: root mount options unchanged"; return; }
  [[ -f "$FSTAB.sdr-box-orig" ]] || cp -p "$FSTAB" "$FSTAB.sdr-box-orig"
  awk -v OFS='\t' '
    /^[[:space:]]*#/ || NF < 4 { print; next }
    ($2 == "/" && $3 ~ /^ext[234]$/) || ($2 ~ /^\/boot(\/firmware)?$/ && $3 == "vfat") {
      n = split($4, o, ","); out = ""
      for (i = 1; i <= n; i++) {
        if (o[i] == "relatime" || o[i] == "strictatime" || o[i] == "atime") continue
        if ($3 != "vfat" && o[i] ~ /^commit=/) continue
        out = out (out == "" ? "" : ",") o[i]
      }
      if (out !~ /(^|,)noatime(,|$)/) out = out ",noatime"
      if ($3 != "vfat") out = out ",commit=60"
      $4 = out; print; next
    }
    { print }' "$FSTAB" > "$FSTAB.sdr-box-new"
  cat "$FSTAB.sdr-box-new" > "$FSTAB" && rm -f "$FSTAB.sdr-box-new"
  ok "root filesystem: noatime, commit=60 (from the next boot; original in /etc/fstab.sdr-box-orig)"
}

install_mode() {
  [[ -n "$ROOT" ]] || need_root
  info "Journal"
  install -d "$(dirname "$JOURNALD")"
  cat > "$JOURNALD" <<'EOF'
# SD-card low-write mode (scripts/09-sd-card.sh). Storage=auto: persistent
# only when /var/log/journal resolves, and it links to /run/sdr-box-journal,
# which `sdrbox storage` binds to the USB data disk while one is plugged in.
[Journal]
Storage=auto
RuntimeMaxUse=48M
SystemMaxUse=1G
ForwardToSyslog=no
EOF
  journal_link
  if unit_exists rsyslog.service; then
    sctl disable rsyslog.service >/dev/null 2>&1 || true
    booted && systemctl stop rsyslog.service syslog.socket 2>/dev/null || true
    ok "rsyslog off (the journal keeps everything)"
  fi

  info "Temporary files and page cache"
  if unit_exists tmp.mount; then
    sctl unmask tmp.mount >/dev/null 2>&1 || true
    sctl enable tmp.mount >/dev/null 2>&1 || true
  elif [[ -f "$ROOT/usr/share/systemd/tmp.mount" ]]; then
    install -m 0644 "$ROOT/usr/share/systemd/tmp.mount" "$ROOT/etc/systemd/system/tmp.mount"
    sctl enable tmp.mount >/dev/null 2>&1 || true
  else
    grep -q "^tmpfs[[:space:]]\+/tmp[[:space:]]" "$FSTAB" 2>/dev/null \
      || printf 'tmpfs\t/tmp\ttmpfs\tnosuid,nodev,size=25%%\t0\t0\t%s\n' "$MARK" >> "$FSTAB"
  fi
  ok "/tmp in RAM (from the next boot)"
  install -d "$(dirname "$SYSCTL")"
  cat > "$SYSCTL" <<'EOF'
# SD-card low-write mode (scripts/09-sd-card.sh): write dirty pages after a
# minute, so files rewritten often reach the card once instead of every time.
vm.dirty_writeback_centisecs = 1500
vm.dirty_expire_centisecs = 6000
EOF
  booted && sysctl -q -p "$SYSCTL" || true
  ok "page cache: dirty data written after 60 s"
  fstab_tune

  info "Swap and timers"
  if unit_exists dphys-swapfile.service; then
    booted && dphys-swapfile swapoff 2>/dev/null || true
    sctl disable dphys-swapfile.service >/dev/null 2>&1 || true
    ok "dphys-swapfile off (zram swap stays)"
  fi
  if [[ -d "$ROOT/etc/rpi" ]]; then
    install -d "$(dirname "$SWAP_CONF")"
    printf '# SD-card low-write mode: compressed RAM swap only, no swap file on the card.\n[Main]\nMechanism=zram\n' > "$SWAP_CONF"
    ok "rpi-swap: zram only (from the next boot)"
  fi
  if unit_exists apt-daily.timer; then
    install -d "$(dirname "$APT_TIMER")"
    printf '# SD-card low-write mode: refresh package lists weekly.\n[Timer]\nOnCalendar=\nOnCalendar=weekly\nRandomizedDelaySec=12h\n' > "$APT_TIMER"
    if package_installed unattended-upgrades; then ok "apt lists refreshed weekly (security updates follow by themselves within the week)"
    else ok "apt lists refreshed weekly (updates are yours to install: sudo apt upgrade)"; fi
  fi
  if unit_exists man-db.timer; then
    sctl disable man-db.timer >/dev/null 2>&1 || true
  fi
  booted && systemctl daemon-reload && systemctl restart systemd-journald || true
  ok "SD-card low-write mode on. Reboot to finish; then plug in a USB disk for recordings:"
  echo "    sudo sdrbox storage prepare /dev/sdX1 --format ext4 --yes"
}

remove_mode() {
  [[ -n "$ROOT" ]] || need_root
  rm -f "$JOURNALD" "$SYSCTL" "$APT_TIMER" "$SWAP_CONF"
  if [[ -L "$JLINK" ]]; then
    rm -f "$JLINK"; mkdir -p "$JLINK"
    booted && systemd-tmpfiles --create --prefix /var/log/journal 2>/dev/null || true
  fi
  if [[ -f "$FSTAB" ]]; then
    sed -i -e 's/,commit=60//' -e "/$MARK\$/d" "$FSTAB"
  fi
  unit_exists rsyslog.service && sctl enable rsyslog.service >/dev/null 2>&1 || true
  unit_exists dphys-swapfile.service && sctl enable dphys-swapfile.service >/dev/null 2>&1 || true
  unit_exists man-db.timer && sctl enable man-db.timer >/dev/null 2>&1 || true
  booted && systemctl daemon-reload && systemctl restart systemd-journald || true
  ok "SD-card low-write mode off (noatime kept; reboot to finish)"
}

status_mode() {
  local root_src
  root_src=$(findmnt -n -o SOURCE / 2>/dev/null || echo unknown)
  if [[ "$root_src" == /dev/mmcblk* ]]; then echo "system runs from:  SD card / eMMC ($root_src)"
  else echo "system runs from:  $root_src"; fi
  echo "low-write mode:    $([[ -f "$JOURNALD" ]] && echo on || echo off)"
  if [[ -L "$JLINK" ]]; then
    if findmnt -n "$JRUN" >/dev/null 2>&1; then echo "journal:           on the USB data disk"
    else echo "journal:           in RAM (no USB data disk)"; fi
  else
    echo "journal:           $([[ -d "$JLINK" ]] && echo on the system disk || echo in RAM)"
  fi
  echo "root options:      $(findmnt -n -o OPTIONS / 2>/dev/null || echo '?')"
  echo "/tmp:              $(findmnt -n -o FSTYPE /tmp 2>/dev/null || echo 'on the root filesystem')"
  echo "swap:              $(swapon --show=NAME --noheadings 2>/dev/null | tr '\n' ' ' || true)"
  if have sdrbox; then echo; sdrbox storage status 2>/dev/null || true; fi
}

case "${1:-install}" in
  install) install_mode ;;
  remove) remove_mode ;;
  status) status_mode ;;
  journal-link) [[ -n "$ROOT" ]] || need_root; journal_link ;;
  -h|--help) sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "unknown action: $1 (install, remove, status, journal-link)" ;;
esac
