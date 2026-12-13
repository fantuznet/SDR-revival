# Firmware notes for this hardware

| Device | Current | How | Never |
| --- | --- | --- | --- |
| Airspy R2 | v1.0.0-rc10-6 ([releases](https://github.com/airspy/airspyone_firmware/releases)) | `scripts/03-update-firmware.sh airspy <file.bin>` | Unplug while writing |
| bladeRF x115 FX3 | from package `bladerf-firmware-fx3` | `scripts/03-update-firmware.sh bladerf-fx3` | Flash FX3 with an FPGA image stored in flash (erase with `bladeRF-cli -L X` first) |
| bladeRF x115 FPGA | `hostedx115.rbf` from package `bladerf-fpga-hostedx115` | Loaded by libbladeRF from `/usr/share/Nuand/bladeRF/` on open; optional flash storage via `03-update-firmware.sh bladerf-fpga-flash` | Use an x40 or xA4/xA9 image |
| HackRF One + PortaPack | Mayhem latest stable (stock HackRF firmware is at [v2026.01.x](https://github.com/greatscottgadgets/hackrf/releases); Mayhem follows it) ([releases](https://github.com/portapack-mayhem/mayhem-firmware/releases)) | Mayhem's own update guide; `03-update-firmware.sh hackrf` prints it | Flash stock HackRF firmware: it removes the PortaPack UI |
| RTL-SDR V3, NESDR | No firmware; EEPROM only | `rtl_eeprom -d <index> -s <serial>` to set unique serials | Write a full EEPROM image from another stick |

## bladeRF recovery

If the bladeRF stops enumerating after an FX3 update, Nuand documents a
recovery boot (jumper J64 on bladeRF 1) followed by `bladeRF-cli --recover`.
Follow the current [FX3 upgrade guide](https://github.com/Nuand/bladeRF/wiki/Upgrading-bladeRF-FX3-Firmware)
rather than this summary.

## HackRF recovery

If the HackRF shows up as `1fc9:000c` (DFU mode), follow the HackRF
[firmware guide](https://hackrf.readthedocs.io/en/latest/updating_firmware.html)
DFU section, then re-flash Mayhem.
