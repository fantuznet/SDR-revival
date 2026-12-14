#!/usr/bin/env bash
# Performance report of a live ISO from image/build-live.sh, as Markdown (for
# the GitHub job summary): sizes (ISO, root filesystem, initramfs), what takes
# the space, and, when self-test logs from scripts/ci/live-boot-test.sh are
# given, boot times and RAM use of a normal and a toram boot.
#
#   scripts/ci/live-perf-report.sh <image.iso> [selftest-boot.log [selftest-toram.log]]
#
# Needs xorriso and squashfs-tools; unmkinitramfs (initramfs-tools-core) for
# the initramfs breakdown, skipped without it.
set -euo pipefail
ISO="${1:?usage: live-perf-report.sh <image.iso> [selftest-boot.log [selftest-toram.log]]}"
BOOT_LOG="${2:-}"; TORAM_LOG="${3:-}"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
x() { xorriso -osirrox on -indev "$ISO" -extract "$1" "$2" >/dev/null 2>&1; }
mib() { awk -v b="$1" 'BEGIN{printf "%.0f", b/1048576}'; }

x /live/filesystem.squashfs "$W/fs.sq"
x /live/initrd.img "$W/initrd.img"
x /live/vmlinuz "$W/vmlinuz"
x /live/filesystem.size "$W/fs.size" || true
x /live/filesystem.comp "$W/fs.comp" || true

echo "### Live image: $(basename "$ISO")"
echo
echo "| What | Size |"
echo "|---|---:|"
echo "| ISO | $(mib "$(stat -c %s "$ISO")") MiB |"
echo "| Root filesystem, compressed ($(cat "$W/fs.comp" 2>/dev/null || echo ?)) | $(mib "$(stat -c %s "$W/fs.sq")") MiB |"
[[ -s "$W/fs.size" ]] && echo "| Root filesystem, unpacked | $(mib "$(cat "$W/fs.size")") MiB |"
echo "| Initramfs | $(mib "$(stat -c %s "$W/initrd.img")") MiB |"
echo "| Kernel | $(mib "$(stat -c %s "$W/vmlinuz")") MiB |"
echo

# Space by directory (unpacked sizes), two levels below /usr and /var.
unsquashfs -lls "$W/fs.sq" 2>/dev/null | awk '
  $1 ~ /^-/ {
    p = $NF; sub(/^squashfs-root\//, "", p); n = split(p, a, "/")
    if (a[1] == "usr" || a[1] == "var" || a[1] == "opt") d = a[1] "/" a[2] "/" (n > 3 ? a[3] : "")
    else d = a[1]
    sub(/\/$/, "", d); s[d] += $3
  }
  END { for (d in s) printf "%d %s\n", s[d], d }' | sort -rn | head -n 15 > "$W/dirs"
echo "<details><summary>Largest directories (unpacked)</summary>"
echo
echo "| Directory | MiB |"
echo "|---|---:|"
while read -r b d; do echo "| /$d | $(mib "$b") |"; done < "$W/dirs"
echo
echo "</details>"
echo

if command -v unmkinitramfs >/dev/null 2>&1 && unmkinitramfs "$W/initrd.img" "$W/ird" >/dev/null 2>&1; then
  echo "<details><summary>Initramfs content (unpacked)</summary>"
  echo
  echo "| Part | MiB |"
  echo "|---|---:|"
  {
    find "$W/ird" -type f -printf '%s %P\n' | awk '{
      p = $2
      if (match(p, /kernel\/x86\/microcode\//)) d = "CPU microcode"
      else if (match(p, /lib\/modules\/[^\/]+\/kernel\//)) {
        rest = substr(p, RSTART + RLENGTH); n = split(rest, a, "/")
        d = "kernel modules: " (n > 2 ? a[1] "/" a[2] : a[1])
      } else if (match(p, /lib\/firmware\//)) {
        rest = substr(p, RSTART + RLENGTH); n = split(rest, a, "/")
        d = "firmware: " (n > 1 ? a[1] : "(top level)")
      } else if (p ~ /udev\/hwdb\.bin$/) d = "udev hardware database"
      else d = "programs, libraries, scripts"
      s[d] += $1 }
      END { for (d in s) printf "%d\t%s\n", s[d], d }'
  } | sort -rn | head -n 15 | while IFS=$'\t' read -r b d; do echo "| $d | $(mib "$b") |"; done
  echo
  echo "</details>"
  echo
fi

[[ -n "$BOOT_LOG" && -f "$BOOT_LOG" ]] || exit 0
metric() {  # metric <log> <name>
  [[ -f "$1" ]] || { echo "-"; return; }
  local v; v="$(tr -d '\r' < "$1" | sed -n "s/^.*SDRBOX-METRIC $2=//p" | tail -n1)"
  echo "${v:--}"
}
echo "| Boot (QEMU/KVM, 2 CPUs, 4 GiB) | normal | toram |"
echo "|---|---:|---:|"
row() { echo "| $1 | $(metric "$BOOT_LOG" "$2") | $(metric "$TORAM_LOG" "$2") |"; }
row "Kernel + initramfs (live-boot, toram copy), s" kernel_initrd_s
row "Then to multi-user.target, s" userspace_s
row "Total to multi-user.target, s" to_multi_user_s
row "RAM in use after boot, MiB" mem_used_mib
row "Written to the RAM overlay, MiB" tmpfs_overlay_mib
row "Active units" units_started
row "VM wall time incl. self-test, s" vm_wall_s
echo
echo "<details><summary>Slowest units (normal boot)</summary>"
echo
echo "| Unit | s |"
echo "|---|---:|"
tr -d '\r' < "$BOOT_LOG" | sed -n 's/^.*SDRBOX-METRIC slow:\([^=]*\)=\(.*\)$/| \1 | \2 |/p' | awk '!seen[$0]++'
echo
echo "</details>"
echo
echo "<details><summary>Last units before multi-user.target (normal boot): what the boot waited for</summary>"
echo
echo "| Unit | active at, s |"
echo "|---|---:|"
tr -d '\r' < "$BOOT_LOG" | sed -n 's/^.*SDRBOX-METRIC late:\([^=]*\)=\(.*\)$/| \1 | \2 |/p' | awk '!seen[$0]++'
echo
echo "</details>"
