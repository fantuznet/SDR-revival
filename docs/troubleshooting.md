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
| `lsusb` does not list it | cable, hub or power | Plug it straight into a rear port, try another cable. HackRF and bladeRF draw more than a passive hub gives |
| RTL stick in `lsusb`, but `rtl_test` says "usb_claim_interface error -6" | the kernel DVB-T driver took it | The blacklist is missing or not loaded yet: `./scripts/01-install.sh --check`, then reboot. `lsmod \| grep dvb` must be empty |
| Airspy in `lsusb`, `airspy_info` fails; `dmesg` shows `airspy 1-1:1.0: Registered as swradio0` | the kernel's V4L2 Airspy driver took it | Unload it now with `sudo modprobe -r airspy` (no reboot needed), then make sure the blacklist has `blacklist airspy`: `./scripts/01-install.sh --check` (re-run `01-install.sh` or upgrade the `sdr-box` package if not). `lsmod \| grep airspy` must be empty. `sdrbox doctor` names the driver that holds each radio |
| `dmesg` repeats `usbfs: interface 0 claimed by usbfs while 'airspy_info' sets config #1` | another program already has the Airspy open (usually OpenWebRX+ or an sdrbox job): one radio, one program | Harmless warning; `airspy_info` just cannot read it while it streams. Stop the profile or job first, or read the firmware from the dashboard/health log instead |
| Dashboard says the HackRF is "not plugged in" while a job on it runs, or the HackRF "drops" whenever another job starts | sdrbox 0.8.0 and older: SoapySDR cannot list a HackRF another program has open | Upgrade sdrbox; a busy HackRF now shows as plugged in. If `dmesg` shows `USB disconnect` for it, the drop is real: see the USB power and hub notes below |
| HackRF missing, PortaPack screen on | the PortaPack runs its own apps | On the PortaPack, open the **HackRF** mode app; only then does the PC see `1d50:6089` |
| HackRF shows as `1fc9:000c` | DFU recovery mode | `sdrbox firmware recover` ([firmware.md](firmware.md#hackrf-recovery)), then flash Mayhem again (never stock HackRF firmware) |
| bladeRF in `lsusb`, `bladeRF-cli -p` says nothing | old FX3 firmware (`1d50:6066`) or no access | `./scripts/03-update-firmware.sh bladerf-fx3`; check the udev rule with `./scripts/01-install.sh --check` |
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
`sudo sdrbox setup` again.

## bladeRF: FPGA not loaded

`02-check-devices.sh bladerf` says "FPGA not loaded". libbladeRF loads
`hostedx115.rbf` from `/usr/share/Nuand/bladeRF/` when a program opens the
device. The `bladerf-fpga-hostedx115` package downloads it from nuand.com
during install; without network then, it is missing:

```bash
sudo dpkg-reconfigure bladerf-fpga-hostedx115   # retry the download
ls /usr/share/Nuand/bladeRF/                    # hostedx115.rbf must be there
```

Use the x115 image only (not x40, xA4 or xA9).

## Streams drop when several radios run together

`02-check-devices.sh all --together` fails, `sdrbox bench --together` shows
dropped samples, the health log warns about "dropped samples" or "kernel
errors", or OpenWebRX+ shows gaps ([monitoring.md](monitoring.md)).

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

## The dashboard

| Symptom | Fix |
| --- | --- |
| Page does not load on port 8080 | `systemctl status sdrbox`. After a fresh install it starts only once the first-boot setup wrote a stations file: `sudo sdrbox setup`, then `sudo systemctl enable --now sdrbox` |
| "sdrbox not reachable" in the header | the service stopped: `journalctl -u sdrbox -n 50` |
| Header says "polling" instead of "live" | a proxy in between buffers the event stream. The page still updates every 2 s; to get live updates through nginx, set `proxy_buffering off` for `/api/events` |
| Asks for a token | a token is set (`/etc/sdrbox/token`): `sudo cat /etc/sdrbox/token`. Remove the file and restart sdrbox for no login |
| No Edit buttons | editing is off by default: see [dashboard.md](dashboard.md#editing-stations) |
| A station keeps restarting | press **Log** on its row: the job's own output says why (wrong device, missing program). After 5 restarts sdrbox gives up and shows "failed" |

## OpenWebRX+

| Symptom | Fix |
| --- | --- |
| Bridge panel: "cannot write .../settings.json: ... does not exist" | sdrbox writes where `openwebrx: settings:` points, `/var/lib/openwebrx/settings.json` by default, the folder this repository's `openwebrx/docker-compose.yml` mounts. An older compose file mounted `openwebrx/data/`: see [openwebrx-devices.md](openwebrx-devices.md#how-it-works) to move it |
| OpenWebRX+ says "No SDR devices available": no `run: openwebrx` station is running, sdrbox writes a file the container does not read, or a decoder holds the radio | `sdrbox status` (an openwebrx station must be running), `sdrbox openwebrx render` (what it would write), the dashboard's "OpenWebRX+ bridge" panel for errors; `docker inspect openwebrx` must show `/var/lib/openwebrx` mounted |
| OpenWebRX+ shows no devices | the container needs `/dev/bus/usb` (in the compose file) and the host must not hold the radio: stop the sdrbox station or press **Free** on that device |
| A radio works in OpenWebRX+ or in sdrbox, never both | only one program can open a radio. Give it to OpenWebRX+ with a `run: openwebrx` station, or keep it in sdrbox |

## Satellite schedules

| Symptom | Fix |
| --- | --- |
| No passes listed | `sdrbox schedule list`. Needs `location:` in the stations file and orbital elements: from CelesTrak (needs network) or `satellites: {tle_file: ...}` |
| Pass times off by an hour | the box's time zone: `timedatectl`; `at:` times are local time |
| Decoders off frequency, FT8 does not decode | clock not synced: `chronyc tracking` (installed by `04-workstation.sh`) |

## Still stuck

Open a "Hardware report" or "Bug" issue with the doctor report attached.
