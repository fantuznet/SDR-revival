# Firmware notes for this hardware

| Device | Current | How | Never |
| --- | --- | --- | --- |
| Airspy R2 / Mini | v1.0.0-rc10-6 ([releases](https://github.com/airspy/airspyone_firmware/releases)) | `sdrbox firmware flash airspy` (or `scripts/03-update-firmware.sh airspy <file.bin>`) | Unplug while writing |
| Airspy HF+ family | Airspy's changelog ([hfplus_changelog.txt](https://airspy.com/downloads/hfplus_changelog.txt)) | Report only (`sdrbox firmware status`); Airspy's Windows flasher, through Airspy support | Flash from this box |
| bladeRF x115 FX3 | from package `bladerf-firmware-fx3` | `scripts/03-update-firmware.sh bladerf-fx3` | Flash FX3 with an FPGA image stored in flash (erase with `bladeRF-cli -L X` first) |
| bladeRF x115 FPGA | `hostedx115.rbf` from package `bladerf-fpga-hostedx115` | Loaded by libbladeRF from `/usr/share/Nuand/bladeRF/` on open; optional flash storage via `03-update-firmware.sh bladerf-fpga-flash` | Use an x40 or xA4/xA9 image |
| HackRF One + PortaPack | Mayhem latest stable, v2.4.0 at the time of writing ([releases](https://github.com/portapack-mayhem/mayhem-firmware/releases)) | `sdrbox firmware flash mayhem`, following Mayhem's [update guide](https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware) | Flash stock HackRF firmware: it removes the PortaPack UI (`sdrbox firmware` refuses without `--replace-mayhem`) |
| HackRF One, bare | Stock v2026.01.3 ([releases](https://github.com/greatscottgadgets/hackrf/releases)) | `sdrbox firmware flash hackrf`, following the [HackRF guide](https://hackrf.readthedocs.io/en/latest/updating_firmware.html) | Use a `.dfu` file with `hackrf_spiflash`, or a `.bin` with `dfu-util` |
| RTL-SDR V3, NESDR | No firmware; EEPROM only | `rtl_eeprom -d <index> -s <serial>` to set unique serials | Write a full EEPROM image from another stick |

## `sdrbox firmware`: check and update

`sdrbox firmware` does what the vendors' support pages describe, with the
vendors' own tools (`hackrf_spiflash`, `airspy_spiflash`, `dfu-util`), and
adds the checks a box full of old radios needs. It never flashes on its own:
`status` and `fetch` write nothing to a radio, and `flash` asks you to type
the radio's serial number first.

```sh
sdrbox firmware status              # installed versions, Mayhem or stock, latest releases
sdrbox firmware fetch mayhem        # download and verify only; prints the image path and SHA-256
sdrbox firmware flash mayhem --dry-run   # the exact commands, nothing written
sdrbox firmware flash mayhem        # PortaPack in HackRF mode first
sdrbox firmware flash airspy
sdrbox firmware recover             # HackRF DFU steps; --run loads stock firmware into RAM
```

What it checks before writing:

1. **The radio.** It reads `hackrf_info`, `airspy_info`, `airspyhf_info` and
   `lsusb`. With several radios of one kind connected, pick one with
   `--serial` (the end of the serial is enough).
2. **Mayhem or stock.** Stock HackRF releases report a `YYYY.MM.N`
   version; Mayhem's HackRF mode reports its own (`v2.x.y`, or `n_YYMMDD`
   for nightlies). Stock firmware over Mayhem, or over a version it cannot
   recognise, is refused unless you pass `--replace-mayhem`.
3. **The file.** Only the latest stable release (or `--tag`) from the
   vendor's GitHub releases, never a nightly. The download must match the
   SHA-256 GitHub publishes for the asset and the pin kept in
   `sdrbox/src/sdrbox/firmware.py`; a release with neither (such as an Airspy
   release not pinned yet) needs `--sha256` with a value you checked
   yourself. A local image (`--file`) always needs `--sha256`. The weekly
   [Firmware pins](../.github/workflows/firmware-pins.yml) run downloads
   every pinned file again and warns when a newer release is out.
4. **A backup.** The current flash is read into
   `~/.cache/sdrbox/firmware/backups/` first (`--no-backup` skips it). The
   downloads stay in `~/.cache/sdrbox/firmware/<target>/<tag>/`.
5. **Your go-ahead.** Type the last 4 characters of the serial at the
   prompt, or pass `--confirm <serial end>` in a script. There is no
   `--yes`.

Then it runs the vendor's steps: `hackrf_spiflash -r` (backup), `-w`, `-R`
(reset) for HackRF and Mayhem; `airspy_spiflash -r … -l <size>` and `-w` for
the Airspy. Unplug and replug the radio afterwards and run
`sdrbox firmware status` again.

Notes per radio:

- **Mayhem**: the image is `firmware/firmware_hackrf.bin` from the release's
  `FIRMWARE_mayhem_<version>.zip` (the zip also holds the HackRF Pro and
  PortaRF builds, which are never picked). After flashing, copy the
  matching `COPY_TO_SDCARD_hackrf_…` zip of the same release to the
  PortaPack's SD card: external apps only run with firmware of the same
  version. Mayhem includes the HackRF firmware, so
  nothing else needs flashing.
- **HackRF CPLD**: only firmware older than 2021.03.1 needs a separate CPLD
  update (`hackrf_cpldjtag`). Current firmware, stock or Mayhem, loads the
  CPLD itself at every power-up.
- **HackRF r9 and newer** need HackRF tools of 2023.01.1 or later; Mayhem's
  guide reports broken older distribution packages for r9.
- **Airspy R2 and Mini** use the same image (`airspy_rom_to_ram.bin` from the
  release zip, the one `airspy_spiflash.bat` writes on Windows). The Mini
  runs it, but gains less from rc10-6's clock changes (no Si5351).
- **Airspy HF+ / Discovery / Dual**: shown by `status`, never flashed. Airspy
  ships the flasher for Windows and asks owners to update through support.

## bladeRF recovery

If the bladeRF stops enumerating after an FX3 update, Nuand documents a
recovery boot (jumper J64 on bladeRF 1) followed by `bladeRF-cli --recover`.
Follow the current [FX3 upgrade guide](https://github.com/Nuand/bladeRF/wiki/Upgrading-bladeRF-FX3-Firmware)
rather than this summary.

## HackRF recovery

If the HackRF shows up as `1fc9:000c` (DFU mode), follow the HackRF
[firmware guide](https://hackrf.readthedocs.io/en/latest/updating_firmware.html)
DFU section, then re-flash Mayhem. `sdrbox firmware recover` prints the
steps; `sdrbox firmware recover --run` loads the verified stock
`hackrf_one_usb.dfu` into RAM with `dfu-util` (after you type `DFU`), so that
`sdrbox firmware flash mayhem` can write the flash.
