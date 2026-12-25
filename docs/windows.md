# sdrbox and sdrdsp on Windows

A portable zip for Windows 10 and 11 (x64): sdrbox, the dashboard, sdrdsp,
GNU Radio 3.10, SoapySDR and the drivers and tools for the RTL-SDR, Airspy,
HackRF and bladeRF, a POSIX shell (MSYS2 sh, dd) for the decoder pipelines, and the decoders that
publish official Windows builds. Unzip it anywhere and run; nothing is
installed and nothing outside the folder changes.

Linux stays the main platform (the box, the live USB images, the Pi). The
Windows bundle is for a laptop in the field, a shack PC that already runs
Windows, or trying sdrbox before setting up the Linux box.

## Get it

Each release has `sdrbox-windows-x64-<version>.zip` and its `.sha256`. Every
CI run on a pull request also uploads it as the `sdrbox-windows-x64` artifact
(14 days).

## First run

1. **Driver, once per radio.** Run [Zadig](https://zadig.akeo.ie), *Options >
   List All Devices*, pick the radio, choose **WinUSB** and *Install Driver*.

   | Radio | In Zadig |
   | --- | --- |
   | RTL-SDR (Blog V3, NESDR) | "Bulk-In, Interface (Interface 0)" |
   | HackRF One (with PortaPack: in HackRF mode) | "HackRF One" |
   | bladeRF x115 | "bladeRF" |
   | Airspy R2 | usually works already; Zadig only if it is not found |

   One driver per radio at a time: a radio set up for another program's
   driver (for example an old SDR# setup) must be switched to WinUSB.
2. **Check.** Double-click `sdr-shell.cmd`, then `SoapySDRUtil --find` and
   `sdrbox devices`.
3. **Run.** Double-click `sdrbox-dashboard.cmd`: the dashboard opens on
   <http://127.0.0.1:8080>. Without radios: `sdrbox-dashboard.cmd --simulate demo`.
   Stations live in `data\etc\sdrbox\stations.yaml` (copied from the
   example on first start).

The first start takes a minute: it fixes the paths of the bundled Python for
the folder it was unzipped to (`conda-unpack`). Moving the folder later is
fine; delete `python\.unpacked` to have it fixed again.

## Where files go

sdrbox names its files the Linux way. On Windows the same tree sits under one
folder, `SDRBOX_ROOT`, which the launchers set to `data\` next to them:

| Linux | Windows bundle |
| --- | --- |
| `/etc/sdrbox/stations.yaml` | `data\etc\sdrbox\stations.yaml` |
| `/etc/sdrbox/token` | `data\etc\sdrbox\token` |
| `/var/lib/sdrbox/messages.db` | `data\var\lib\sdrbox\messages.db` |
| `/var/log/sdr-box/health.log` | `data\var\log\sdr-box\health.log` |

Set `SDRBOX_ROOT` yourself to keep data elsewhere. Without the launchers
(sdrbox installed with pip) the default is `%LOCALAPPDATA%\sdrbox`.

## What works

CI checks all of this on a Windows runner without radios; nothing has been
tried on real radios under Windows yet ([docs/bringup.md](bringup.md) applies).

| Part | Windows | Notes |
| --- | --- | --- |
| sdrbox jobs, leases, supervisor, health | yes | jobs stop with Ctrl-Break, then `taskkill /T` |
| Dashboard, API, message store, schedules | yes | listens on 127.0.0.1 unless you pass `--host 0.0.0.0`; a network listener also needs a login token (`sdrbox token`) and `--ssl-certfile`/`--ssl-keyfile`, or it refuses to start |
| sdrdsp (rx, record, multi, spectrum, invent, gadgets, weak, TDOA) | yes | GNU Radio 3.10 from conda-forge |
| SoapySDR: RTL-SDR, Airspy, HackRF, bladeRF | yes | WinUSB through Zadig |
| Driver tools (`rtl_test`, `hackrf_info`, `airspy_info`, `bladeRF-cli`) | yes | |
| Decoder pipelines (`rtl_fm \| multimon-ng`) | yes | run by the bundled MSYS2 `sh` |
| Decoders with official Windows builds | yes | rtl_433, multimon-ng, Dire Wolf, AIS-catcher, dump1090 (Windows port); pinned in `packaging/windows/decoders.json` |
| Dire Wolf (APRS) | yes, with a sound card | Dire Wolf for Windows insists on an output device: the bundle's config names the first sound card (`ADEVICE stdin 0`); it never plays or keys anything. CI has no sound card, so it is not decoded there |
| AIS through sdrdsp (bladeRF, radios on an edge node, recordings) | not yet | AIS-catcher decodes nothing from IQ on a pipe on Windows; on an RTL-SDR, Airspy or HackRF it opens the radio itself |
| Sensors (rtl_433) | yes, not on a bladeRF | rtl_433 for Windows (25.12) reads samples from a pipe as text and stops at the first byte 0x1A. So it opens an Airspy or a HackRF itself and hears weak sensors less well than on Linux ([architecture.md](architecture.md#which-radio-runs-which-decoder)). A bladeRF needs the pipe and is refused |
| TX page and `sdrdsp tx-test` | yes | same allowlist, guard and audit log |
| [Edge IQ](edge-iq.md), [station cgroups](station-limits.md), [private backup socket](security.md#dashboard-backups) | no | These services use Linux facilities |
| OpenWebRX+ | no | Linux and Docker; Docker Desktop cannot pass USB radios through reliably |
| readsb, acarsdec | no | no Windows builds; the ADS-B and ACARS stations need them. `dump1090` is there to run by hand (it serves its own map) |
| Firmware flashing (`sdrbox firmware`) | not yet | the vendor tools are in the bundle (`hackrf_spiflash`, `bladeRF-cli`) |
| Kiosk, data disk, profiles, `sdrbox tune`, GPU installer, firewall | no | Linux system integration; the dashboard's System page shows free space and says the rest is Linux only (backups and `sdrbox doctor` too) |
| Starting at boot | by hand | a shortcut to `sdrbox-dashboard.cmd` in `shell:startup` |

## How it is built

`packaging/windows/build.ps1` runs on the GitHub `windows-2025` runner
(workflow `windows.yml`):

1. A conda environment from `packaging/windows/environment.yml`, all from
   conda-forge (the same packages radioconda uses).
2. sdrbox pip-installed into it, then packed relocatable with conda-pack.
3. sdrdsp, the flowgraphs and the examples into `app\`; the decoders into
   `bin\`, every download checked against its pinned
   sha256.
4. Zipped with 7-Zip.

`packaging/windows/smoke.ps1` then unzips it elsewhere and checks it from
there: the launchers, GNU Radio imports, the four SoapySDR modules, the
driver tools, a shell pipeline, every decoder, the dashboard in demo mode,
and the sdrdsp test suite with the bundled Python (with `--durations=15`,
so the slowest tests and their times are in the log). The headless playback
test in `tests/test_grc.py` gives the cold start of the freshly unpacked
bundle (interpreter, GNU Radio and Qt imports, Qt application) 300 s on
Windows and 120 s elsewhere, and the graph run itself 60 s; a failure names
the stage it stalled in with a timeline. The job named
"sdrbox tests (Windows)" runs the sdrbox suite on plain Windows Python.

On Linux nothing changes: `sdrbox.paths.native()` returns Linux paths as
they are and `sdrbox.oscompat` uses sessions and `killpg` as before.

## Build it yourself

On Windows with [Miniforge](https://conda-forge.org/download/) and 7-Zip:

```powershell
.\packaging\windows\build.ps1 -Out dist -Conda "$env:USERPROFILE\miniforge3\Scripts\conda.exe"
.\packaging\windows\smoke.ps1 -Zip (Get-ChildItem dist\*.zip).FullName
```
