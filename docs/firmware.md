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
sdrbox firmware status              # model, revision, host tools, USB, installed firmware, latest release
sdrbox firmware list                # the catalogue below and each firmware's recent releases
sdrbox firmware list hackrf --limit 20   # older stock releases, to pick one with --tag
sdrbox firmware fetch mayhem        # download and verify only; prints the image path and SHA-256
sdrbox firmware flash mayhem --dry-run   # the exact commands and every warning, nothing written
sdrbox firmware flash mayhem --portapack H2   # PortaPack in HackRF mode first
sdrbox firmware flash airspy
sdrbox firmware backups             # flash backups taken before each write
sdrbox firmware restore ~/.cache/sdrbox/firmware/backups/hackrf-213a4e4f-20261215-061500.bin
sdrbox firmware recover             # HackRF DFU steps; --run loads stock firmware into RAM
```

### The catalogue

| Name | Firmware | Source | Releases |
| --- | --- | --- | --- |
| `hackrf` | Stock HackRF firmware (Great Scott Gadgets), HackRF One and Pro | [greatscottgadgets/hackrf](https://github.com/greatscottgadgets/hackrf/releases) | Newest by default; any older one with `--tag` |
| `mayhem` | PortaPack Mayhem, stable | [portapack-mayhem/mayhem-firmware](https://github.com/portapack-mayhem/mayhem-firmware/releases) | Newest stable by default; older ones with `--tag` |
| `mayhem-nightly` | PortaPack Mayhem daily build | same | Newest `nightly-tag-YYYY-MM-DD`; untested, so it carries a warning |
| `airspy` | Airspy R2 / Mini | [airspy/airspyone_firmware](https://github.com/airspy/airspyone_firmware/releases) | Newest by default |

Havoc, Mayhem's predecessor by furrtek, is not in the catalogue: its archived
repository publishes no releases. If you have a Havoc image, write it with
`sdrbox firmware flash mayhem --file havoc.bin --sha256 <its SHA-256>` (same
steps, same guards).

Switching between them is one `flash` each way: `flash mayhem` puts Mayhem
on (over stock or a nightly), `flash mayhem-nightly` tries
a daily build, and `flash hackrf --replace-mayhem` goes back to stock on a
bare HackRF. Every write keeps a backup, and `restore` puts it back.

Each archive holds images for several boards; `--board` picks one, and its
default comes from `hackrf_info`: `one` (HackRF One, with or without a
PortaPack), `pro` (HackRF Pro), `portarf` (PortaRF, Mayhem only). All
PortaPack models (H1, H2, H2+, H4M) run the same Mayhem image.

### What it checks before writing

1. **The radio and its model.** It reads `hackrf_info` (board ID, hardware
   revision r1 to r10, host tools version), `airspy_info` (board ID, R0/R2 or
   Mini, library version), `airspyhf_info`, `lsusb`, and sysfs (USB port,
   hubs in between, link speed). With several radios of one kind connected,
   pick one with `--serial` (the end of the serial is enough).
2. **Hardware fit.** Refused: images for another board (a HackRF Pro image
   on a One, or the reverse); boards other than the HackRF One and Pro
   (Jawbreaker, rad1o: do those by hand); an Airspy that is not board ID 0;
   stock releases older than the board revision supports (r9 needs 2023.01.1,
   r10 is held to 2024.02.1); Mayhem older than v2.0.0 on a PortaPack H4M. The PortaPack model cannot be seen
   over USB: give it with `--portapack` to get the PortaPack checks.
3. **Host tools.** Refused when the HackRF tools are older than the board
   revision needs (r9: 2023.01.1); a warning when they predate 2021.03.1.
4. **Not in use.** Refused when any program holds the radio open (sdrbox
   stations, OpenWebRX+, a decoder): `status` shows who. Stop them first, from
   the dashboard or with `sudo systemctl stop sdrbox`.
5. **Power and link.** A warning when the radio is not on USB 2 high speed
   (480 Mbit/s) or sits behind a hub, and, for a PortaPack H2+ or H4M, to
   charge the battery or keep USB power on: a power cut mid-write needs DFU
   recovery.
6. **Mayhem or stock.** Stock HackRF releases report a `YYYY.MM.N`
   version; Mayhem's HackRF mode reports its own (`v2.x.y`, or `n_YYMMDD`
   for nightlies). Stock firmware over Mayhem, or over a version it cannot
   recognise, is refused unless you pass `--replace-mayhem`.
7. **The file.** From the vendor's GitHub releases only. The download must
   match the SHA-256 GitHub publishes for the asset and/or the pin kept in
   `sdrbox/src/sdrbox/firmware.py`; a release with neither (older releases
   uploaded before GitHub kept digests) needs `--sha256` with a value you checked yourself. A local image
   (`--file`) always needs `--sha256`. The weekly
   [Firmware pins](../.github/workflows/firmware-pins.yml) run downloads
   every pinned file again, unpacks the newest nightly and the previous
   stable release, and warns when a newer release is out.
8. **A backup.** The current flash is read into
   `~/.cache/sdrbox/firmware/backups/` first, with a `.json` note (radio,
   serial, firmware, SHA-256); `--no-backup` skips it. `restore` checks the
   note's SHA-256 and that the serial matches (`--any-radio` to override).
9. **Your go-ahead.** Type the last 4 characters of the serial at the
   prompt, or pass `--confirm <serial end>` in a script. There is no
   `--yes`.

Then it runs the vendor's steps: `hackrf_spiflash -r` (backup), `-w`, `-R`
(reset) for HackRF and the PortaPack firmwares; `airspy_spiflash -r … -l
<size>` and `-w` for the Airspy. Unplug and replug the radio afterwards and
run `sdrbox firmware status` again.

### Notes per radio

- **Mayhem**: the image is `firmware/firmware_hackrf.bin` from the release's
  `FIRMWARE_mayhem_<version>.zip` (`firmware_hpro.bin` and
  `firmware_portarf.bin` with `--board pro` / `portarf`). After flashing,
  copy the matching `COPY_TO_SDCARD_hackrf_…` zip of the same release to the
  PortaPack's SD card: external apps only run with firmware of the same
  version. Mayhem includes the HackRF firmware, so nothing else needs
  flashing.
- **HackRF CPLD**: only firmware older than 2021.03.1 needs a separate CPLD
  update; `flash hackrf --tag <older>` prints the `hackrf_cpldjtag` step.
  Current firmware, stock or Mayhem, loads the CPLD itself at every
  power-up.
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
