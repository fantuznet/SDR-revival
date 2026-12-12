# shellcheck shell=bash
# Shared helpers for the SDR box scripts. Sourced, not run.

SDRBOX_LOG_DIR="${SDRBOX_LOG_DIR:-/var/log/sdr-box}"

c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_dim=$'\e[2m'; c_off=$'\e[0m'
[[ -t 1 ]] || { c_ok=; c_warn=; c_err=; c_dim=; c_off=; }

info()  { printf '%s==>%s %s\n' "$c_dim" "$c_off" "$*"; }
ok()    { printf '%s[ OK ]%s %s\n' "$c_ok" "$c_off" "$*"; }
warn()  { printf '%s[WARN]%s %s\n' "$c_warn" "$c_off" "$*"; }
fail()  { printf '%s[FAIL]%s %s\n' "$c_err" "$c_off" "$*"; }
die()   { fail "$*"; exit 1; }

need_root() { [[ $EUID -eq 0 ]] || die "Run this with sudo."; }
have()      { command -v "$1" >/dev/null 2>&1; }

confirm() {
  # confirm "Question?"  -> returns 0 on yes. SDRBOX_YES=1 skips the prompt.
  [[ "${SDRBOX_YES:-0}" == 1 ]] && return 0
  local reply
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy]$ ]]
}

# USB vendor:product IDs for the hardware in this box.
USB_RTLSDR="0bda:2838"      # RTL-SDR Blog V3 and NooElec NESDR (RTL2832U)
USB_AIRSPY="1d50:60a1"      # Airspy R2
USB_HACKRF="1d50:6089"      # HackRF One (stock firmware or Mayhem HackRF mode)
USB_HACKRF_DFU="1fc9:000c"  # HackRF in DFU recovery mode
USB_BLADERF1="2cf0:5246"    # bladeRF 1 (x40 / x115)
USB_BLADERF1_OLD="1d50:6066" # bladeRF 1 with very old FX3 firmware

usb_present() { lsusb -d "$1" >/dev/null 2>&1; }
