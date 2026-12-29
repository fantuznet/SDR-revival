# Firmware notes for this hardware

| Device | Current | How | Never |
| --- | --- | --- | --- |
| Airspy R2 / Mini | v1.0.0-rc10-6 ([releases](https://github.com/airspy/airspyone_firmware/releases)) | `sdrbox firmware flash airspy` (or `scripts/03-update-firmware.sh airspy`) | Unplug while writing |
| Airspy HF+ Dual Port / Discovery | [R6.0.1](https://airspy.com/downloads/hfplus_changelog.txt) (offline reference, 2 December 2026) | [Identify the model](#airspy-hf-and-ranger), then follow Airspy's Windows instructions | Use the R2 or Mini image |
| Airspy Ranger | [Vendor information](https://airspy.com/airspy-ranger/) | Report only when identified by the host library | Assume an HF+ or Airspy One image fits |
| bladeRF FX3 (x40, x115, 2.0 micro) | v2.4.0 with libbladeRF 2.5 (Debian 13, Ubuntu 26.04), v2.6.0 with libbladeRF 2.6 ([FX3 images](https://www.nuand.com/fx3_images/)) | `sdrbox firmware flash bladerf-fx3` | Flash FX3 with an FPGA image stored in flash (`sdrbox firmware erase-autoload` first; `flash` refuses otherwise) |
| bladeRF FPGA, hosted | `hosted<size>.rbf` v0.16.0 with libbladeRF 2.6. With 2.5: v0.11.1 on a bladeRF 1, v0.15.3 on a 2.0 micro ([FPGA images](https://www.nuand.com/fpga_images/)) | libbladeRF loads it from the PC at every open (Debian 13 ships v0.14.0 in `/usr/share/Nuand/bladeRF/`, which [stops receiving on a bladeRF 1](#which-fpga-image-the-pc-loads)); `sudo sdrbox firmware install bladerf-hosted` puts a verified one where libbladeRF looks first ([below](#which-fpga-image-the-pc-loads)); `sdrbox firmware load bladerf-hosted` loads another version now (RAM) | Use an image of another size (`sdrbox firmware` refuses) |
| bladeRF FPGA, ADS-B | Nuand's `adsb<size>.rbf` (2021) | Loaded at runtime by the ADS-B station ([adsb.md](adsb.md#with-a-bladerf)), or `sdrbox firmware load bladerf-adsb` | Store it in flash (refused: every program would find a non-standard FPGA) |
| HackRF One + PortaPack | Mayhem latest stable, v2.4.0 at the time of writing ([releases](https://github.com/portapack-mayhem/mayhem-firmware/releases)) | `sdrbox firmware flash mayhem`, following Mayhem's [update guide](https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware) | Flash stock HackRF firmware: it removes the PortaPack UI (`sdrbox firmware` refuses without `--replace-mayhem`) |
| HackRF One, bare | Stock v2026.01.3 ([releases](https://github.com/greatscottgadgets/hackrf/releases)) | `sdrbox firmware flash hackrf`, following the [HackRF guide](https://hackrf.readthedocs.io/en/latest/updating_firmware.html) | Use a `.dfu` file with `hackrf_spiflash`, or a `.bin` with `dfu-util` |
| RTL-SDR V3, V4, NESDR | No firmware (the RTL2832U runs from ROM); EEPROM only | `sdrbox rtl-serial` for unique serials, `sdrbox rtl-eeprom` for the rest ([below](#rtl-sdr-the-eeprom)) | Write a full EEPROM image from another stick |

## `sdrbox firmware`: check and update

`sdrbox firmware` does what the vendors' support pages describe, with the
vendors' own tools (`hackrf_spiflash`, `airspy_spiflash`, `dfu-util`), and
adds the checks a box full of old radios needs. It never flashes on its own:
`status` and `fetch` write nothing to a radio, `install` writes only to the
PC, and `flash` asks you to type the radio's serial number first.

```sh
sdrbox firmware status              # model, revision, host tools, USB, installed firmware, latest release
sdrbox firmware list                # the catalogue below and each firmware's recent releases
sdrbox firmware list hackrf --limit 20   # older stock releases, to pick one with --tag
sdrbox firmware fetch mayhem        # download and verify only; prints the image path and SHA-256
sdrbox firmware flash mayhem --dry-run   # the exact commands and every warning, nothing written
sdrbox firmware flash mayhem --portapack H2   # PortaPack in HackRF mode first
sdrbox firmware backup airspy       # save sector zero and clock correction to disk, no device writes
sdrbox firmware flash airspy
sdrbox firmware calibrate airspy    # the clock correction stored in the Airspy, its clock source
sdrbox firmware backups             # flash backups taken before each write
sdrbox firmware restore ~/.cache/sdrbox/firmware/backups/hackrf-213a4e4f-20261215-061500.bin
sdrbox firmware recover             # HackRF DFU steps; --run loads stock firmware into RAM
sdrbox firmware list bladerf-hosted # bladeRF: catalogue of Nuand's FX3 and FPGA images
sdrbox firmware load bladerf-adsb   # bladeRF: FPGA image into RAM now (gone at power-off)
sudo sdrbox firmware install bladerf-hosted   # bladeRF: verified FPGA image where libbladeRF looks first (changes the PC, not the radio)
sdrbox firmware flash bladerf-fx3   # bladeRF: FX3 firmware to flash, after the serial is typed
sdrbox firmware erase-autoload      # bladeRF: remove an FPGA stored in flash (bladeRF-cli -L X)
sdrbox firmware recover bladerf     # bladeRF FX3 bootloader steps; --run loads FX3 into RAM
```

### The catalogue

| Name | Firmware | Source | Releases |
| --- | --- | --- | --- |
| `hackrf` | Stock HackRF firmware (Great Scott Gadgets), HackRF One and Pro | [greatscottgadgets/hackrf](https://github.com/greatscottgadgets/hackrf/releases) | Newest by default; any older one with `--tag` |
| `mayhem` | PortaPack Mayhem, stable | [portapack-mayhem/mayhem-firmware](https://github.com/portapack-mayhem/mayhem-firmware/releases) | Newest stable by default; older ones with `--tag` |
| `mayhem-nightly` | PortaPack Mayhem daily build | same | Newest `nightly-tag-YYYY-MM-DD`; untested, so it carries a warning |
| `airspy` | Airspy R2 / Mini | [airspy/airspyone_firmware](https://github.com/airspy/airspyone_firmware/releases) | Reviewed rc10-6 payload only |
| `bladerf-fx3` | bladeRF FX3 USB firmware, every model (v2.2.0+) | [Nuand FX3 images](https://www.nuand.com/fx3_images/) | v2.6.0, v2.4.0, v2.3.2 (v2.2.0 left out: Nuand's file and its published SHA-256 differ); default follows libbladeRF (below) |
| `bladerf-hosted` | bladeRF standard FPGA, x40, x115, xA4, xA5, xA9 | [Nuand FPGA images](https://www.nuand.com/fpga_images/) | v0.16.0, v0.15.3, v0.15.0, v0.14.0, and v0.11.1 for x40 and x115; `load` (RAM), `install` (the PC's copy) or `flash` (autoload) |
| `bladerf-adsb` | Nuand's ADS-B decoder FPGA, all five sizes | [Nuand/bladeRF-adsb](https://github.com/Nuand/bladeRF-adsb), files on nuand.com | One build (2021); `load` only; refused by FX3 firmware 2.5.0 and later ([adsb.md](adsb.md#with-a-bladerf)) |
| `bladerf-wiphy` | Nuand's bladeRF-wiphy 802.11 modem FPGA | [bladeRF-wiphy](https://www.nuand.com/bladeRF-wiphy/) | v0.15.3, v0.14.0; **2.0 micro xA9 only**, refused elsewhere; `load` only |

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
   serial, firmware and SHA-256). `restore` checks the digest and the radio
   identity. Airspy always requires the [full-sector backup](#airspy-one-backups).
   The `--no-backup` and `--any-radio` overrides are unavailable for Airspy.
9. **Your go-ahead.** Type the last 4 characters of the serial at the
   prompt, or pass `--confirm <serial end>` in a script. There is no
   `--yes`.

Then it runs the vendor's steps: `hackrf_spiflash -r` (backup), `-w`, `-R`
(reset) for HackRF and the PortaPack firmwares. The Airspy path includes
readback verification. After a successful update, reconnect the radio and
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
- **Airspy clock correction**: the Airspy keeps its own clock correction in
  flash, outside the firmware (below). `flash` reads it before and after the
  write. A changed or unreadable correction fails verification. The backup
  note includes the previous value and the original 12 bytes.

## Airspy One backups

Check the [Airspy model and reference guide](airspy-families.md) first.
Only recognised rc9 and rc10 builds, including their point releases, are
eligible for backup, restore or correction writes. Older builds may
return RAM instead of flash or use a different correction format.
[rc8 changed flash reads](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc8)
and [rc9 unified calibration](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc9).
The version string is a compatibility check. It cannot authenticate
the running firmware.

The [stock erase handler](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/airspy_m0/airspy_usb_req.c#L217-L223)
erases all 65,536 bytes of sector zero. The pinned rc10-6 image occupies
21,556 bytes. A backup the size of that image could miss 43,980 bytes of
the previous sector. For the model checks, `airspy_info` must report board
ID 0 and a full nonzero serial. Confirm the actual model on the enclosure.

- Save a standalone copy before any trial with `sdrbox firmware backup airspy`.
  Use `--serial` to choose the receiver and `--backup-dir` for the destination.
  The command reads the device and writes files only on the host.
- Before a planned update, stop stations and suspend automatic USB resets
  and power cycling. Use stable USB power. On R0/R2, programming and
  restore require `airspy_si5351c` to confirm the crystal is selected and
  no signal is detected on CLKIN, both at preview and just before writing.
  The external clock can also drive the processor and USB. Never remove
  a running reference. Plan cabling changes with the radio powered down.
  This check does not restrict reception or standalone backups. The Mini
  has no external clock input.
- Review the proposed update with `sdrbox firmware flash airspy --dry-run`.
  This reads the calibration and validates the image. It makes no backup
  and writes nothing to the receiver.
- By default the updater looks up the newest stable release. If the
  vendor ships a different image, it stops. To select the reviewed archive
  explicitly, use `--tag v1.0.0-rc10-6`. Downloads and local `--file`
  updates must both match the pinned stock `airspy_rom_to_ram.bin`.
  Supply the extracted image digest with `--sha256` for a local file.
  The wrapper `scripts/03-update-firmware.sh airspy <file.bin> <sha256>`
  now uses the same checks. The [stock archive](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc10-6)
  and its extracted image have **different** digests. The extracted rc10-6
  image SHA-256 is `0348c6ac750af7ca37d50dd21f2dc79751a4653b210ad3a648157d18313fac90`.
- After confirmation the updater reads the complete sector twice. It
  requires identical reads and saves the sector and JSON note before
  programming. It checks the entire programmed sector, including erased
  padding, and rereads the separate correction at `0x20000`. A failed
  verification stops the operation without an automatic retry.
- If the receiver still enumerates, review `sdrbox firmware backups` and
  `sdrbox firmware restore <backup.bin> --dry-run`. A restore needs the
  matching note, digest, board and serial, and takes a fresh backup first.
  It preserves the current clock correction. It does not program sector 2.
  Older short backups cannot reconstruct a complete sector. Keep both
  files safe. A digest stored alongside a file detects accidental changes,
  so use only backups you trust.
- **If writing or verification fails or is interrupted, keep the Airspy connected and contact Airspy support.**
  The normal restore needs a responding device and a readable current
  sector with a valid boot header. Code running from RAM may still answer
  USB requests after that header has been damaged. In that case or if the
  device disappears, use independent recovery through Airspy support.
  The [receiver performance plan](receiver-performance.md) explains the
  separate bench and recovery evidence needed for experimental firmware.

The [Airspy R2 lab](../firmware/airspy-r2/README.md) is a separate
source-only experiment. A lab version string identifies an unverified
model. The CLI reports it and refuses backup, flash, calibration and
restore. A supplied SHA-256 cannot authorise an experimental update.
The simulated recovery exercise has no connection to a physical receiver.

## Airspy HF+ and Ranger

Run `sdrbox firmware status --offline` with the receiver idle. Use `--json`
for the same report in scripts. Both old and new `airspyhf_info` formats
are supported. The tool reports its library version, the receiver's firmware
and the sample rates it advertises. On Linux a complete serial match links
the row to its USB port. If only USB is visible, check access permissions,
another application using the radio and the installed `airspyhf` tools.
A working vendor tool and an installed SoapyAirspyHF module are separate
requirements for diagnosis and streaming respectively.

The [vendor's part IDs](https://github.com/airspy/airspyhf/blob/2e2bf92e989fea791f5065caaa1d0a5b9e2c2919/libairspyhf/src/airspyhf.h#L81-L87)
distinguish Dual Port (1), Discovery (2) and Ranger (3). The USB product ID
alone cannot choose an updater. Confirm the label on the enclosure, record
the serial and current version, then check the instructions on the
[Dual Port](https://airspy.com/airspy-hf-plus/#firmware-updates) or
[Discovery](https://airspy.com/airspy-hf-discovery/#firmware-updates) page.
Airspy documents a separate recovery procedure for R1.00.00. Read the
instructions in the Windows package before starting. Afterward, recheck
the serial, version and rates. Treat the offline comparison as a dated
reference. Never downgrade on its account.

Ranger and unknown boards have no update recommendation. None of these
models can select an Airspy One image through `sdrbox firmware`. For a
[reported Discovery streaming problem](https://github.com/airspy/airspyhf/issues/68)
near a tuning limit, stop the stream before changing rate and test zero IF
where supported. Choose a rate actually listed by the receiver.

## Clock: reference lock and the Airspy's stored correction

`sdrbox firmware status` reports the evidence each idle receiver provides.

- **Airspy R2** uses a Si5351C clock chip. Firmware checks the input at
  power-up and selects its 10 MHz plan or its own 25 MHz crystal.
  A later signal can be present while the crystal remains selected.
  `airspy_si5351c` reads the selected inputs, initialization and loss
  flags. These registers cannot establish the actual input frequency.
- **HackRF** reports CLKIN signal presence through `hackrf_clock -i`.
  Stock firmware selects at stream start. A PortaPack can provide a
  signal from its own oscillator. Check the
  [source indicator and clock routing](clock-reference.md#checking-a-receiver-on-debian).
- **bladeRF**: Classic reads `print vctcxo_tamer` and `print smb_mode`
  together by serial. [J62 input](bladerf.md#when-to-use-j62) selects an
  external 38.4 MHz reference even if J71 is off. Neither mode confirms
  lock. The 2.0 micro reads `print clock_ref` and `print clock_sel`
  (REFIN/ADF4002 lock, clock input). Both require a loaded FPGA.

A radio in use by another program cannot be read; `status` then shows its
last reading and when it was taken ("last known 14:02:11: ..."). When the
stations file marks a radio `clock: external` and `status` finds it on its
crystal, a note says so (the same check `sdrbox calibrate ppm` makes by
measurement), and so does a radio marked `clock: internal` that runs on the
reference. `sdrbox clock` shows the same readings with the GPSDO's state from
gpsd: see [clock-reference.md](clock-reference.md) for what each reading can
and cannot tell.

### `sdrbox firmware calibrate airspy`

An Airspy R2 or Mini can store a clock correction in its own flash (12 bytes
at 0x20000, sector 2). At power-up the firmware applies it to the tuner's
reference, so **every program** that opens the Airspy (OpenWebRX+, SDR++,
readsb, airspy_adsb) gets a corrected frequency, with no ppm setting of its
own. It is ignored while the R2 runs on the external 10 MHz reference.

The examples below show separate options. The commands using `--ppm`,
`--clear` and `--from-log` without `--dry-run` request a persistent change.
Use a known reference for the carrier frequency shown.

```sh
sdrbox firmware calibrate airspy                    # stored correction and clock source
sdrbox firmware calibrate airspy --ppm -1.25        # store the crystal's whole error
sudo sdrbox clock                                  # check the R2 is using its crystal
sudo sdrbox calibrate ppm airspy --carrier 145.000M # measure against a known RF carrier
sudo sdrbox firmware calibrate airspy --from-log airspy --dry-run
sudo sdrbox firmware calibrate airspy --from-log airspy # stored value + latest measurement
sdrbox firmware calibrate airspy --clear            # erase it
```

The sign is the rtl_sdr one used everywhere in sdrbox (the stations file's
`ppm:`): positive when the crystal runs fast. `--from-log` adds the latest
logged residual to the stored correction. Use only a trusted local log.
For a new measurement, configure `clock: internal` and confirm the actual
clock before measuring. On the R2, run `sdrbox clock` or use **Clock
reference → Probe** and finish the measurement within ten minutes.
The receiver must have selected its own crystal. A Mini has no clock
selector. Probe and measure under the same account so the CLI can find
its saved reading.

The latest result must be a recent physical DAB+ or carrier measurement
for this receiver, taken after the stored correction. The log records a
digest of the detected serial for matching. Keep the log private. If a
reading is more than a day old, simulated, incomplete, from an external
clock or from an earlier log format, measure again. A later failed
reference check cannot authorise an older result. The R2 must still
report its crystal when applying the correction. An external reference
that appeared after startup can be present with the crystal selected.

After verifying a successful correction, **remove `ppm:` for that Airspy
from the stations file** to avoid applying the same correction twice.

Writing has the same guards as `flash`: the radio must be free, you type the
serial (or `--confirm`), `--dry-run` shows the change, and the previous value
is saved under the backups folder with the command that puts it back. Only
sector 2 is erased; the firmware refuses sectors 0 and 1, where it lives.
Debian and Ubuntu's airspy package (1.0.10) has no `airspy_calibrate`, so
sdrbox makes the same libairspy calls itself; reading uses
`airspy_spiflash -a 0x20000 -l 12`. Reconnect only after successful
verification. A stored correction affects all software using that receiver.
A raw GPSDO output must never go directly to the antenna input.

## RTL-SDR: the EEPROM

RTL-SDR sticks have no firmware to update. What they keep is a 256-byte
EEPROM: USB IDs, the manufacturer, product and serial strings, and a byte
of flags. `sdrbox rtl-serial` sets serials; `sdrbox rtl-eeprom` does the rest:

```sh
sdrbox rtl-eeprom                         # every stick: strings, serial, tuner, flags
sdrbox rtl-eeprom backup                  # save every EEPROM (image + .json note)
sdrbox rtl-eeprom bias on 0               # bias-tee always on at plug-in (Blog driver)
sdrbox rtl-eeprom bias off 0
sdrbox rtl-eeprom restore ~/.cache/sdrbox/firmware/backups/rtlsdr-00001090-20261216-153000.eeprom 0
```

- **Bias-tee always on** is the RTL-SDR Blog driver's use of the "IR
  endpoint" bit (byte 7, 0x02, cleared = on). With the
  [Blog librtlsdr](https://github.com/rtlsdrblog/rtl-sdr-blog) the stick
  powers its antenna input (4.5 V) whenever it is open and no program can
  switch it off. Debian's and Ubuntu's osmocom librtlsdr ignore the bit; then
  `rtl_biast -b 1` works per session. sdrbox writes the bit with whichever
  `rtl_eeprom` is installed (`-b` in the Blog build, `-i 0` in osmocom's).
  **Never** with an antenna that is a DC short (loop, folded dipole, many
  ADS-B antennas) on the stick itself: an LNA or filter that takes the power
  goes in between.
- **RTL-SDR Blog V4**: its driver checks the strings `RTLSDRBlog` /
  `Blog V4`; `rtl-eeprom` warns when an R828D stick carries other strings
  and prints the `rtl_eeprom -m … -p …` that puts them back.
- Every write saves the EEPROM first, asks for the stick's serial, and
  refuses with several sticks plugged in unless `--several` is given
  (indexes follow USB order). A failed write prints the `restore` command.

## bladeRF: FX3 firmware and FPGA images

A bladeRF has two layers. The **FX3 firmware** runs the USB controller and
lives in SPI flash; one image fits every bladeRF since v2.2.0. The **FPGA
image** (bitstream) is not stored by default: libbladeRF sends
`hosted<size>.rbf` from the PC each time a program opens the board, and it
is gone at power-off. So switching FPGA images is cheap and safe, and
`sdrbox firmware` prefers loading into RAM over writing flash.

What exists, as of December 2026 (Nuand publishes a SHA-256 for each
versioned file; sdrbox carries them):

- **hosted**, the standard image every SDR program expects. Five sizes:
  x40 and x115 (bladeRF 1), xA4, xA5, xA9 (bladeRF 2.0 micro).
- **adsb**, Nuand's ADS-B decoder: the FPGA demodulates 1090 MHz and
  corrects bit errors itself, and the small `bladeRF_adsb` program passes
  the decoded frames to readsb. Built for all five sizes; one 2021 build,
  unversioned, so sdrbox pins the files as downloaded on 2026-12-15.
- **wiphy**, Nuand's 802.11 (Wi-Fi) modem, for the 2.0 micro xA9 only. It
  needs Nuand's own Linux driver and transmits; sdrbox only lists and loads
  it, on an xA9.

Nothing else is published as a ready image. Nuand's repository can build
other variants (a "foxhunt" headless example for the 2.0 micro, your own
HDL), and those go through `--file` with `--sha256`. On a bladeRF 1 x115 the
real choices are hosted (pick a version) and ADS-B.

**Versions go together.** Nuand ships FX3, FPGA and libbladeRF as one
release: 2023.02 (libbladeRF 2.5, FPGA v0.15.x, FX3 v2.4.0) and 2025.10
(libbladeRF 2.6, FPGA v0.16.0, FX3 v2.6.0). Debian 13 and Ubuntu 26.04
package libbladeRF 2.5.0 (Nuand's 2024.05 snapshot). There sdrbox picks FX3
v2.4.0 by default, with FPGA v0.15.3 on a 2.0 micro and v0.11.1 on a
bladeRF 1 ([why](#which-fpga-image-the-pc-loads)), and says that newer ones exist. An image from a newer release
than the installed libbladeRF is refused unless you pass `--ignore-bundle`.
Hosted v0.14.0 to v0.15.3 also need FX3 v2.4.0 or later on the board, and
v0.16.0 needs v2.6.0. v0.11.1 needs v2.1.0 or later. The other way round, FX3
v2.5.0 and later accept only FPGA v0.16.0 and later (libbladeRF's own
compatibility tables). `flash` refuses an FPGA image that does not go with
the board's FX3 firmware, and `load` and `install` warn. Check every program that uses the radio before updating FX3.

### OpenWebRX+ and bladeRF updates

OpenWebRX+ has its own libbladeRF. FX3 v2.5.0 and later use larger USB
packets. In [issue 258](https://github.com/fantuznet/SDR-revival/issues/258)
the host had libbladeRF 2.6.0, but OpenWebRX+ had 2.4.1. Audio and the
waterfall worked while the receiver lost samples and logged false overflows.
Before moving to FX3 v2.6.0 and hosted v0.16.0, check that the container
also has libbladeRF 2.6.0 and a SoapySDR bladeRF module built against it.
The [OpenWebRX+ image override](openwebrx-devices.md#fewer-restarts)
keeps a locally rebuilt image in use across updates.

For a bladeRF assigned to a local OpenWebRX+ station, even a manual one,
`sdrbox firmware status` checks the installed Debian `libbladerf2` package
once in the running `openwebrx` container. This local check also runs with
`--offline`. It runs `dpkg-query` as an unprivileged user with a timeout.
It never starts the container or opens a radio inside it. A stopped container,
no Docker access or an unrecognised package gives an unknown version.
Package metadata cannot verify which library or SoapySDR module is loaded.

If the package is older or unknown and the current or proposed versions
pose this risk, `status` shows the host's choices but withholds upgrade
commands. In JSON, `openwebrx_libbladerf` is the version inferred from the
package, an empty string for unknown or `null` for an unrelated radio.
`flash`, `load` and `install` also warn before applying these images,
including in a dry run. The warning leaves the usual checks and flash
confirmation in place. A station matched by serial alone counts too.
Since `install` changes a shared file for a whole FPGA size, it also
considers configured radios that are currently unplugged.

### Which FPGA image the PC loads

libbladeRF loads the first `hosted<size>.rbf` it finds, in this order (its
`file_find` in `helpers/file.c`): the folder in `$BLADERF_SEARCH_DIR`, the
running program's folder, the current folder, `~/.config/Nuand/bladeRF/`,
`~/.Nuand/bladeRF/`, `<prefix>/etc/Nuand/bladeRF/`,
`<prefix>/share/Nuand/bladeRF/`, `/etc/Nuand/bladeRF/` and
`/usr/share/Nuand/bladeRF/`. `<prefix>` is `/usr` for the Debian and Ubuntu
packages and `/usr/local` for a build from source; sdrbox reads it from the
installed library.

Debian 13's `bladerf-fpga-hostedx115` package (0.2024.05-1) installs
`/usr/share/Nuand/bladeRF/hostedx115.rbf` with the SHA-256 of Nuand's
**v0.14.0**. Ubuntu 26.04's package installs the same file.

**A bladeRF 1 stops receiving with hosted v0.14.0 to v0.15.3.** The FPGA
counts one sample too many per packet. libbladeRF sees a gap after every
packet, and a fraction of a second later the stream ends. OpenWebRX+ and
every program that uses SoapySDR's default stream are affected. This was
measured on an x115 with v0.14.0 and v0.15.3, at USB 2 and USB 3
([issue 256](https://github.com/fantuznet/SDR-revival/issues/256)). Nuand's
changelog lists the repair for the bladeRF 1 in v0.16.0. sdrbox picks an image
that keeps receiving:

| libbladeRF | FX3 | Hosted image for x40 and x115 | Tested on the x115 |
| --- | --- | --- | --- |
| older than 2.6.0 (Debian 13, Ubuntu 26.04) | v2.4.0 | **v0.11.1** | up to 20 MS/s at USB 3 and 10 MS/s at USB 2, also in OpenWebRX+ |
| 2.6.0 | v2.6.0 | **v0.16.0** | up to 20 MS/s at USB 3, after rebuilding the SoapySDR bladeRF module for 2.6.0 |

The x40 file of v0.11.1 comes from the same page with its own checksum, but
no x40 was tested. `status` says when the PC's file is one of the affected
ones and prints the `install` command that replaces it. You can still choose
an affected image with `--tag`, and get a warning. Removing the override
exposes the distribution's v0.14.0 again. A bladeRF 2.0 micro is not affected.

```sh
sudo sdrbox firmware install bladerf-hosted --dry-run           # check the selection first
sudo sdrbox firmware install bladerf-hosted                     # install a suitable default
sudo sdrbox firmware install bladerf-hosted --remove --dry-run  # preview removal
sudo sdrbox firmware install bladerf-hosted --remove            # remove the override
```

`install` downloads the image, checks Nuand's SHA-256, and writes it to
`<prefix>/etc/Nuand/bladeRF/` (`/usr/etc/Nuand/bladeRF/` on Debian). That
folder comes before the distribution's copy, and no package owns it, so
updates leave it alone. It writes nothing to the radio: the board gets the
new image the next time a program opens it with an empty FPGA, so after a
replug or power cut. The same version rules apply as for `load`: an image
newer than the installed libbladeRF's release needs `--ignore-bundle`, and an
FX3 firmware that is too old gets a warning.

`scripts/01-install.sh` does this for the x115 whenever sdrbox is installed,
so the live and Raspberry Pi images carry the override too. It runs
`sdrbox firmware install bladerf-hosted --size x115 --if-needed`, which
leaves an image alone unless it is missing or one of the affected ones, and
works without a radio plugged in. Add `--dry-run` to see only what it would
decide. An image you chose yourself, v0.16.0 for example, stays.
`scripts/uninstall.sh --packages` removes the override. The images of
release 0.23.0 and earlier do not have it: run the `install` command above
once on those.

**A bladeRF 1 can't show which hosted build it runs.** Nuand's bladeRF 1
FPGA reports version 0.14.0 for v0.14.0, v0.15.0 and v0.15.3: its
`fpga_version.h` stayed at 0.14.0 until the 2025.10 release, where it became
0.16.0. Only the 2.0 micro's number follows the release. So `bladeRF-cli`
and `sdrbox firmware status` show FPGA 0.14.0 on an x115 even after a
successful `load` of v0.15.3. `status` therefore names the PC's file and its
version by SHA-256, for example:

```text
  FPGA 0.11.1 (loaded by the PC)  hosted image for this board and libbladeRF: v0.11.1
  PC's hosted image: /usr/etc/Nuand/bladeRF/hostedx115.rbf = v0.11.1 (Nuand SHA-256)
```

It suggests `install` when that file is older than the image chosen above,
when it is one that stops receiving, or when there is no file at all. `status` looks
in the folders of the user who runs it, so a station user's own
`~/.config/Nuand/bladeRF/` is not seen; the program's folder and the current
folder are not checked either.

**Checks before anything runs**, on top of the general ones above:
`bladeRF-cli -p` and `-e info -e version` give the serial, the FPGA size
(which image fits), the FX3 and FPGA versions, whether the FPGA came from
flash, the USB speed and the libbladeRF version. Refused: an FPGA image of
another size, wiphy on anything but an xA9, ADS-B or wiphy into flash, an
FX3 older than v2.2.0 on a 2.0 micro (it would enumerate as a bladeRF 1),
an FX3 update over firmware older than v1.5.3 (Nuand says to use the
bootloader then), an FX3 update while an FPGA is stored in flash (Nuand
recommends erasing it first: `sdrbox firmware erase-autoload`), and a
board a program holds open. FX3 firmware older than v2.3.1 cannot say whether
the FPGA came from flash. The FX3 update then only warns: if the board shows
an old FPGA version that is not the one installed on the PC, it is probably
stored in flash, so run `erase-autoload` first. `sdrbox firmware status`
says the same when the FPGA version is not the one the PC's file reports.

**Flash writes** (`flash bladerf-fx3`, `flash bladerf-hosted` for autoload,
`erase-autoload`) need the serial typed, like every other write. Before
each, sdrbox reads the calibration region and the region it is about to
replace into backups (`bladeRF-cli -e "flash_backup <file> cal|fw|fpga115"`;
`erase-autoload` saves the FPGA region only), with a `.json` note; `sdrbox firmware restore <backup>` writes one back with
`flash_restore`. The calibration region (FPGA size, VCTCXO trim) is never
written. A stored FPGA makes the board configure itself at power-up (about
12 s for an x115); only a bladeRF without a PC needs that.

An x115 FPGA region is 14080 flash pages, and `bladeRF-cli` logs every one.
sdrbox shows that as one line for each 10 % and does not depend on how much
the tool prints. `bladeRF-cli` also exits 0 when a `flash_backup`,
`flash_restore` or `recover` command fails, so sdrbox reads its error text and
checks each backup before it writes: the file's own SHA-256, its region, and
that the flash was read to the end. If a backup fails, nothing is written and
the file is renamed to `.bin.incomplete`, which `backups` does not list. A
`.bin` without its `.json` note comes from a run of an older version that
stopped. `sdrbox firmware backups` says whether that file is intact; prefer a
new backup, because an intact file can still come from an incomplete read.
These checks were tested with a simulated `bladeRF-cli`; the run on a real x115
is [issue 241](https://github.com/fantuznet/SDR-revival/issues/241).

**Interruptions wait for a write.** Ctrl-C, `kill` and a closed terminal or
dropped SSH session stop a backup at once. While a radio's flash is being
written (bladeRF, HackRF or Airspy) sdrbox says that it is not stopping,
lets the vendor tool finish, and only then ends. There is no fixed time limit
either: a step is stopped only after 10 minutes without a log line (5 minutes
for a HackRF or Airspy). Steps longer than 10 seconds print how long they
took. `kill -9`, a power cut or a pulled cable still interrupt a write; the
recovery steps below are for that.

## bladeRF recovery

A bladeRF is hard to brick: if the FX3 firmware in flash is bad, the FX3
falls back to its USB bootloader (`04b4:00f3`). `sdrbox firmware recover
bladerf` prints Nuand's steps: short J64 pins 1-2 (bladeRF 1) or J6 pins 1-2
(2.0 micro), plug in, remove the jumper, then `sdrbox firmware recover
bladerf --run` loads the verified FX3 image into RAM (`bladeRF-cli -e
"recover <bus> <address> <image>"`, after you type `BOOT`), and `sdrbox
firmware flash bladerf-fx3` writes it to flash. Nuand's
[FX3 upgrade guide](https://github.com/Nuand/bladeRF/wiki/Upgrading-bladeRF-FX3-Firmware)
has photos of the jumpers.

## HackRF recovery

The NXP ROM ID `1fc9:000c` is also used by Airspy. Identify the physical
HackRF and disconnect other DFU devices before using any HackRF recovery
tool. **Never use this command for an Airspy.**

If the identified HackRF is in DFU mode, follow the HackRF
[firmware guide](https://hackrf.readthedocs.io/en/latest/updating_firmware.html)
DFU section, then re-flash Mayhem. `sdrbox firmware recover` prints the
steps; `sdrbox firmware recover --run` loads the verified stock
`hackrf_one_usb.dfu` into RAM with `dfu-util` (after you type `DFU`), so that
`sdrbox firmware flash mayhem` can write the flash.
