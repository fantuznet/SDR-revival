# Unattended running: housekeeping, alerts, watchdogs

A box that runs for months in a club shack, with nobody looking at the
dashboard, needs to look after itself and to say when it can't. Three parts
do that; all are on by default except the alerts, which need somewhere to
send to.

| Part | What it does | Where |
| --- | --- | --- |
| `sdrbox clean` | Frees disk space before it runs out; gives files that `sudo` runs left behind back to sdrbox | `sdrbox-clean.timer`, hourly |
| Alerts | A message (phone push, chat, e-mail) when a station fails, a radio goes away or the disk fills, and when it is fixed | `alerts:` in the stations file |
| Watchdogs | sdrbox is restarted when it hangs, not only when it crashes; a Raspberry Pi reboots when its kernel hangs | `sdrbox.service`, Pi images |

## Housekeeping: `sdrbox clean`

```sh
sudo sdrbox clean --dry-run      # what it would do now
sudo sdrbox clean                # do it (the timer runs this every hour)
sdrbox clean --last              # the last run's result
```

**Free space.** When the data disk or the system disk has less free space
than `MIN_FREE_GB` in `/etc/sdr-box.conf` (20 GB; on a small disk 15 % of
it), it frees space in this order and stops as soon as there is enough:

1. downloaded package files (`apt-get clean`);
2. Docker image layers nothing uses (`docker image prune`, dangling only:
   the OpenWebRX+ and map images stay);
3. the system journal, down to 256 MB;
4. the oldest recordings in `<data>/recordings` and `<data>/iq`.

It never deletes a file changed in the last hour, a recording whose SigMF
metadata has annotations or `"sdrbox:keep": true`, anything in a folder
that holds a `.keep` file, the message database, backups, profiles or your
`projects` folder. If the disk is still too full afterwards, the run ends
with exit code 3 (`sdrbox-clean.service` counts that as done; any other
failure, exit 1 or 2, fails the unit), `sdrbox doctor` says so under "Disk space and
housekeeping", and the health check's disk WARN/FAIL stays (and alerts, if
set up). Age limits still apply as before: `IQ_RETENTION_DAYS` and
`DECODED_RETENTION_DAYS` in `/etc/sdr-box.conf`.

**The settings file.** `/etc/sdr-box.conf` holds `NAME=value` lines; it is
read as data and never run as shell code. Spaces around `=` are allowed, a
value with spaces needs `'...'` or `"..."`, `# text` after a value (with a
space before `#`) is a comment, and when a name appears twice the last line
wins. The setup scripts (`scripts/lib.sh`) and `sdrbox` read it with the same
rules; the scripts stop at a line they cannot read, `sdrbox` skips that line,
logs it and uses the rest.

**File owners.** `/var/lib/sdrbox` and sdrbox's folders under the data
folder belong to the service user `sdr`. A command run with `sudo` (`sudo
sdrdsp rfmap ...`, `sudo sdrbox ...`) creates its caches there as root, and
the service can then no longer update them. `sdrdsp` now hands what it
created back when it ends; `sdrbox clean` catches anything else. Both use
the same walk: relative to open folders, never through a link, leaving
links and files with more than one link alone, and within fixed entry and
depth limits.

## Alerts

```yaml
alerts:
  ntfy: https://ntfy.sh/hb9xyz-sdrbox       # the ntfy phone app, or your own ntfy server
  webhook: https://chat.example/hooks/abc   # JSON POST {"text": ...}: Matrix hookshot,
                                            # Mattermost, Rocket.Chat, Slack, Discord (…/slack)
  email:
    to: [ops@example.org]
    smtp: mail.example.org:587              # STARTTLS; port 465 = TLS
    from: sdrbox@example.org
    user: sdrbox@example.org
    password_file: /etc/sdrbox/smtp-password   # chmod 640, group plugdev
  level: FAIL          # FAIL (default) or WARN
  repeat_hours: 6      # remind while a problem lasts; 0 = once
  ignore: [usb]        # device or check names never to alert on
```

Any one target is enough. The alerts follow the health check (every 5
minutes; `--health-interval`): one message per new problem, a reminder every
`repeat_hours` while it lasts, one "resolved" message when it clears.

```sh
sdrbox alerts test       # sends a test message to every target, prints ok or the error
```

A public ntfy.sh topic can be read by anyone who guesses its name: pick a
long one, or run your own ntfy server. The dashboard's demo mode never sends
alerts.

## Watchdogs

- **sdrbox.** `sdrbox.service` has `WatchdogSec=180`: sdrbox pings systemd
  from the web server's event loop, and only once the station manager
  answers. A hung dashboard or a deadlock between jobs stops the pings and
  systemd restarts the service (`journalctl -u sdrbox` shows "Watchdog
  timeout"). Running sdrbox outside systemd changes nothing.
- **Raspberry Pi.** The Pi images turn on the Broadcom hardware watchdog
  (`/etc/systemd/system.conf.d/50-sdr-box-watchdog.conf`,
  `RuntimeWatchdogSec=15s`): if the kernel or systemd hangs, the Pi reboots
  by itself. On a PC, add the same file if the board has a watchdog
  (`ls /dev/watchdog*`; Intel boards: `iTCO_wdt`).

See also [monitoring.md](monitoring.md) for what the health check measures
and [security.md](security.md) for backups.
