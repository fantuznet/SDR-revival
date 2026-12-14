#!/usr/bin/env bash
# NVIDIA's driver for the GPU accelerator, on the branch that supports the
# card: 580 is the last one for Maxwell (GTX 745, 750, 900 series), Pascal
# and Volta; 590 and later do not load on them. Never the "-open" kernel
# modules on those cards (they need Turing or newer). Details: docs/nvidia.md.
#
#   Debian 13:    nvidia-kernel-dkms (550 from non-free, which this enables),
#                 nvidia-vulkan-icd, nvidia-smi, nvidia-persistenced
#   Ubuntu 26.04: ubuntu-drivers install nvidia:580 (signed modules, Secure
#                 Boot works), else nvidia-driver-580 / nvidia-headless-580
#   Both:         an apt pin that keeps 590+ away from Maxwell-Volta cards
#
# Usage: sudo ./08-nvidia.sh [--headless] [--yes]
#        ./08-nvidia.sh --dry-run | --check
#   --headless  only what compute needs (no X/Wayland driver): for a box
#               without a monitor on the NVIDIA card
#   --dry-run   print the plan for this card and distribution, change nothing
#   --check     exit 1 unless the driver is loaded, Vulkan-ready and pinned
# Kepler and Fermi cards have no packaged NVIDIA driver any more: the script
# says so and installs nothing. Reboot afterwards, then: sdrdsp accel
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
REPO="$(cd .. && pwd)"
PIN=/etc/apt/preferences.d/sdr-box-nvidia-legacy

mode=install; headless=0
for a in "$@"; do
  case "$a" in
    --headless) headless=1 ;;
    --dry-run)  mode=dry-run ;;
    --check)    mode=check ;;
    --yes)      export SDRBOX_YES=1 ;;
    -h|--help)  sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; exit 0 ;;
    *) die "Unknown option $a (see --help)" ;;
  esac
done

# Tests point these at fake files; on a real box they are the real ones.
if [[ -n "${SDR_OS_RELEASE:-}" ]]; then
  # shellcheck disable=SC1090
  . "$SDR_OS_RELEASE"; DISTRO="${ID:-unknown}"; CODENAME="${VERSION_CODENAME:-}"
else
  detect_distro
fi
NV_PRESENT=0; NV_GENERATION=""; NV_LAST_BRANCH=""; NV_NAME=""; NV_DRIVER=""; NV_MODULE=""; NV_MODULE_OPEN=0
if [[ -n "${SDR_NVIDIA_INFO:-}" ]]; then
  # shellcheck disable=SC1090
  . "$SDR_NVIDIA_INFO"
else
  # sdrdsp.gpuinfo: from the installed package, else from this checkout.
  info_out=$(python3 -m sdrdsp.gpuinfo --shell 2>/dev/null || PYTHONPATH="$REPO" python3 -m sdrdsp.gpuinfo --shell) \
    || die "could not run sdrdsp.gpuinfo (python3 missing?)"
  eval "$info_out"
fi

if [[ $NV_PRESENT != 1 ]]; then ok "No NVIDIA GPU on the PCI bus: nothing to do."; exit 0; fi
info "$NV_NAME: ${NV_GENERATION}, kernel driver ${NV_DRIVER:-none}${NV_MODULE:+, NVIDIA $NV_MODULE loaded}"

case "$NV_GENERATION" in
  fermi|kepler)
    warn "NVIDIA's last driver for this card (${NV_LAST_BRANCH}) is end of life and not packaged for Debian 13 or Ubuntu 26.04."
    warn "Nothing installed. sdrdsp uses Mesa's NVK if it lists the card (sdrdsp accel), else the CPU."
    exit 0 ;;
esac
legacy=0; [[ -n "$NV_LAST_BRANCH" ]] && legacy=1
branch="${NV_LAST_BRANCH:-}"

# ---------------------------------------------------------------- the plan
pkgs=(); ubuntu_drivers=""
case "$DISTRO" in
  debian)
    # The proprietary module (nvidia-kernel-dkms), never nvidia-open-kernel-dkms
    # on pre-Turing cards; headers for DKMS; the Vulkan ICD; tools.
    pkgs=(nvidia-kernel-dkms "linux-headers-$(dpkg --print-architecture 2>/dev/null || echo amd64)"
          nvidia-vulkan-icd nvidia-smi nvidia-persistenced)
    [[ $headless == 1 ]] || pkgs+=(nvidia-driver) ;;
  ubuntu)
    b="${branch:-580}"
    if [[ $headless == 1 ]]; then pkgs=("nvidia-headless-$b" "nvidia-utils-$b" "libnvidia-gl-$b")
    else pkgs=("nvidia-driver-$b"); fi
    ubuntu_drivers="ubuntu-drivers install nvidia:$b"
    [[ -z "$branch" ]] && ubuntu_drivers="ubuntu-drivers install" ;;
  *) die "Only Debian 13 and Ubuntu 26.04 are supported here (this is ${DISTRO})." ;;
esac

pin_text() {
  cat <<EOF
Explanation: sdr-box (scripts/08-nvidia.sh): this GPU's last NVIDIA driver
Explanation: branch is ${branch}; 590 and newer do not support it (docs/nvidia.md).
Package: *nvidia* libcuda* libnvcuvid* libnvoptix* libnvidia*
Pin: version 59*
Pin-Priority: -1

Package: *nvidia* libcuda* libnvcuvid* libnvoptix* libnvidia*
Pin: version [6-9]*
Pin-Priority: -1
EOF
}

secure_boot() { have mokutil && mokutil --sb-state 2>/dev/null | grep -qi 'SecureBoot enabled'; }
installed() { dpkg-query -W -f='${db:Status-Abbrev}' "$1" 2>/dev/null | grep -q '^ii'; }

if [[ $mode == dry-run ]]; then
  info "Plan for ${DISTRO} ${CODENAME}:"
  if [[ $DISTRO == debian ]]; then
    echo "  enable the non-free component in apt sources (if missing)"
  fi
  [[ -n "$ubuntu_drivers" ]] && echo "  $ubuntu_drivers   (fallback: apt-get install ${pkgs[*]})"
  [[ -z "$ubuntu_drivers" ]] && echo "  apt-get install ${pkgs[*]}"
  if [[ $legacy == 1 ]]; then echo "  write $PIN:"; pin_text | sed 's/^/    /'; fi
  echo "  enable sdrbox-gpu.service (persistence mode) if the sdrbox package is installed"
  echo "  then reboot, and check with: sdrdsp accel && sdrbox gpu status"
  exit 0
fi

if [[ $mode == check ]]; then
  bad=0
  if [[ -n "$NV_MODULE" ]]; then ok "NVIDIA driver $NV_MODULE loaded"; else fail "NVIDIA driver not loaded"; bad=1; fi
  if [[ $legacy == 1 && $NV_MODULE_OPEN == 1 ]]; then fail "open kernel modules on a pre-Turing card"; bad=1; fi
  if [[ $legacy == 1 && -n "$NV_MODULE" && ${NV_MODULE%%.*} -gt $branch ]]; then
    fail "driver $NV_MODULE is newer than the last branch for this card ($branch)"; bad=1
  fi
  if [[ $legacy == 1 ]]; then
    if [[ -f $PIN ]]; then ok "apt pin keeps 590+ away ($PIN)"; else fail "no apt pin ($PIN)"; bad=1; fi
  fi
  if have vulkaninfo && vulkaninfo --summary 2>/dev/null | grep -qi 'NVIDIA'; then ok "Vulkan sees the card"
  else fail "Vulkan does not list the NVIDIA card (nvidia-vulkan-icd / libnvidia-gl-${branch:-580})"; bad=1; fi
  exit "$bad"
fi

# ---------------------------------------------------------------- install
need_root
if [[ $legacy == 1 ]]; then
  info "Pinning NVIDIA packages below 590 (last branch for this card: $branch)"
  install -d /etc/apt/preferences.d
  pin_text > "$PIN"
fi
if [[ $DISTRO == debian ]]; then
  if ! grep -rqsE '(^Components:.*|^deb .*)\bnon-free\b' /etc/apt/sources.list /etc/apt/sources.list.d/; then
    info "Enabling the non-free component (NVIDIA's driver lives there)"
    [[ -f /etc/apt/sources.list.d/debian.sources ]] && \
      sed -i -E '/^Components:/{/ non-free( |$)/! s/$/ non-free/}' /etc/apt/sources.list.d/debian.sources
    [[ -f /etc/apt/sources.list ]] && \
      sed -i -E '/^deb .*debian/{/ non-free( |$)/! s/ main/ main non-free/}' /etc/apt/sources.list
  fi
  apt-get update -qq
  install_each "${pkgs[@]}"
  installed nvidia-kernel-dkms || die "nvidia-kernel-dkms did not install (is non-free enabled?)"
  if secure_boot; then
    warn "Secure Boot is on: enrol the DKMS signing key once, then reboot and confirm in the blue MOK screen:"
    warn "  sudo mokutil --import /var/lib/dkms/mok.pub"
  fi
else
  apt-get update -qq
  done_ud=0
  if have ubuntu-drivers; then
    # shellcheck disable=SC2086
    if $ubuntu_drivers; then done_ud=1; else warn "ubuntu-drivers failed; installing the packages directly"; fi
  fi
  [[ $done_ud == 1 ]] || install_each "${pkgs[@]}"
  [[ $headless == 1 ]] && install_each "libnvidia-gl-${branch:-580}"
  if [[ $legacy == 1 ]] && dpkg-query -W -f='${Package}\n' 'nvidia-dkms-*-open' 'linux-modules-nvidia-*-open-*' 2>/dev/null | grep -q .; then
    warn "Open kernel modules were installed; they do not drive this card. Removing them."
    apt-get purge -y -qq 'nvidia-dkms-*-open' 'linux-modules-nvidia-*-open-*' >/dev/null 2>&1 || true
    install_each "nvidia-dkms-$branch"
  fi
fi
if systemctl cat sdrbox-gpu.service >/dev/null 2>&1; then
  systemctl enable sdrbox-gpu.service >/dev/null 2>&1 || true
  ok "sdrbox-gpu.service enabled (persistence mode at boot; power limit in /etc/default/sdrbox-gpu)"
fi
ok "NVIDIA driver installed. Reboot, then check: sdrdsp accel && sdrbox gpu status && $0 --check"
