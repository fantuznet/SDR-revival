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
| Airspy in `lsusb`, but no program can open it since its 10 MHz reference was switched off or unplugged | the radio runs from the 10 MHz it started on, and stands still without it | Unplug the radio's USB cable and plug it in again. The dashboard says so on the radio's card: [when the 10 MHz goes away](clock-reference.md#when-the-10-mhz-goes-away) |
| `dmesg` repeats `usbfs: interface 0 claimed by usbfs while 'airspy_info' sets config #1` | another program already has the Airspy open (usually OpenWebRX+ or an sdrbox job): one radio, one program | Harmless warning; `airspy_info` just cannot read it while it streams. Stop the profile or job first, or read the firmware from the dashboard/health log instead |
| Dashboard says the HackRF is "not plugged in" while a job on it runs, or the HackRF "drops" whenever another job starts | sdrbox 0.8.0 and older: SoapySDR cannot list a HackRF another program has open | Upgrade sdrbox; a busy HackRF now shows as plugged in. If `dmesg` shows `USB disconnect` for it, the drop is real: see the USB power and hub notes below |
| **Probe** says "open in another program" for a HackRF you just freed | sdrbox 0.19.0 and older: a station was using the radio at the last 5-minute check, and the mark stayed | Wait 5 minutes and press Probe again, or upgrade sdrbox |
| HackRF missing, PortaPack screen on | the PortaPack runs its own apps | On the PortaPack, open the **HackRF** mode app; only then does the PC see `1d50:6089` |
| HackRF shows as `1fc9:000c` | DFU recovery mode | `sdrbox firmware recover` ([firmware.md](firmware.md#hackrf-recovery)), then flash Mayhem again (never stock HackRF firmware) |
| bladeRF in `lsusb`, `bladeRF-cli -p` says nothing | old FX3 firmware (`1d50:6066`) or no access | `./scripts/03-update-firmware.sh bladerf-fx3`; check the udev rule with `./scripts/01-install.sh --check` |
| `sdrbox firmware flash` or `erase-autoload` on a bladeRF stops with `child stderr exceeded 524288 bytes` | sdrbox v0.14.0 to v0.20.0 reported an error because `bladeRF-cli` logs every flash page | Nothing was written if it stopped at a `flash_backup` step. Update sdrbox and run the command again ([firmware.md](firmware.md#bladerf-fx3-firmware-and-fpga-images)) |
| `FPGA v0.15.3 needs FX3 firmware 2.4.0 or later` | the bladeRF's USB firmware is older than the FPGA image | Check the board, FX3 and PC image with `sdrbox firmware status` before changing anything. Review the [compatibility and recovery instructions](firmware.md#bladerf-fx3-firmware-and-fpga-images). A bladeRF 1 should not use v0.15.3 at all (next line). |
| A bladeRF 1 (x40, x115) receives for a moment, then nothing; OpenWebRX+ or SoapySDR log thousands of overflows and then timeouts | hosted FPGA image v0.14.0 to v0.15.3 counts its samples wrong on this board | `sdrbox firmware status` names the image the PC loads. `sudo sdrbox firmware install bladerf-hosted` puts one that works in its place, then replug ([firmware.md](firmware.md#which-fpga-image-the-pc-loads)) |
| `sdrbox firmware status` still shows FPGA 0.14.0 on a bladeRF x40 or x115 after `load bladerf-hosted` | a bladeRF 1 reports v0.15.0 and v0.15.3 as 0.14.0 too | Nothing is wrong. Look at the "PC's hosted image" line of `status`, which names the file and its version ([firmware.md](firmware.md#which-fpga-image-the-pc-loads)). sdrbox 0.21.0 and earlier asked for a `load` anyway |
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

- USB bandwidth: `lsusb -t` shows which controller each radio is on. Put the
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

## The dashboard

| Symptom | Fix |
| --- | --- |
| Page does not load on port 8080 | `systemctl status sdrbox`. Up to release 0.23.0 it starts only once the first-boot setup found radios: plug them in, run `sudo sdrbox setup`, then `sudo systemctl enable --now sdrbox` |
| "No radios found yet" | the first-boot setup found no radio. Plug one in and press **Find radios** ([dashboard.md](dashboard.md#no-radios-found-yet)). If it stays, `lsusb` and `sdrbox devices` on the box show what is there, `journalctl -u sdrbox-firstboot` what the setup did |
| "sdrbox not reachable" in the header | the service stopped: `journalctl -u sdrbox -n 50` |
| Header says "polling" instead of "live" | a proxy in between buffers the event stream. The page still updates every 2 s; to get live updates through nginx, set `proxy_buffering off` for `/api/events` |
| Asks for a token | a token is set (`/etc/sdrbox/token`): `sudo cat /etc/sdrbox/token`. `sdrbox.service` creates the token when it is missing and listens on the network, so the login stays on; see [dashboard.md](dashboard.md#login-token) |
| No Edit buttons | editing is off by default: see [dashboard.md](dashboard.md#editing-stations) |
| A station keeps restarting | press **Log** on its row: the job's own output says why (wrong device, missing program). After 5 restarts sdrbox gives up and shows "failed" |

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
| Pass times off by an hour | the box's time zone: `timedatectl`; `at:` times are local time |
| Decoders off frequency, FT8 does not decode | clock not synced: `chronyc tracking` (installed by `04-workstation.sh`) |

## Still stuck

Open a "Hardware report" or "Bug" issue with the doctor report attached.
