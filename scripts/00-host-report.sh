#!/usr/bin/env bash
# Report what this PC offers for the SDR box: CPU generation and instruction
# sets, memory, USB controllers and disks, with a rough host class from the
# plan doc ("CPU and host requirements"). Reads only; needs no root.
#
# Usage: ./00-host-report.sh
set -uo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

flags=$(grep -m1 '^flags' /proc/cpuinfo | cut -d: -f2)
has() { grep -qw "$1" <<<"$flags"; }
model=$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2 | xargs)
cores=$(nproc)
mem_gb=$(awk '/MemTotal/{printf "%.1f", $2/1048576}' /proc/meminfo)

info "CPU"
echo "  $model, $cores threads"
printf '  SSE4.1 %s  SSE4.2 %s  AVX %s  AVX2 %s\n' \
  "$(has sse4_1 && echo yes || echo no)" "$(has sse4_2 && echo yes || echo no)" \
  "$(has avx && echo yes || echo no)" "$(has avx2 && echo yes || echo no)"

if has avx2; then class="mid or latest generation: full plan at full rate"
elif has avx; then class="2nd or 3rd generation i5/i7: full plan, check USB 3 below"
elif has sse4_2; then class="1st generation i5/i7: all devices at reduced rates"
else class="Core 2 class: light receiver host only"; fi
ok "Host class: $class"

info "Memory"
echo "  $mem_gb GB"
awk -v m="$mem_gb" 'BEGIN{exit !(m < 7.5)}' && warn "Under 8 GB: Docker, OpenWebRX+ and SatDump together will be tight"

info "USB controllers"
if have lspci; then
  lspci | grep -i 'usb controller' | sed 's/^/  /'
  n_xhci=$(lspci | grep -ci 'xhci\|usb 3')
  n_ehci=$(lspci | grep -ci 'ehci\|usb2\|enhanced host')
  echo "  USB 3 (xHCI) controllers: $n_xhci   USB 2 (EHCI) controllers: $n_ehci"
  [[ $n_xhci -ge 1 ]] || warn "No USB 3 controller: bladeRF limited to about 8 to 10 MS/s; a PCIe USB 3 card fixes this"
else
  warn "lspci not installed (apt install pciutils)"
fi
info "USB tree (which device sits on which bus)"
lsusb -t 2>/dev/null | sed 's/^/  /'

info "Disks"
lsblk -d -o NAME,SIZE,ROTA,MODEL 2>/dev/null | awk 'NR==1{print "  " $0; next} {t=($3=="0")?"SSD":"HDD"; print "  " $0 "  (" t ")"}'
df -h / /srv 2>/dev/null | sed 's/^/  /'

info "Kernel and OS"
echo "  $(. /etc/os-release; echo "$PRETTY_NAME"), kernel $(uname -r)"
