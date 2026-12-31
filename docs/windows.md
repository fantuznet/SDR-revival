# sdrbox and sdrdsp on Windows

For Windows 10 and 11 (x64): sdrbox, the dashboard, sdrdsp, GNU Radio 3.10,
SoapySDR and the drivers and tools for the RTL-SDR, Airspy, Airspy HF+, HackRF and bladeRF,
a POSIX shell (MSYS2 sh, dd) for the decoder pipelines, and the decoders that
publish official Windows builds. As a setup program, or as a zip that runs
without installing.

Linux stays the main platform (the box, the live USB images, the Pi). The
Windows version is for a laptop in the field, a shack PC that already runs
Windows, or trying sdrbox before setting up the Linux box.

## Install

Each [release](https://github.com/fantuznet/SDR-revival/releases/latest) has
both, each with a `.sha256` file ([how to check a download](release-integrity.md#verify-a-download)):

| File | For |
| --- | --- |
| `sdrbox-windows-x64-<version>-setup.exe` | most people: Start menu entries, updates, an uninstaller |
| `sdrbox-windows-x64-<version>.zip` | a USB stick, or a PC where nothing may be installed: unzip it anywhere, everything stays in that folder |

1. **Run the setup program.** It installs for you alone and needs no
   administrator rights. Windows may say that it protected your PC, because the
   file is not signed yet
   ([#352](https://github.com/fantuznet/SDR-revival/issues/352)): compare the
   checksum, then choose *More info > Run anyway*.
2. **Radio drivers.** Plug the radios in and leave **Set up the radio drivers**
   ticked on the last page. Windows asks once for administrator rights.
   See [below](#radio-drivers).
3. **Dashboard.** On the Windows PC, open `http://127.0.0.1:8080` if the browser
   does not open automatically. Press
   **Find radios**: it writes a first station for each radio and starts them.

With the zip, double-click `radio-drivers.cmd`, then `sdrbox-dashboard.cmd`. The
first start takes half a minute to a minute, because it fixes the paths of the
bundled Python for the folder it is in (`conda-unpack`). Moving the folder later is fine; delete
`python\.unpacked` to have it fixed again.

To try it without radios: `sdrbox-dashboard.cmd --simulate demo`.

### Start menu

| Entry | What it does |
| --- | --- |
| SDR box dashboard | starts the stations and shows the dashboard; a second click shows the one that runs. Close its window to stop |
| Radio drivers | gives plugged-in radios the driver they need, also for a radio you buy later |
| SDR box command prompt | `sdrbox`, `sdrdsp`, `SoapySDRUtil`, `rtl_test`, `hackrf_info`, `bladeRF-cli` and the decoders |
| Stations, logs and recordings | your files, in `%LOCALAPPDATA%\sdrbox` |

The setup program says what SDR box asks online by itself, and can turn that off
([privacy.md](privacy.md)). It can also put the dashboard on the desktop, and start it when
you sign in to Windows (in a minimized window, without opening the browser).
It does not run while nobody is signed in: Windows then has no session for it.

### Update and uninstall

Run the newer setup program. It closes a running dashboard with its decoders,
replaces the program and leaves your stations, settings and recordings alone.

Uninstall from *Settings > Apps*. It asks whether to delete your stations and
recordings too; the answer it suggests is no.

For many PCs: `...-setup.exe /VERYSILENT /TASKS=desktop,signin`, and the same with
`unins000.exe /VERYSILENT` in the program's folder, which then keeps the files.

From the zip to the setup program: copy the folders inside `data\` to
`%LOCALAPPDATA%\sdrbox`.

## Radio drivers

Windows reaches a radio through a generic USB driver, WinUSB. An Airspy, an
Airspy HF+ and a HackRF ask for it themselves. An RTL-SDR comes up as a TV receiver or without
a driver, and a bladeRF without one.

```text
sdrbox drivers                   what is plugged in, and whether it is ready
sdrbox drivers install           give the radios that need it WinUSB
sdrbox drivers restore SERIAL    let Windows choose the driver again
```

`install` picks the WinUSB driver that Windows itself carries and Microsoft
signed, for the radios on sdrbox's list and no other device. It downloads
nothing and adds no certificate. The **Radio drivers** entry runs it, the
dashboard's health check names a radio that still needs it, and so does
`sdrbox devices`.

- One driver per radio at a time. Programs that need another one, such as a TV
  program for an RTL-SDR stick, no longer see the radio; `restore` brings the
  old driver back. SDR# and SDR++ use WinUSB too.
- A driver installed with Zadig stays in use: there is nothing to do.
- If a radio still is not ready after unplugging and plugging it in, use
  [Zadig](https://zadig.akeo.ie) (*Options > List All Devices*, choose the
  radio, **WinUSB**, *Install Driver*). For an RTL-SDR that is "Bulk-In, Interface
  (Interface 0)". Please tell us in an
  [issue](https://github.com/fantuznet/SDR-revival/issues) with the output of
  `sdrbox drivers`.

CI runs all of this against a made-up RTL-SDR in Windows' device list: Windows
binds its driver to it and lets go again. One real RTL-SDR (R820T tuner) has
been through it, on Windows 11 on 2026-12-26: it had no driver before, was ready
eight seconds after the permission question and lost no samples in 20 s at
2.4 MS/s. The other radios are still to do ([#336](https://github.com/fantuznet/SDR-revival/issues/336)).

## First stations

**Find radios** runs `sdrbox setup --firstboot` for the radios that answer. Each gets
stations for the decoders that run on Windows: sensors (rtl_433 on 433.92 MHz),
aircraft (1090 MHz), ships (AIS-catcher) and APRS (Dire Wolf); a bladeRF without
an XB-200 only the first two, because it starts at 300 MHz. The sensors run on the first radio, the
others wait for **Start**. Change them on the dashboard, in
`etc\sdrbox\stations.yaml`. After plugging in another radio run `sdrbox setup`
again: it adds that one and
[keeps what you wrote](../sdrbox/README.md#running-setup-again).

## Where files go

sdrbox names its files the Linux way. On Windows the same tree sits under one
folder, `SDRBOX_ROOT`: `%LOCALAPPDATA%\sdrbox` with the setup program, `data\`
next to the launchers with the zip.

| Linux | In that folder |
| --- | --- |
| `/etc/sdrbox/stations.yaml` | `etc\sdrbox\stations.yaml` |
| `/etc/sdrbox/token` | `etc\sdrbox\token` |
| `/etc/sdrdsp/clear-traffic.toml` | `etc\sdrdsp\clear-traffic.toml`, the permanent switch for [clear calls](clear-traffic.md#on-windows) |
| `/var/lib/sdrbox/messages.db` | `var\lib\sdrbox\messages.db` |
| `/var/log/sdr-box/health.log` | `var\log\sdr-box\health.log` |
| `/srv/sdr` (recordings) | `srv\sdr` |

A Linux path in the stations file means the same: `cache_dir: /var/lib/sdrbox/tle`
is `var\lib\sdrbox\tle` in that folder. A path with a drive letter is used as it is.
The folder can move, for example on a USB stick that gets another letter: `sdrbox fleet join`
also writes the key of a paired box the Linux way (up to 0.25.0 with its drive letter, so
change that `key_file` or pair again after a move).

For a backup stop the dashboard and copy that folder: stations, settings, keys, messages and
recordings are all in it. `sdrbox backup` is for Linux.

Up to 0.23.0 the message and reception databases were in `C:\var\lib\sdrbox`
instead. The dashboard moves them here at its next start, unless this folder has
its own already.

Set `SDRBOX_ROOT` yourself to keep them elsewhere. Without the launchers
(sdrbox installed with pip) the default is `%LOCALAPPDATA%\sdrbox`.

## What works

CI checks all of this on a Windows runner without radios. With a real one there
is a record of one RTL-SDR on Windows 11, on 2026-12-26. These worked:

- the setup program, its update of an older copy, the driver step and **Find radios**;
- FM reception, and sensors: eight messages in five minutes, 22 to 31 dB over the noise;
- starting, stopping and switching between the sensor, aircraft, ship and APRS stations;
- aircraft, with an antenna for 1090 MHz: three times five minutes without a lost sample, and
  a station for an hour without a restart. That was 135,744 messages from 65 aircraft with
  83 % of one core of a Ryzen 5 3500U, and its memory did not grow (213 MB at the end);
- the dashboard beside it: 105 MB, 2 % of one core;
- watching a Debian box on the [Fleet page](fleet.md), with a copy of its message log;
- the [network watch](network-watch.md) in 40 slices of 10 s from 146 to 470 MHz, without a lost
  sample: seven TETRA cells and more than ten DMR channels read, with the aircraft antenna. The
  stick was 67 ppm off, and the watch lost its correction at every change of slice until 0.25.0
  ([#460](https://github.com/fantuznet/SDR-revival/issues/460));
- the live spectrum at 2.4 MS/s for a minute without a gap, and the radio free again
  after it is closed;
- Ctrl-C in the dashboard's window, also after an APRS station.

The ship and APRS stations ran only briefly. An Airspy, an [HF+](airspy-hf.md), a HackRF and a bladeRF have not been tried on Windows
([#336](https://github.com/fantuznet/SDR-revival/issues/336), [docs/bringup.md](bringup.md) applies).

| Part | Windows | Notes |
| --- | --- | --- |
| sdrbox jobs, leases, supervisor, health | yes | a stop is a Ctrl-Break, then whatever is left of the station is ended, also when only part of it obeyed (a Windows job object holds all its programs). They end with sdrbox too |
| Dashboard, API, message store, schedules | yes | listens on 127.0.0.1 unless you pass `--host 0.0.0.0`; a network listener also needs a login token (`sdrbox token`) and `--ssl-certfile`/`--ssl-keyfile`, or it refuses to start |
| sdrdsp (rx, record, multi, spectrum, invent, gadgets, weak, TDOA) | yes | GNU Radio 3.10 from conda-forge |
| SoapySDR: RTL-SDR, Airspy, Airspy HF+, HackRF, bladeRF | yes | WinUSB with `sdrbox drivers` ([above](#radio-drivers)) |
| Driver tools (`rtl_test`, `hackrf_info`, `airspy_info`, `airspyhf_info`, `bladeRF-cli`) | yes | |
| Decoder pipelines (`rtl_fm \| multimon-ng`) | yes | run by the bundled MSYS2 `sh` |
| Decoders with official Windows builds | yes | rtl_433, multimon-ng, Dire Wolf, AIS-catcher, dump1090 (Windows port); pinned in `packaging/windows/decoders.json`. `THIRD-PARTY.txt` in the bundle lists the parts with their licences and sources, also the libraries that a decoder brings along |
| Dire Wolf (APRS) | yes, with a sound card | Dire Wolf for Windows insists on an output device: the bundle's config names the first sound card (`ADEVICE stdin 0`); it plays nothing of its own and keys nothing (with [`kiss_port`](../sdrbox/README.md#aprs-packets-for-other-programs) another program can make it play packets). CI has no sound card, so it is not decoded there |
| Sensors (rtl_433) and ships (AIS-catcher) | yes, on every radio (the HF+: ships only) | on an Airspy, an HF+, a HackRF or a bladeRF they get a slice of the band from sdrdsp, as on Linux ([how](#samples-for-the-decoders)) |
| Aircraft (ADS-B) | yes, on every radio but the HF+ | sdrdsp decodes them instead of readsb and serves no Beast port, so nothing feeds other maps or sites ([how](#aircraft)) |
| Recorder stations (`run: recorder`) | yes | `sdrdsp record` instead of `record-iq.sh`: the same kind of file, in `srv\sdr\recordings\<station>`; one that a schedule started is in `recordings\<schedule>` |
| [Amateur satellites and the ISS](amateur-satellites.md) | yes | recorded, decoded and planned as on Linux; gr-satellites is not in the bundle |
| [Clear DMR and TETRA calls](clear-traffic.md#on-windows), text messages | yes | sound needs a voice decoder that you build yourself, as on Linux: [`sdrdsp calls codecs`](clear-traffic.md#sound) fetches a compiler for it and deletes it again |
| TX page and `sdrdsp tx-test` | yes | same allowlist, guard and audit log |
| [Edge IQ](edge-iq.md), [station cgroups](station-limits.md), [private backup socket](security.md#dashboard-backups) | no | These services use Linux facilities |
| OpenWebRX+ | no | Linux and Docker; Docker Desktop cannot pass USB radios through reliably |
| ACARS (acarsdec) | no | no Windows build |
| readsb, dump1090-fa | no | no Windows builds. A station with either runs sdrdsp's decoder. The Windows port of `dump1090` is there to run by hand (it serves its own map) |
| GNU Radio Companion (`gnuradio-companion`, `grcc`) | yes | with an accented letter in the folder's path, as in a user name, it needs the short names that Windows keeps on its own drive; on a drive without them choose a folder without such letters. The rest of SDR box works in any folder |
| Firmware flashing (`sdrbox firmware`) | not yet | the vendor tools are in the bundle (`hackrf_spiflash`, `bladeRF-cli`) |
| Kiosk, data disk, profiles, `sdrbox tune`, GPU installer, firewall | no | Linux system integration; the dashboard's System page shows free space and says the rest is Linux only (backups too) |
| `sdrbox doctor`, the report for an issue | yes, also with the button on the System page | without the parts about the kernel, packages and services. Its first lines say the commit that the download was built from (`build.txt`) |
| Starting by itself | when you sign in | an option of the setup program; with the zip, a shortcut to `sdrbox-dashboard.cmd --no-open` in `shell:startup` |

## Samples for the decoders

rtl_433 and AIS-catcher for Windows open their standard input as text: the
first byte 0x1A in the samples ends it. On Linux sdrbox pipes samples into
them. On Windows `python -m sdrdsp.winpipe` starts the decoder, gives it a named
pipe instead of standard input and copies the samples there unchanged. It adds
a small copy and no decoding of its own. CI decodes a made-up sensor and
made-up ships through it.

Dire Wolf reads its input properly, but on Windows it keeps its text until 4 KB have
come together, and on a quiet channel a packet would wait for hours. The same
helper starts it so that it takes its output for a screen and writes each packet at once.

## Aircraft

An aircraft station has the same lines in the stations file as on Linux
(`run: decoder`, `decoder: readsb`). On Windows it starts `sdrdsp adsb`, a Mode S
decoder in Python that writes the same `aircraft.json`, so the
[map page](traffic-map.md), the feed, the 3D reception map and the comparison of
receivers work as usual.

- `gain:` is the radio's gain as sdrdsp takes it: dB, on an Airspy a step from 0
  to 21. Without it an RTL-SDR gets 49.6 dB, close to an airport use less. `rate:`
  may be 2.4M to 12M; without it each radio uses a rate that suits it.
- Several stations do not merge into one Beast stream for tar1090 or a feeder.
  The box's own map shows them together.
- It leaves out what readsb also does: Mode A/C, MLAT, and coarse TIS-B positions. What a ground
  station repeats (TIS-B, ADS-R) is marked as such and never counts for the antenna.
- **A place from one message.** A position comes in two halves, and a weak aircraft often gets only
  one of them through. One is enough near the aircraft's own last place, or for an aircraft up to
  5000 ft, which cannot be far away. Of an aircraft whose speed is known, two different halves
  may be up to a minute apart, when both agree within 3 km. On real signals the gain is small:
  two recordings of ten minutes near an airport gave 4,451 places instead of 4,393. None was off
  its track, and 8 of 44 aircraft had their first place about 3 s earlier. It should help most
  where few messages come through: on made-up traffic of which one message in a hundred arrived,
  aircraft had a place in 81 % of their minutes instead of 15 %, and none of 90,000 places was
  wrong. A count with weak aircraft and with aircraft on the ground is still to come
  ([#464](https://github.com/fantuznet/SDR-revival/issues/464)).
- **Aircraft on the ground** get a place, speed and heading too, and the GPS height is reported
  beside the pressure altitude.
- **Weak messages** are read along the phase of their carrier, where only half of the noise
  counts. The preamble is looked for against the noise of all samples, whatever phase it
  has: some aircraft send it with another one than the data.
- **Steady carriers** near 1090 MHz are taken out first. Reference clocks of 10 MHz have
  their 109th harmonic there, and so do other devices. One that is as strong as all the
  noise costs nothing then.
- **Wrong bits** are looked for among those where pulse and pause were almost equal: up to
  three, and up to four in messages of an aircraft that the antenna heard in the last
  minute, because its address is no guess then. What a repaired message says counts only if
  it fits the aircraft: the address must be known or come twice (the first one is kept and
  counts then too), and the altitude and position must be near the last ones.
- **Answers to radars** carry no address of their own, so they count for known aircraft only.
  One whose altitude or squawk is far from the last one counts when it comes twice. A
  repaired one must say what the aircraft said before.
- All of that comes from the antenna alone. Nothing is asked online.
- One process does it all. When it needs more than half a core and the PC has four or more,
  two helper processes start and read the samples in turn. They end with the station. A PC that
  still cannot keep up leaves the weakest messages out for a minute, then for longer, and says
  so in the station's log.
- An aircraft is shown from its second message on, as with readsb.

How it compares, on made-up signals at 2.4 MS/s in 8 bits, of 400 messages with a position
and 400 answers to radars (2026-12-26):

| Over the noise | sdrdsp | [dump1090x](https://github.com/CharlesBaud/dump1090x) | FlightAware's dump1090 11.1 |
| --- | --- | --- | --- |
| 11 dB | 400 and 396 | 398 and 362 | 211 and 131 |
| 10 dB | 400 and 390 | 393 and 292 | 92 and 80 |
| 9 dB | 397 and 354 | 375 and 176 | 23 and 24 |
| 8 dB | 368 and 281 | 301 and 78 | 2 and 6 |

Both others ran with `--fix`. On real signals, an RTL-SDR with an antenna for 1090 MHz on
the same day, three recordings of a minute each. All messages, and in brackets those of
DF 17 and 18, which carry the positions:

| | sdrdsp | dump1090x | dump1090x, steady carrier taken out for it |
| --- | --- | --- | --- |
| First place of the antenna | 12534 (1906) | 6291 (1262) | 7987 (1715) |
| Second place | 7749 (1350) | 5069 (1118) | 5621 (1230) |
| Second place, weaker carrier | 6143 (730) | 3742 (641) | 3880 (658) |

- A reference clock near by sent that carrier, with up to 61 % of all the noise, and about
  10 % in the last row.
- sdrdsp had positions of 26, 19 and 11 aircraft, dump1090x at best of 25, 17 and 12.
- About a third of sdrdsp's messages had a repaired bit. Of the repaired positions, 448
  could be compared with the aircraft's track, and none was off it. Where both decoders read
  a message of DF 17 or 18 or an answer at the same moment, it was always the same.
- Four recordings played backwards, over four minutes, gave no message that would be counted.
- sdrdsp needs far more computing: dump1090x takes 3 s for a minute of these signals.

The measurements are in [#413](https://github.com/fantuznet/SDR-revival/issues/413) and
[#336](https://github.com/fantuznet/SDR-revival/issues/336). On Linux readsb stays the
decoder, unless the station asks for [this one](adsb.md#with-the-boxs-own-decoder). By hand, on
any system:

```text
sdrdsp adsb rtlsdr                       what the radio hears, listed on Ctrl-C
sdrdsp adsb file:capture.sigmf-meta      the same from a recording
```

## How it is built

`packaging/windows/build.ps1` runs on the GitHub `windows-2025` runner
(workflow `windows.yml`):

1. A conda environment from `packaging/windows/environment.yml`, all from
   conda-forge (the same packages radioconda uses).
2. sdrbox pip-installed into it, then packed relocatable with conda-pack.
3. sdrdsp, the flowgraphs and the examples into `app\`; the decoders into
   `bin\`, every download checked against its pinned
   sha256.
4. Zipped with 7-Zip, and compiled into the setup program with
   [Inno Setup](https://jrsoftware.org/isinfo.php) from
   `packaging/windows/setup.iss`.

`packaging/windows/exclude.txt` lists what stays out: files that only serve to
compile software. OpenBLAS replaces Intel's MKL, which was the largest part.

`packaging/windows/check_setup.ps1` installs, updates over a running dashboard and
uninstalls, and checks what is left each time. The final uninstall reports
its exit code and elapsed time. A nonzero exit or a program folder still
present after 60 seconds fails the check. The report includes up to 40
remaining entries, running program names and recent uninstall log lines.
`packaging/windows/smoke.ps1` unzips the zip into a folder with spaces and an
accented letter and checks it from there: the launchers, GNU Radio imports, the
four SoapySDR modules, the driver tools and the driver step (`check_drivers.py`),
a shell pipeline, every decoder, the dashboard in demo mode,
and the sdrdsp test suite with the bundled Python (with `--durations=15`,
so the slowest tests and their times are in the log). The headless playback
test in `tests/test_grc.py` gives the cold start of the freshly unpacked
bundle (interpreter, GNU Radio and Qt imports, Qt application) 300 s on
Windows and 120 s elsewhere, and the graph run itself 60 s; a failure names
the stage it stalled in with a timeline. The job named
"sdrbox tests (Windows)" runs the sdrbox suite on plain Windows Python.

On Linux nothing changes: `sdrbox.paths.native()` returns Linux paths as
they are and `sdrbox.oscompat` uses sessions and `killpg` as before.

## winget

`winget install` does not know SDR box yet
([#353](https://github.com/fantuznet/SDR-revival/issues/353)). It installs what
[microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs) describes, in
three small files for each version. The release workflow writes them after it has
published a version: the job **Prepare the winget manifests** shows them on its
summary page and keeps them for 90 days as the artifact
`winget-manifests-vX.Y.Z`. To make them again:

```sh
python3 packaging/windows/winget.py --date 2026-01-31 --out winget \
  https://github.com/fantuznet/SDR-revival/releases/download/vX.Y.Z/sdrbox-windows-x64-X.Y.Z-setup.exe \
  <the SHA-256 in the .sha256 file next to it>
```

A maintainer submits them with their own GitHub account. Their checks run the
setup program through SmartScreen and virus scanners, so it is better to wait
until it is signed ([#352](https://github.com/fantuznet/SDR-revival/issues/352)).

1. Before the first version, look at the name in `winget.py`
   (`fantuznet.SDRbox`). It cannot change once it is in there.
2. On a Windows PC, unpack the artifact and check it. The second line needs an
   administrator, and allows manifests from your own disk:

   ```powershell
   winget validate --manifest manifests\f\fantuznet\SDRbox\X.Y.Z
   winget settings --enable LocalManifestFiles
   winget install --manifest manifests\f\fantuznet\SDRbox\X.Y.Z
   ```

3. Fork winget-pkgs, make a branch, and add the `manifests` folder at the top:
   on GitHub, **Add file > Upload files** and drop the folder there.
4. Open the pull request, with one version in it and the title
   `New package: fantuznet.SDRbox version X.Y.Z` (later `New version: ...`).
   A bot asks to sign Microsoft's contributor agreement the first time, runs the
   checks and says what is missing.

After the first one is merged, `winget install fantuznet.SDRbox` and
`winget upgrade` work: add that to [Install](#install).

## Build it yourself

On Windows with [Miniforge](https://conda-forge.org/download/), 7-Zip and Inno
Setup 6:

```powershell
.\packaging\windows\build.ps1 -Out dist -Conda "$env:USERPROFILE\miniforge3\Scripts\conda.exe"
.\packaging\windows\smoke.ps1 -Zip (Get-ChildItem dist\*.zip).FullName
```
