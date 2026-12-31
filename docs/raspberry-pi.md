# Raspberry Pi 3 and 4: the edge node

An old Raspberry Pi can still do useful SDR work, but not everything the
i5 box does. This page explains what each model can carry, how to put the
SDR box software on one with a ready-made SD-card image, and how the main
box uses the Pi's radios over the network.

## What a Pi can carry

A Pi is limited by its USB bus and CPU much more than by the radios. These
figures come from the USB arithmetic (bytes per sample × sample rate) and
common reports. `sdrbox bench` measures the real figures on your hardware.

| | Pi 3B / 3B+ (and Zero 2 W) | Pi 4B / 400 / CM4 |
| --- | --- | --- |
| CPU, RAM | 4× Cortex-A53 1.2–1.4 GHz, 1 GB | 4× Cortex-A72 1.5–1.8 GHz, 1–8 GB |
| USB | one USB 2 link, **shared with Ethernet**, ~30 MB/s usable in total | USB 3 controller on one PCIe lane, ~350 MB/s for all ports; Gigabit Ethernet on its own link |
| RTL-SDR (2.4 MS/s ≈ 5 MB/s) | 1–2 sticks with decoders (ADS-B, rtl_433, APRS) | 3 sticks with decoders |
| Airspy R2 (10 MS/s ≈ 40 MB/s) | 2.5 MS/s at most, as a remote receiver | 10 MS/s recording or remote receiver |
| [Airspy HF+](airspy-hf.md) (768 kS/s ≈ 6 MB/s) | works like an RTL-SDR | works like an RTL-SDR |
| HackRF One (USB 2, 2 bytes/sample) | ~4 MS/s, only while Ethernet is quiet | ~8–10 MS/s; TX of prepared files works |
| bladeRF x115 (USB 3, 4 bytes/sample) | works over USB 2 at a few MS/s; not worth it | 5–10 MS/s recording or remote receiver; needs its 5 V jack or a powered hub |
| OpenWebRX+ | no | possible with one RTL stick and few listeners, not set up by the image |
| Good job for it | ADS-B feeder plus one narrowband decoder | remote receiver for the i5, or 2–3 radios with light decoders |

`sdrbox board` prints these limits for the Pi it runs on, checks the
stations file against them, and reports under-voltage (`vcgencmd
get_throttled`). The periodic health check runs the same checks.

### Power

A Pi's USB ports share 1.2 A in total. A bladeRF, a HackRF with its amplifier
or several RTL sticks need more than that, and an under-powered radio drops
off the bus at random. Use:

- the official power supply (Pi 3: 5 V 2.5 A micro-USB; Pi 4: 5 V 3 A USB-C);
- a **powered USB hub** for the radios. A USB 3 hub is best on the Pi 4,
  with the bladeRF on it or on its own 5 V barrel jack;
- short, good cables; `sdrbox doctor` shows each radio's USB link speed.

## The SD-card images

Two images, both 64-bit, both boot on the Pi 3, 3B+, 4, 400, CM4 and
Zero 2 W:

| Image | Based on | Pick it when |
| --- | --- | --- |
| `raspios` | Raspberry Pi OS Lite, 2026-12-24 (Debian 13 "trixie") | default: best Pi firmware and USB support, lightest on 1 GB |
| `ubuntu` | Ubuntu Server 26.04.1 for Raspberry Pi | you want the same system as an Ubuntu PC |

Both images contain the same software, installed by `scripts/01-install.sh
--edge`:

- drivers and SoapySDR modules for the RTL-SDR, Airspy, Airspy HF+, HackRF and bladeRF
  (with an x115 FPGA image that [keeps receiving](bladerf.md#pick-an-fpga-image-that-keeps-receiving)),
  and the **SoapyRemote server**;
- the sdrbox controller and dashboard (port 8080), and readsb, rtl_433,
  direwolf and multimon-ng, AIS-catcher and acarsdec;
- **sdrdsp with GNU Radio**: live spectrum, listen and watch stations, the
  burst hunter, the gadgets, the live experiments and transmit, the same as
  on the PC (installed without GNU Radio's recommended desktop packages);
- the **touch kiosk**: on a Pi with a touch screen (the official 7" panel,
  an HDMI or SPI touch screen) the dashboard shows full screen, with an idle
  screensaver of live data; `sdrbox-kiosk.txt` on the boot partition turns
  it on or off and picks the panel ([kiosk.md](kiosk.md));
- no desktop tools or Docker: they do not fit a Pi 3 and are not needed on
  a node. The extra decoders (SatDump, WSJT-X, fldigi, welle.io, ...) are one
  `sudo sdrbox extras install more-decoders` away. Which piece goes on which
  platform is one shared list: [platforms.md](platforms.md);
- no firmware a Pi cannot load: PC graphics cards, PCIe Wi-Fi cards, laptop
  audio and server network cards (about 600 MB on Ubuntu, whose kernel pulls
  in all of linux-firmware). The Pi's own Wi-Fi and Bluetooth and every USB
  Wi-Fi, Bluetooth, Ethernet and DVB stick keep theirs. dpkg leaves those
  files out on upgrades too; the list and how to undo it are in
  [image/pi/sdr-box-pi-firmware.conf](../image/pi/sdr-box-pi-firmware.conf).

### Get an image

Easiest: download `sdr-box-<version>-pi-raspios-….img.xz` or
`…-pi-ubuntu-….img.xz` from a [release](https://github.com/fantuznet/sdr-revival/releases),
with its `.sha256` ([how to check it](release-integrity.md#verify-a-download)). Release images carry **no password and no SSH key**,
because the repository is public: you set the login on the card before the
first boot (step 2 below).

For a test build, choose **Actions → Raspberry Pi image → Run workflow**
and leave *release_tag* empty. The artifacts are kept for 14 days and
use the same first-boot login setup as the release images.

To include your login or WiFi settings, build the image locally on a Pi 4,
another arm64 machine or an x86 PC with `qemu-user-static`. Keep this image
private. The x86 route is much slower.

```sh
sudo apt install curl xz-utils fdisk e2fsprogs git openssl
sudo image/build-pi.sh raspios --ssh-key ~/.ssh/id_ed25519.pub --timezone Europe/Zurich --keymap ch
sudo image/build-pi.sh ubuntu  --ssh-key ~/.ssh/id_ed25519.pub \
  --wifi-ssid MyWifi --wifi-password-file ~/wifi.txt
```

All options are in [image/README.md](../image/README.md#raspberry-pi-sd-card-images).

### Write it and boot

1. Write the `.img.xz` to a microSD card of 8 GB or more: Raspberry Pi
   Imager (**Choose OS → Use custom**; skip its "OS customisation", because
   the image already has its user), balenaEtcher, or
   `xz -dc sdr-box-*.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress`.
2. Before the first boot, open the card's boot partition on any computer
   (it shows up as a small FAT drive):
   - **Release image:** edit `sdrbox-credentials.txt` and add
     `password=…`, an `ssh_key=ssh-ed25519 AAAA…` line, or both. The
     first boot sets them for the user `sdr`, then deletes the password line
     from the card. With a key, SSH accepts keys only. With only a key, sudo
     asks no password, as on Raspberry Pi OS. Leave the file untouched and
     the Pi makes a random password instead, shows it on the HDMI console,
     and writes it to `sdrbox-password.txt` on the card. You must change it
     at the first login.
   - Optional for any image: `user-data` (hostname, time zone) and
     `network-config` (Wi-Fi).
   - Optional: `sdrbox-profile.tar.gz`, a profile exported from another box
     (`sdrbox profile export`). The first boot applies it before the setup
     wizard: stations, SSH public keys, time zone, keyboard, extra packages
     ([storage-and-profiles.md](storage-and-profiles.md)).
   - Optional: `sdrbox-kiosk.txt`, the touch screen: on, off, panel,
     rotation, screensaver ([kiosk.md](kiosk.md)). With a touch screen
     connected the kiosk takes the screen by itself, so a random password
     is then only in `sdrbox-password.txt` (Ctrl+Alt+F1 shows the console).
3. Plug in Ethernet, the powered hub and the radios, then power the Pi. The
   first boot takes a few minutes: it grows the file system, makes the SSH
   host keys and runs the setup wizard, which writes
   `/etc/sdrbox/stations.yaml` for the radios it finds and starts sdrbox.
   With no radio plugged in the dashboard starts all the same: plug the radios
   in later and press **Find radios** there
   ([how it works](dashboard.md#no-radios-found-yet)). The images up to release
   0.23.0 show no dashboard until a radio is found: restart the Pi with the
   radios plugged in, or run `sudo sdrbox setup`.
   The Ubuntu image of release 0.23.0 has no network until its second start
   ([#338](https://github.com/fantuznet/SDR-revival/issues/338)): give it about
   ten minutes, then switch the Pi off and on once.
4. `ssh sdr@sdrbox-pi.local`. A generated password (a release image left
   untouched, or a local build without `--password-hash`) must be changed at
   the first login. Then run
   `sdrbox board` and `sdrbox status`, and open
   `https://sdrbox-pi.local:8080`. Verify the self-signed certificate's
   fingerprint over SSH before trusting it
   ([certificate instructions](dashboard.md#https-and-certificates)).

A USB disk labelled `SDRBOX-DATA` plugged into the Pi takes the
recordings (mounted on `/srv/sdr`), so the SD card is spared the writes,
and every image has compressed swap in RAM (zram), which helps a 1 GB Pi 3.
See [storage-and-profiles.md](storage-and-profiles.md).

### What the wizard proposes on a Pi

The edge profile (`sdrbox setup --profile edge`, automatic on a Pi):

| Radio | Pi 3 | Pi 4 |
| --- | --- | --- |
| 1st RTL stick | ADS-B (readsb) | ADS-B (readsb) |
| 2nd RTL stick | rtl_433 (433.92 MHz) | rtl_433 (433.92 MHz) |
| 3rd RTL stick | left free (USB budget) | APRS (direwolf, 144.800 MHz) |
| Airspy, Airspy HF+, bladeRF, HackRF | free, shared with the main box | free, shared with the main box |

Over a stations file that has stations already, the profile counts only for
radios that are new. `sudo sdrbox setup --profile edge --new-stations` makes the
stations of all of them anew
([what stays](../sdrbox/README.md#running-setup-again)).

"Free" radios are the ones the SoapyRemote server can lend to the main box
after an administrator enables that service. A radio that a local job holds
is busy for remote use.

## Using the Pi's radios from the main box

If upgrading from 0.11 or earlier, [replace the legacy service with the
edge installer](security.md#soapyremote-exact-peers-only) before enabling
SoapyRemote. A package-only upgrade leaves the old unit in place.

The Pi installs `sdr-soapyremote.service` (SoapySDRServer, port 55132), but
leaves it disabled until you name an exact trusted peer. On the Pi, set the
main box's fixed management or VPN address (not the whole LAN) and enable it:

```ini
# /etc/sdr-box.conf on the Pi; example main-box WireGuard address
SDR_SOAPYREMOTE_NETS="10.8.0.1/32"
```

```bash
sudo systemctl enable --now sdr-box-firewall sdr-soapyremote
```

On the i5, list the node in `/etc/sdrbox/stations.yaml`:

```yaml
remotes:
  pi4:
    host: sdrbox-pi.local               # SoapyRemote 55132; HTTPS dashboard 8080
    dashboard_ca: /etc/sdrbox/certs/pi4.crt
devices:
  far-airspy: {match: {driver: airspy, node: pi4}}
stations:
  far-2m: {device: far-airspy, run: openwebrx, profiles: ["2m"]}
```

Copy `pi4:/etc/sdrbox/tls/server.crt` to that `dashboard_ca` path over SSH
and compare its SHA-256 fingerprint first. `sdrbox nodes` then verifies the
Pi's HTTPS dashboard with that exact certificate, and needs the new file when
the Pi renews it each year. A Pi [paired for the Fleet page](fleet.md#pair-a-box)
is known by its key instead, which stays: no file to copy. A legacy, explicitly plaintext node can set
`dashboard_tls: false`, preferably only across an already encrypted
exact-peer tunnel.

- `sdrbox devices` lists the node's radios with a `NODE` column, and
  `sdrbox nodes` checks that each node answers.
- What works with a remote radio: OpenWebRX+ (sdrbox writes its
  `soapy_remote` device type,
  [with fewer switches](openwebrx-devices.md#radios-on-another-computer)),
  `run: sdrdsp`, rtl_433, and SDR++ or GNU
  Radio on a free station (device string `driver=remote,remote=tcp://sdrbox-pi.local:55132,remote:driver=airspy`).
- direwolf and multimon stations on the main box also work with a remote
  radio: `sdrdsp rx` demodulates it over SoapyRemote.
- What does not: readsb and recordings with `record-iq.sh` open the USB
  device themselves. Run those on the Pi.
- The main box needs the SoapyRemote client module (`soapysdr-module-remote`,
  in the base package list) and mDNS (`libnss-mdns`) for `.local` names, or
  use the Pi's IP address.
- Bandwidth: samples cross the network as 16-bit values, so 2.4 MS/s is about
  10 MB/s and 10 MS/s about 40 MB/s. Use Ethernet; Wi-Fi is fine for RTL
  rates only. On a Pi 3, Ethernet and the radios share one USB 2 link.
- **SoapyRemote has no login and bypasses sdrbox's TX guard.** An allowed
  client can transmit with a capable radio. The images enable the firewall,
  but leave SoapyRemote itself disabled. Port 55132 accepts only loopback and
  the exact `/32` or `/128` peers in `SDR_SOAPYREMOTE_NETS`; the broader web
  allowlist does not grant radio access. Prefer a WireGuard address and see
  [security.md](security.md#soapyremote-exact-peers-only).

## Watch the Pi from the main box

Lending its radios is one way to use a Pi. The other is to let it decode by
itself and see it on the main box's **Fleet** page, next to the PC and other
Pis. `sudo sdrbox fleet share` on the Pi prints a code, `sudo sdrbox fleet
join` on the main box takes it: [fleet.md](fleet.md). Both ways work
together, and the second one needs no SoapyRemote and hardly any bandwidth.

## The SD card: fewer writes, and a USB disk

An SD card wears out from many small writes, and a worn card corrupts
files without warning. The images keep writes to the card low, and send the
heavy writing to a USB disk when you plug one in.

Built into the images (`sudo sdr-sd-card status` shows it; `sudo sdr-sd-card
remove` undoes it; on a hand install run `sudo scripts/09-sd-card.sh`):

| What | Where it goes |
| --- | --- |
| System journal (sdrbox's own log is in it) | RAM, 48 MB; on the USB disk while one is plugged in |
| `/tmp` | RAM (tmpfs) |
| readsb / dump1090 `aircraft.json`, rewritten every second | RAM (`/run/sdrbox-jobs`), on every SDR box |
| Root filesystem | `noatime`, and ext4 commits once a minute instead of every 5 s |
| Page cache | dirty data written after 60 s instead of 30 s |
| Swap | compressed RAM (zram) only, no swap file on the card |
| rsyslog, apt lists, man-db | rsyslog off (the journal has it all), package lists refreshed weekly, man-db rebuild off |

A power cut can lose up to about a minute of writes.

### Attach a USB disk for recordings, decodes and logs

Recordings, decoded messages and logs belong on a USB disk (a stick is
fine for decodes and logs; prefer an SSD or hard disk for IQ recordings).
Label it once, then it is mounted automatically whenever it is plugged in
([storage-and-profiles.md](storage-and-profiles.md#what-moves-to-the-data-disk)):

```sh
sudo sdrbox storage prepare /dev/sda1 --format ext4 --yes   # erases it
sudo sdrbox storage status
```

With the disk in place:

- recordings, decoder output and workbench captures go to the disk (the data
  folder `/srv/sdr` is the disk);
- the decoded-message database moves to `state/<hostname>/messages.db` on the
  disk (a copy of the one on the card, the first time); sdrbox restarts once
  to switch;
- the system journal is kept in `state/<hostname>/journal` on the disk, so
  logs survive a reboot (ext4 or another Linux filesystem only; on FAT or
  exFAT it stays in RAM).

Without a disk, the dashboard's health table, the kiosk and `sdrbox doctor`
say so ("USB disk: none attached"). `SDR_DISK_HINT=0` in `/etc/sdr-box.conf`
silences that, and `SDR_OFFLOAD=0` keeps the database and journal off the
disk. Unplug with `sudo sdrbox storage eject`, which stops sdrbox for a
moment, lets go of the disk and starts it again on the card.

On a Pi 3, the disk shares the single USB 2 link with Ethernet and the
radios: fine for decodes and logs, but not for IQ recordings above about
2 MS/s.

## Install on a Pi by hand

Starting from a stock Raspberry Pi OS Lite 64-bit or Ubuntu Server 26.04
card:

```sh
git clone https://github.com/fantuznet/sdr-revival && cd sdr-revival
sudo scripts/01-install.sh --edge --with-debs
sudo scripts/06-adsb.sh --no-map        # readsb, for ADS-B
sudo sdrbox setup                       # edge profile on a Pi
sudo scripts/09-sd-card.sh              # SD-card low-write mode, then reboot
```

## Updates

The images carry the packages of the day their base image was made, plus the
SDR box software of the release. Install what came since after the first login,
and now and then:

```sh
sudo apt update && sudo apt full-upgrade    # then reboot
```

In images made after release 0.30.0 this also brings new releases of the SDR box, from its
[signed apt repository](apt-repository.md). On an older card, or a Pi set up by hand, turn that
on [with two files](apt-repository.md#turn-it-on).

Security updates install by themselves (`unattended-upgrades`), on Ubuntu and,
in images made after release 0.23.0, on Raspberry Pi OS. On a Pi set up from
an older Raspberry Pi OS image, turn them on with:

```sh
sudo apt install unattended-upgrades
```

What to know about them:

- The package lists are refreshed once a week (SD-card low-write mode), and the
  updates follow, around 6 in the morning. A service can restart then.
- The Pi never restarts by itself. When `/var/run/reboot-required` exists, an
  update waits for your restart.
- On Raspberry Pi OS they cover the packages from Debian. The kernel, the
  firmware and the packages that Raspberry Pi builds itself come from its own
  archive, which has no separate security updates: the line above brings them.
- `/var/log/unattended-upgrades/` says what was installed. Off:
  `sudo systemctl disable --now apt-daily-upgrade.timer`.

## Not tested yet

The images are built and inspected in CI (arm64 runners): packages, units,
user, the wizard in a chroot. Then each one boots on an emulated Pi 3 (QEMU
`raspi3b`, [scripts/ci/pi-boot-test.sh](../scripts/ci/pi-boot-test.sh)): it
grows its file system, takes the login from `sdrbox-credentials.txt`, comes up
with SSH, the firewall and compressed swap, and shows the dashboard of a box
without radios. An emulator says nothing about the Pi's own firmware, power,
USB ports, Wi-Fi, touch screens or speed. It is so slow that Ubuntu's
`netplan-configure.service` ran into a limit of 60 s there, in Ubuntu's own
image as well, so the test gives that step 10 minutes. The image itself is
unchanged.

The boot test checks up to 16 failed SDR box and SSH units. After the
dashboard checks, it lists up to 32 failed units. For each unexpected
failure it reserves 4 KiB for unit properties, 4 KiB for status and 8 KiB
for up to 25 journal entries. The test fails if it cannot read
either list in full. The emulator has no board revision or radios, so
`rpi-eeprom-update.service` and `sdr-healthcheck.service` appear in the
list without their journals.

On a physical Pi running the Ubuntu image, run
`systemctl status --no-pager netplan-configure.service` after the first
boot and again after the second boot. Record both results and the Pi model
in [#343](https://github.com/fantuznet/sdr-revival/issues/343). If it fails,
check `journalctl -b -u netplan-configure.service` before rebooting. Remove
credentials and private network details from any excerpts you share.

**No image has been booted on a real Pi yet.**
The first boot on your Pi 3 and Pi 4 is part of the hardware bring-up
([bringup.md](bringup.md)), and the rates above become measured values then.
