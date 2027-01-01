# Troubleshooting

Symptoms you may meet on the first run with the real radios, and what to
do. Start with the report: it collects everything below in one file.

```bash
sudo sdrbox doctor              # writes sdrbox-doctor-<host>-<time>.md; read-only
./scripts/01-install.sh --check # what the install should have set up and did not
./scripts/02-check-devices.sh all
```

Attach the doctor report to a "Hardware report" or "Bug" issue. It starts
with a summary of every probe that failed or is missing.

## A radio is not found

| Symptom | Cause | Fix |
| --- | --- | --- |
| A local SDR appears in `SoapySDRUtil --find` but is missing from `sdrbox devices` | Routine inventory probes the [supported drivers](../sdrbox/README.md) and explicitly configured local drivers | Add its SoapySDR driver to the device match in `stations.yaml`, for example `match: {driver: lime}`, then run `sdrbox status` |
| `lsusb` does not list it | cable, hub or power | Plug it straight into a rear port, try another cable. HackRF and bladeRF draw more than a passive hub gives |
| RTL stick in `lsusb`, but `rtl_test` says "usb_claim_interface error -6" | the kernel DVB-T driver took it | The blacklist is missing or not loaded yet: `./scripts/01-install.sh --check`, then reboot. `lsmod \| grep dvb` must be empty |
| `[R82XX] PLL not locked!` in the log when a program opens an RTL stick | the tuner is started before it gets its first frequency | Nothing to do when it comes once at the start and samples follow. If it comes on every change of frequency, the frequency is outside of the tuner's range, about 24 to 1766 MHz |
| `rtlsdr_get_device_usb_strings(0) failed` in the log on Windows, now and then while a station runs | the dashboard looks which radios are there, and Windows lets only one program read an RTL stick | Nothing to do: the station keeps its radio, and the dashboard shows the stick as in use. If no station runs, another program has the stick open |
| Airspy in `lsusb`, `airspy_info` fails; `dmesg` shows `airspy 1-1:1.0: Registered as swradio0` | the kernel's V4L2 Airspy driver took it | Unload it now with `sudo modprobe -r airspy` (no reboot needed), then make sure the blacklist has `blacklist airspy`: `./scripts/01-install.sh --check` (re-run `01-install.sh` or upgrade the `sdr-box` package if not). `lsmod \| grep airspy` must be empty. `sdrbox doctor` names the driver that holds each radio |
| Airspy in `lsusb`, but no program can open it since its 10 MHz reference was switched off or unplugged | the radio runs from the 10 MHz it started on, and stands still without it | Review [safe recovery after a clock interruption](#an-airspy-went-silent-and-stays-so) |
| `dmesg` repeats `usbfs: interface 0 claimed by usbfs while 'airspy_info' sets config #1` | another program already has the Airspy open (usually OpenWebRX+ or an sdrbox job): one radio, one program | Harmless warning; `airspy_info` just cannot read it while it streams. Stop the profile or job first, or read the firmware from the dashboard/health log instead |
| Dashboard says the HackRF is "not plugged in" while a job on it runs, or the HackRF "drops" whenever another job starts | sdrbox 0.8.0 and older: SoapySDR cannot list a HackRF another program has open | Upgrade sdrbox; a busy HackRF now shows as plugged in. If `dmesg` shows `USB disconnect` for it, the drop is real: see the USB power and hub notes below |
| **Probe** says "open in another program" for a HackRF you just freed | sdrbox 0.19.0 and older: a station was using the radio at the last 5-minute check, and the mark stayed | Wait 5 minutes and press Probe again, or upgrade sdrbox |
| HackRF missing, PortaPack screen on | the PortaPack runs its own apps | On the PortaPack, open the **HackRF** mode app; only then does the PC see `1d50:6089` |
| USB device shows as `1fc9:000c` | Shared NXP ROM DFU identifier | Physically identify the device. Use [HackRF recovery](firmware.md#hackrf-recovery) only for a confirmed HackRF. Contact Airspy for an Airspy. |
| bladeRF in `lsusb`, `bladeRF-cli -p` says nothing | old FX3 firmware (`1d50:6066`) or no access | `./scripts/03-update-firmware.sh bladerf-fx3`; check the udev rule with `./scripts/01-install.sh --check` |
| `sdrbox firmware flash` or `erase-autoload` on a bladeRF stops with `child stderr exceeded 524288 bytes` | sdrbox v0.14.0 to v0.20.0 reported an error because `bladeRF-cli` logs every flash page | Nothing was written if it stopped at a `flash_backup` step. Update sdrbox and run the command again ([firmware.md](firmware.md#bladerf-fx3-firmware-and-fpga-images)) |
| `FPGA v0.15.3 needs FX3 firmware 2.4.0 or later` | the bladeRF's USB firmware is older than the FPGA image | Check the board, FX3 and PC image with `sdrbox firmware status` before changing anything. Review the [compatibility and recovery instructions](firmware.md#bladerf-fx3-firmware-and-fpga-images). A bladeRF 1 should not use v0.15.3 at all (next line). |
| A bladeRF 1 (x40, x115) receives for a moment, then nothing; OpenWebRX+ or SoapySDR log thousands of overflows and then timeouts | hosted FPGA image v0.14.0 to v0.15.3 counts its samples wrong on this board | `sdrbox firmware status` names the image the PC loads. `sudo sdrbox firmware install bladerf-hosted` puts one that works in its place, then replug ([firmware.md](firmware.md#which-fpga-image-the-pc-loads)) |
| `sdrbox firmware status` still shows FPGA 0.14.0 on a bladeRF x40 or x115 after `load bladerf-hosted` | a bladeRF 1 reports v0.15.0 and v0.15.3 as 0.14.0 too | Nothing is wrong. Look at the "PC's hosted image" line of `status`, which names the file and its version ([firmware.md](firmware.md#which-fpga-image-the-pc-loads)). sdrbox 0.21.0 and earlier asked for a `load` anyway |
| Airspy in `lsusb`, not in `sdrbox devices`, and it ran on an external 10 MHz | the reference may have failed | [Check the clock, USB connection and recovery options](#an-airspy-went-silent-and-stays-so) |
| "Permission denied" opening any radio as your user | not in group `plugdev` yet | Log out and in again (or reboot) after the install; `id` must list plugdev |
| "Permission denied" writing `/var/log/sdr-box/health.log`, or a check says it logs to `~/.local/state/sdr-box` | not in group `plugdev` yet, or a log created before this fix | Log out and in after the install; `sudo systemd-tmpfiles --create sdr-box.conf` sets the logs to 0664 group plugdev. Reading them never needs sudo |

## Several RTL sticks, one serial

Sticks often ship with serial `00000001`, so sdrbox cannot tell them apart
(`sdrbox status` says "matches 2 devices"). Give each its own serial, with
only that stick plugged in:

```bash
sdrbox rtl-serial                    # index, serial, duplicates flagged
sdrbox rtl-serial set 0 00001090     # then unplug and replug it
sdrbox devices                       # every serial listed once
```

Then match each device by serial in `/etc/sdrbox/stations.yaml`, or run
`sudo sdrbox setup` again: it writes the new serials and
[keeps the rest](../sdrbox/README.md#running-setup-again).

## bladeRF: FPGA not loaded

`02-check-devices.sh bladerf` says "FPGA not loaded". libbladeRF loads
`hostedx115.rbf` from `/usr/share/Nuand/bladeRF/` when a program opens the
device. The `bladerf-fpga-hostedx115` package downloads it from nuand.com
during install; without network then, it is missing:

```bash
sudo dpkg-reconfigure bladerf-fpga-hostedx115   # retry the download
ls /usr/share/Nuand/bladeRF/                    # hostedx115.rbf must be there
```

Check the [PC image and compatibility](firmware.md#which-fpga-image-the-pc-loads)
before replacing a working override. A bladeRF 1 (x40, x115) stops receiving
within a second with v0.14.0 to v0.15.3, and v0.14.0 is what Debian and Ubuntu install.
sdrbox picks v0.11.1 or v0.16.0 for these boards instead, depending on the
installed libbladeRF. Preview the proposed installation first.

```bash
sudo sdrbox firmware install bladerf-hosted --dry-run
sdrbox firmware status                          # "PC's hosted image" names the file
```

Use the x115 image only (not x40, xA4 or xA9).

The bladeRF loses its FPGA image each time it is unplugged. The OpenWebRX+
container reads the same two folders as the box, `/usr/etc/Nuand/bladeRF` and
`/usr/share/Nuand/bladeRF`. If its log says "FPGA bitstream file not found",
the container is from before these folders were shared: run
`scripts/12-openwebrx.sh`. Until then, open the bladeRF once on the box
(`bladeRF-cli -e version`), then start the station again.

## Streams drop when several radios run together

`02-check-devices.sh all --together` fails, `sdrbox bench --together` shows
dropped samples, the health log warns about "dropped samples" or "kernel
errors", the live spectrum says "The radio is losing samples", or OpenWebRX+
shows gaps. [monitoring.md](monitoring.md#lost-samples) says what the numbers
mean for each radio.

- USB bandwidth: `sdrbox board` names radios that share one USB 2 link and
  stream more than it carries, `lsusb -t` shows where each one is. Put the
  bladeRF on a USB 3 (blue, `5000M`) port, give HackRF and Airspy their own
  ports, let the two RTL sticks share. If HackRF and Airspy still drop, add a
  PCIe USB 3 card for a second controller.
- usbfs buffer: `cat /sys/module/usbcore/parameters/usbfs_memory_mb` should
  be `0` (unlimited) after `04-workstation.sh`; the default 16 is too small
  for several radios at once.
- CPU: `uptime` load near the core count means a decoder is too heavy;
  lower the sample rate of the station that uses most
  (`sdrbox_job_cpu_seconds_total` in `/metrics` shows which).
- A radio that stops answering after hours: try another cable or powered
  hub, then let sdrbox power-cycle it (`power:` and `--auto-power-cycle`,
  [monitoring.md](monitoring.md#power-cycling-a-hung-radio)).

## Radios disconnect

Read the kernel log first: it tells a real USB drop from a program problem.

```bash
journalctl -k -b | grep -E 'USB disconnect|error -71|not accepting address|unable to enumerate|over-current'
journalctl -k --list-boots      # older boots: journalctl -k -b -1 ...
```

| Kernel log | What it means | What to do |
| --- | --- | --- |
| Nothing | the radio never left the bus: the program lost it (OpenWebRX+ restart, a second program, an old compose file) | `docker logs openwebrx`, `journalctl -u sdrbox`; see [OpenWebRX+](#openwebrx) below |
| `USB disconnect` followed by the same radio found again a few seconds later, nothing else | most often a cable moved or the radio was replugged | Nothing, if it was you |
| `USB disconnect`, then `device descriptor read/64, error -71` or `device not accepting address ..., error -71` and `unable to enumerate USB device` | an electrical fault on the link (EPROTO): connector, cable, power, or interference from the antenna side (static, a nearby transmitter, a ground loop through the coax). Software cannot cause or fix it | Short cable straight into a rear port; another cable; a powered hub with its own supply for HackRF and bladeRF; ferrite on the USB cable; no transmitter near the radio; ground the antenna mast. If it repeats on one port only, try another port |
| `xhci_hcd ...: Timeout while waiting for setup device command` together with the `-71` lines | the controller gave up on the device while it re-enumerated (same causes as above) | As above; the radio usually comes back by itself within a minute |
| `over-current` | the radio or a bias-tee load draws more than the port gives | Powered hub; check what the bias tee feeds |

`sdrbox doctor` copies these lines into its report.

## Reception is weak, silent or wrong

Faults that a radio does not report: its programs run, and the signals are missing or
false. All of them were met on real radios on 26 December 2026.

| What you see | Look at |
| --- | --- |
| Signals get much weaker when the amplifier of a HackRF is on | [the amplifier is broken](#a-hackrf-hears-less-with-its-amplifier-on) |
| An Airspy with an external 10 MHz went silent, and its stations wait or have "failed" | [the 10 MHz went away](#an-airspy-went-silent-and-stays-so) |
| A steady line near 1090 MHz, few aircraft | [a reference clock beside the antenna](#a-steady-signal-near-1090-mhz) |
| The same channel or station twice, 4 MHz apart, on a HackRF | [a strong station folds in](#the-same-station-twice-on-a-hackrf) |
| A satellite pass was recorded, and there is "no picture" | [the signal was too weak](#a-satellite-gives-no-picture) |
| An Airspy with automatic gain hears little on FM radio | [the tuner took music for overload](#an-airspy-picks-a-low-gain-on-fm-radio) |

### A HackRF hears less with its amplifier on

Its receive amplifier should make every signal about 11 dB stronger. When a steady station
gets much *weaker* with it, the amplifier is broken. The radio works on without it, so this
is easy to miss.

1. Press **Check the amplifier** on the HackRF in **Gain & sensitivity**, or run
   `sdrbox gain amp hackrf` ([gain.md](gain.md#is-the-hackrfs-amplifier-broken)).
2. If it is broken, leave the amplifier off. sdrbox keeps it off unless you ask for it.
3. The chip can be replaced. Measurements, and one that may fit, are in
   [#428](https://github.com/fantuznet/sdr-revival/issues/428).

On the HackRF where this was found, 20 signals between 50 and 462 MHz were 24 to 32 dB
weaker with the amplifier on, also with the maker's own `hackrf_sweep`. Its noise did not
rise and nothing clipped, so it was no overload. Strong transmitters near by and static
electricity break this amplifier: [transmit.md](transmit.md#do-not-break-the-hackrf).

### An Airspy went silent and stays so

**After a failed or interrupted firmware write, leave the receiver
connected.** Contact Airspy before a power cycle or a retry. Keep the
[backup and calibration record](firmware.md#airspy-one-backups).

If USB enumeration fails at startup with the GPSDO connected, check
the [kernel log, timing and signal level under load](clock-reference.md#checking-a-receiver-on-debian).
The receiver may be unreachable before any software probe can run.

An R2 that started on a working external reference can stop if that
reference disappears. In one observed interruption the R2 remained in
`lsusb` after the signal returned, while the HackRF kept receiving.
The dashboard shows a silent receiver and holds its stations.
First check USB power and whether another program owns the radio.
Stop any competing recording before retrying.

For a confirmed clock interruption during normal reception, stop any
remaining jobs and power down the radio. Change cabling only while
powered down. For internal operation leave the reference disconnected.
For external operation verify the signal and allow it to stabilise
before powering the R2. Check **Clock reference → Probe** once the
receiver enumerates. The [automatic recovery policy](clock-reference.md#when-the-10-mhz-goes-away)
still needs [physical validation](https://github.com/fantuznet/SDR-revival/issues/449).

### A steady signal near 1090 MHz

A line that never moves, close to the aircraft's frequency, often comes from a reference
clock: 1090 MHz is the 109th multiple of 10 MHz. There are more of them, every 10 MHz (1080,
1100 ...). An RTL-SDR may show them some 10 kHz off, because its own clock is not exact.

1. Pull the cables of the GPS clock or 10 MHz reference for a moment, first the 10 MHz cable,
   then its USB cable. If the line is gone within a second, you found it.
2. Use short and well shielded cables, and keep them away from the antenna.
3. Give the clock a power source of its own.
4. Only then think of a filter at the receiver.

The [station check-up](checkup.md#does-a-reference-clock-leak) looks for such lines and says
whether they sit on the multiples of 10 MHz. Run it before and after you move a cable: it
compares the two. So far it ran on made-up signals only.

Where this was found, a long unshielded USB cable of the clock brought most of it, and its
10 MHz cable the rest. On Windows the box's own aircraft decoder takes such a line out before
it decodes ([windows.md](windows.md#aircraft)), but the noise that comes with it stays. Measurements:
[#413](https://github.com/fantuznet/sdr-revival/issues/413).

### The same station twice on a HackRF

A HackRF that runs at 4 MS/s with the filter that belongs to that rate lets strong stations
from beside its band fold into it. A station 2.4 MHz off the middle comes in only 8 dB weaker,
at a place where nothing is: exactly one sample rate, 4 MHz, away from the real one.

- To tell them apart, change the sample rate. A real station stays at its frequency.
- Use 8 MS/s or more where the program has a setting for it. The HackRF's makers advise
  the same.
- The [network watch](network-watch.md#the-job-on-one-radio) reads a HackRF at 8 MS/s since
  0.25.1; in 0.25.0 it had a narrower filter only. Before, 8 of 9 channels that it followed on
  one box were such ghosts. They go away after a day without being heard.
- `sdrdsp rx`, `iq`, `record`, `multi`, `adsb`, `spectrum`, `calls`, `autotune`, the gadgets and the
  live experiments take care of it since 0.25.1
  ([#444](https://github.com/fantuznet/sdr-revival/issues/444)). They set the narrowest filter
  that fits what they listen to. Where that is not enough, they run the HackRF at two or four
  times the rate you ask for, up to 8 MS/s, and filter the samples down. Their first line says so:
  `4 MS/s, gain 68 dB (AMP 0, LNA 40, VGA 28) (the radio at 8 MS/s, filter 5 MHz)`. On a real HackRF, `sdrdsp record`
  at 4 MS/s with the 1.75 MHz filter kept a TETRA and a DMR channel readable on 2026-12-27. The
  other tools ran on made-up signals only, with the filter as it was measured on that radio.
- OpenWebRX+ has no setting for the filter. Its profiles below 8 MS/s can show such stations:
  give the station `rate: 8M`. rtl_433 and AIS-catcher on a HackRF of their own, and `sdrdsp tdoa`,
  run at the rate they are given too.

### A satellite gives no picture

"No picture, 0 frames" means that the signal was too weak or not there. The recording may
still show the satellite. For Meteor pictures some 8 dB over the noise were enough, 5 dB were
not:

| Pass of 26 December 2026, same antenna | Highest | Strongest | Result |
| --- | --- | --- | --- |
| Meteor-M2-4 | 29° | 8.3 dB | pictures |
| Meteor-M2-3 | 45° | 4.4 dB | none |
| Meteor-M2-3 | 89.5° | 5.0 dB | none |

- Meteor-M2-3 is much weaker than M2-4, because its antenna did not open completely. A
  higher pass does not make up for that. Take a better antenna or an amplifier at the antenna,
  or leave it out of `satellites:` ([limits](satellite-pictures.md#limits)).
- If M2-4 gives nothing on a high pass either, look at the antenna: outdoors, with the open
  sky around it. The one in the table is a vertical for 2 m and 70 cm, and enough for M2-4.
- **Decode again** in the panel repeats a pass as long as its recording is there, for example
  after SatDump was installed.
- For amateur satellites the panel also shows the
  [Doppler shift](amateur-satellites.md#the-doppler-shift) of the pass. It tells a satellite that
  was heard and is too weak to read from one that was not there.

The passes of the table are in [#389](https://github.com/fantuznet/sdr-revival/issues/389).

### An Airspy picks a low gain on FM radio

Up to 0.24.0 the automatic gain could take the changing level of music for overload. On the same
station it chose step 16, then 4, then 16, and at step 4 the stations are 30 dB weaker over
the noise. Since 0.25.0 it chose 18 three times in a row. Update, then press **Tune now** again
([gain.md](gain.md)). A quick tune takes up to 10 seconds where strong signals are near.

## The dashboard

| Symptom | Fix |
| --- | --- |
| Page does not load on port 8080 | `systemctl status sdrbox`. Up to release 0.23.0 it starts only once the first-boot setup found radios: plug them in, run `sudo sdrbox setup`, then `sudo systemctl enable --now sdrbox` |
| "No radios found yet" | the first-boot setup found no radio. Plug one in and press **Find radios** ([dashboard.md](dashboard.md#no-radios-found-yet)). If it stays, `lsusb` and `sdrbox devices` on the box show what is there, `journalctl -u sdrbox-firstboot` what the setup did |
| "sdrbox not reachable" in the header | the service stopped: `journalctl -u sdrbox -n 50` |
| Header says "polling" instead of "live" | a proxy in between buffers the event stream. The page still updates every 2 s; to get live updates through nginx, set `proxy_buffering off` for `/api/events` |
| Asks for a token | a token is set (`/etc/sdrbox/token`): `sudo cat /etc/sdrbox/token`. `sdrbox.service` creates the token when it is missing and listens on the network, so the login stays on; see [dashboard.md](dashboard.md#login-token) |
| Names, notes or measurements are gone, and a file `….broken` is beside theirs | the file was damaged, for example by a power cut. Repair the JSON in the `.broken` file, stop sdrbox, and give it its old name again |
| A command says "cannot read the message log" | the log belongs to the user `sdr`, and members of the group `plugdev` may read it: `sudo usermod -aG plugdev "$USER"` and log in again, or put `sudo` in front |
| No Edit buttons | editing is off by default: see [dashboard.md](dashboard.md#editing-stations) |
| A station keeps restarting | press **Log** on its row: the job's own output says why (wrong device, missing program). After 5 restarts sdrbox gives up and shows "failed" |

## The box runs with an old stations file

The health panel says `stations file` FAIL: [the present one is damaged or has a
mistake](maintenance.md#a-damaged-stations-file), and the box started with the last
one that worked. `sdrbox check` shows the mistake. Correct it, then
`sudo systemctl restart sdrbox`.

## A damaged message log

A power cut or a worn SD card can damage the message database
(`/var/lib/sdrbox/messages.db`). The service then moves it aside as
`messages.db.damaged-DATE-TIME`, starts an empty one and goes on. Decodes
that arrive during the change wait in memory. The two newest damaged files
stay, and the health panel names the last one for a week.

The old messages are not in the new log. `sqlite3` can often save most of a
damaged file (package `sqlite3`):

```bash
cd /var/lib/sdrbox
sudo sqlite3 messages.db.damaged-20260114-031500 .recover | sudo sqlite3 rescued.db
sudo sdrbox messages search --db rescued.db --limit 20
```

Delete the damaged files once you no longer need them.

| The health panel says | What it means |
| --- | --- |
| `messages are only in memory` | The database cannot be opened, for example on a full or read-only disk. The newest 32 MB stay in memory. The service tries the file again every minute and then stores them there |
| `the disk may be failing` | The log was damaged four times in a day. Replace the SD card or disk |
| `… is not writable, messages go to …` | The service has no right to write to the usual place. Correct the owner of the folder, then restart the service |
| `the clock is … days after the last look` | The clock jumped ahead. No message is deleted because of its age for a day, so that a wrong clock cannot empty the log |

## OpenWebRX+

| Symptom | Fix |
| --- | --- |
| Bridge panel: "cannot write .../settings.json: ... does not exist" | sdrbox writes where `openwebrx: settings:` points, `/var/lib/openwebrx/settings.json` by default, the folder this repository's `openwebrx/docker-compose.yml` mounts. An older compose file mounted `openwebrx/data/`: see [openwebrx-devices.md](openwebrx-devices.md#how-it-works) to move it |
| OpenWebRX+ says "No SDR devices available": no `run: openwebrx` station is running, sdrbox writes a file the container does not read, or a decoder holds the radio | `sdrbox status` (an openwebrx station must be running), `sdrbox openwebrx render` (what it would write), the dashboard's "OpenWebRX+ bridge" panel for errors; `docker inspect openwebrx` must show `/var/lib/openwebrx` mounted |
| OpenWebRX+ shows no devices | the container needs `/dev/bus/usb` (in the compose file) and the host must not hold the radio: stop the sdrbox station or press **Free** on that device |
| A radio dropped off USB for a moment and OpenWebRX+ stays on "no more SDR devices available" until the container restarts | compose files of v0.10.1 and older gave the container a copy of `/dev/bus/usb` made at start; the radio came back under a new device number the container never saw. The current compose file bind-mounts `/dev/bus/usb` with `device_cgroup_rules: ["c 189:* rwm"]`. Apply it by [updating to a newer release](install.md#update-to-the-next-stable-release) (`sudo ./scripts/01-install.sh --with-debs`) (or `cd openwebrx && docker compose up -d`). `docker inspect openwebrx --format '{{.HostConfig.DeviceCgroupRules}}'` must show `[c 189:* rwm]`. The drop itself is in `journalctl -k`: see [Radios disconnect](#radios-disconnect) |
| Every listener is cut off for about 10 s when a station starts, stops or a device is freed | sdrbox restarted OpenWebRX+ to change its device list. Since issue 116 it removes a device live when it has an OpenWebRX+ login (`/etc/sdrbox/openwebrx-login`, created by `01-install.sh`/`12-openwebrx.sh`) and holds additions while listeners are connected (up to `hold:`, 10 min). Check the dashboard's bridge panel: "Live removal: off" means no login, so run `sudo ./scripts/12-openwebrx.sh` or see [fewer restarts](openwebrx-devices.md#fewer-restarts); a failed live removal is in the Decoded feed and falls back to a restart. `01-install.sh` recreates the container only when the compose file or image changed, and says so; `06-adsb.sh` never touches it |
| A radio works in OpenWebRX+ or in sdrbox, never both | only one program can open a radio. Give it to OpenWebRX+ with a `run: openwebrx` station, or keep it in sdrbox |

## Satellite schedules

| Symptom | Fix |
| --- | --- |
| No passes listed | `sdrbox schedule list`. Needs `location:` in the stations file and orbital elements: from CelesTrak (needs network) or `satellites: {tle_file: ...}` |
| A pass or run was left out, or cut short | the panel **Who gets which radio** on the Overview, or `sudo sdrbox plan show`, names the winner and the rule ([radio-plan.md](radio-plan.md)) |
| `the radio does not close` in a job's log, then lines that begin with `Thread` | the driver never came back when the program closed the radio, seen once on Windows. Nothing to do: after a minute the program ends itself, and the radio is free. Please add those lines to [issue 421](https://github.com/fantuznet/SDR-revival/issues/421), the cause is not found yet |
| A recording by hand keeps a planned run from starting | start it with `sudo sdrbox plan with RADIO --for 15m -- COMMAND`: the box makes way and takes the radio back afterwards |
| Pass times off by an hour | the box's time zone: `timedatectl`; `at:` times are local time |
| Decoders off frequency, FT8 does not decode | clock not synced: `chronyc tracking` (installed by `04-workstation.sh`) |

## Still stuck

Open a "Hardware report" or "Bug" issue with the doctor report attached.
