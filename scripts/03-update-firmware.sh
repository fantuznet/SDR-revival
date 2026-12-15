#!/usr/bin/env bash
# Firmware and FPGA updates, one device at a time, with a confirmation before
# anything is written. Run 02-check-devices.sh <device> first to see the
# current versions.
#
# For HackRF (stock or Mayhem) and Airspy, prefer `sdrbox firmware`: it
# downloads the vendor's release, checks its SHA-256, backs up the flash and
# refuses stock HackRF firmware over Mayhem (docs/firmware.md). For bladeRF,
# `sdrbox firmware flash bladerf-fx3` / `load bladerf-hosted` add Nuand's
# checksums, model checks and flash backups.
#
# Usage:
#   ./03-update-firmware.sh airspy  <airspy-firmware.bin>
#   ./03-update-firmware.sh bladerf-fx3   [bladeRF_fw.img]   (default: packaged image)
#   ./03-update-firmware.sh bladerf-fpga-flash [hostedx115.rbf] (optional: store FPGA in flash)
#   ./03-update-firmware.sh hackrf      (prints the PortaPack Mayhem procedure; writes nothing)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

what="${1:-}"; file="${2:-}"

case "$what" in
  airspy)
    [[ -f "$file" ]] || die "Give the firmware .bin from https://github.com/airspy/airspyone_firmware/releases (current: v1.0.0-rc10-6), or run: sdrbox firmware flash airspy"
    usb_present "$USB_AIRSPY" || die "Airspy not found on USB"
    airspy_info | grep -E 'Firmware|Serial' || true
    confirm "Write $(basename "$file") to the Airspy SPI flash?" || exit 1
    airspy_spiflash -w "$file"
    ok "Done. Unplug and replug the Airspy, then run ./02-check-devices.sh airspy"
    ;;

  bladerf-fx3)
    file="${file:-$(find /usr/share/Nuand/bladeRF -name 'bladeRF_fw*.img' 2>/dev/null | head -n1)}"
    [[ -f "$file" ]] || die "No FX3 image found. Install bladerf-firmware-fx3 or give a path."
    bladeRF-cli -e version | grep -iE 'firmware|FPGA' || true
    warn "Nuand recommends erasing a flash-stored FPGA image before an FX3 update (bladeRF-cli -L X)."
    confirm "Write FX3 firmware $(basename "$file") to the bladeRF?" || exit 1
    bladeRF-cli -f "$file"
    ok "Done. Unplug and replug the bladeRF, then run ./02-check-devices.sh bladerf"
    echo "If it no longer enumerates: see docs/firmware.md, section bladeRF recovery."
    ;;

  bladerf-fpga-flash)
    # Optional. Without this, libbladeRF loads /usr/share/Nuand/bladeRF/hostedx115.rbf
    # from the PC each time a program opens the board, which is the simpler setup.
    file="${file:-$(find /usr/share/Nuand/bladeRF -name 'hostedx115*.rbf' 2>/dev/null | head -n1)}"
    [[ -f "$file" ]] || die "No hostedx115.rbf found. Install bladerf-fpga-hostedx115 or give a path."
    confirm "Store $(basename "$file") in bladeRF flash for autoload (about 12 s at power-up)?" || exit 1
    bladeRF-cli -L "$file"
    ok "Stored. To undo: bladeRF-cli -L X"
    ;;

  hackrf)
    cat <<'EOF'
HackRF One with PortaPack: keep the Mayhem firmware.

Flashing stock HackRF firmware (hackrf_spiflash) would remove the PortaPack
screen and apps, so this script never does it.

To update Mayhem with checks (SHA-256, flash backup, confirmation):
  sdrbox firmware flash mayhem

Or by hand:
  1. Download the latest stable release (not nightly) from
     https://github.com/portapack-mayhem/mayhem-firmware/releases
  2. Follow the project's guide:
     https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware
     (copying the firmware to the SD card and flashing from the PortaPack,
      or hackrf_spiflash -w with the Mayhem .bin, both covered there)
  3. On the PortaPack, open the HackRF mode app; the PC then sees a normal
     HackRF. Run ./02-check-devices.sh hackrf
EOF
    ;;

  *) sed -n '2,12p' "$0"; exit 1 ;;
esac
