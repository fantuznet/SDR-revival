# Unattended running: housekeeping, alerts, watchdogs

A box that runs for months in a club shack, with nobody looking at the
dashboard, needs to look after itself and to say when it can't. These parts
do that; all are on by default except the alerts, which need somewhere to
send to, and the rules, which you write.

| Part | What it does | Where |
| --- | --- | --- |
| `sdrbox clean` | Frees disk space before it runs out; gives files that `sudo` runs left behind back to sdrbox | `sdrbox-clean.timer`, hourly |
| Alerts | A message (phone push, chat, e-mail) when a station fails, a radio goes away or the disk fills, and when it is fixed | `alerts:` in the stations file |
| Station report | What was heard, what is new, what broke and came back, every day or once a week ([station-report.md](station-report.md)) | Overview; `report:` in the stations file |
| Watchdogs | sdrbox is restarted when it hangs, not only when it crashes; a Raspberry Pi reboots when its kernel hangs | `sdrbox.service`, Pi images |
| Recovery | A station that failed is started again (1 min, 5 min, 15 min, then hourly, 10 times); a radio missing at boot gets its start-at-boot station once it shows up | on by default; `autopilot:` in the stations file, Automation panel |
| Rules | React to decodes: an alert when a callsign comes back or an aircraft squawks 7700, a station started for a while when a pager says so | `rules:` in the stations file, Automation panel |
| Schedules | Orbital elements are fetched again every 12 h; a run that cannot start (radio off the bus) is tried again every 30 s until its window ends | `schedules:` ([sdrbox/README.md](../sdrbox/README.md#schedules-and-satellite-passes)) |

## Housekeeping: `sdrbox clean`

```sh
sudo sdrbox clean --dry-run      # what it would do now
sudo sdrbox clean                # do it (the timer runs this every hour)
sdrbox clean --last              # the last run's result
```

**Free space.** Set `MIN_FREE_GB` in `/etc/sdr-box.conf` to a non-negative
whole number of GB. The default is 20 GB, capped at 15% of each disk.
The controller logs and ignores invalid entries. The shell scripts reject
the file until you correct them. If either the data disk or system disk
falls below the threshold, cleanup follows the steps below until it frees
enough space.

1. downloaded package files (`apt-get clean`);
2. Docker image layers nothing uses (`docker image prune`, dangling only:
   the OpenWebRX+ and map images stay);
3. the system journal, down to 256 MB;
4. the oldest recordings in `<data>/recordings` and `<data>/iq`.

It never deletes a file changed in the last hour, a recording whose SigMF
metadata has annotations or `"sdrbox:keep": true`, anything in a folder
that holds a `.keep` file, the message database, backups, profiles or your
`projects` folder. (The message database has [a limit of its
own](../sdrbox/README.md#how-large-it-may-get).) If the disk is still too full afterwards, the run ends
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
  heartbeat: https://hc-ping.com/UUID       # a sign of life, see below
```

To forecast radio conflicts, set `schedule_conflicts: true` and `level: WARN`
under `alerts:`. This opt-in check uses the normal health interval and the
already loaded schedule. It reports the first conflicting run per radio
in the next 15 minutes, up to 16 radios. Alerts include the scheduled
name, time, radio and rule. Private booking notes stay on the box.
A forecast can change. A resolved notice means the conflict has left
the forecast window. Check the Radio plan for the actual result. No
station changes hands because of an alert.

Any one target is enough. The alerts follow the health check (every 5
minutes; `--health-interval`): one message per new problem, a reminder every
`repeat_hours` while it lasts, one "resolved" message when it clears. With
`level: WARN` that includes an antenna that [hears less than
before](reception-3d.md#over-time).

```sh
sdrbox alerts test       # sends a test message to every target, prints ok or the error
```

A target that cannot be reached loses nothing: the last 50 messages wait, and
sdrbox tries again after about 5 and 10 minutes, then every half hour, then every hour.
They arrive together in one message with the time of each. The health panel
says how many wait (`alerts`). They wait in memory only: after a restart you
hear about what is still wrong, but not about what was solved meanwhile.

### When the whole box falls silent

Every alert above comes from the box. Without power, without a network or with a dead
card it sends nothing, and nobody hears about it. Two things notice that:

- **A service outside that waits for a sign of life.** `heartbeat:` is the address it gives
  you. The box calls it after each health check that ended (every 5 minutes), and the
  service tells you when the calls stop: [healthchecks.io](https://healthchecks.io) or the
  push monitor of [Uptime Kuma](https://github.com/louislam/uptime-kuma), which both also run
  on a computer of your own. Set the time to wait there to 15 minutes. The call holds
  nothing about the box, the service sees only its internet address. If the health checks
  themselves hang, the box does not call. Three calls in a row that fail are a warning
  (`heartbeat`) in the health panel. `heartbeat:` works alone too, without another target.
- **Another box of yours.** The [Fleet page](fleet.md) asks each paired box every few
  seconds, and one that does not answer is a health problem of the box that asks: it
  goes out with that box's alerts.

The dashboard's **Test alert** buttons require `--allow-edit` and configured
targets. Both panels share a limit of one test per minute and one active
send at a time. Demo mode never sends a test alert.

A public ntfy.sh topic can be read by anyone who guesses its name: pick a
long one, or run your own ntfy server. The dashboard's demo mode never sends
alerts.

The **Test alert** button in the Overview's Automation panel does the same
from the dashboard (once a minute at most), and the panel lists the targets
and the problems alerted on right now.

## Recovery: stations come back by themselves

The supervisor restarts a decoder that exits, but gives up after five quick
tries (about a minute): a radio that dropped off USB (Airspy error -71, a
loose cable) fails every one of them, and the station would stay down until
someone pressed Start. Recovery takes over from there. Every few seconds it
looks for

- a station whose job **failed** (the supervisor gave up), and
- the **start-at-boot station** of a radio that has none running and never
  had one since sdrbox started (the radio was missing at boot, or was
  plugged in later),

and starts it again after 1 minute, then 5, then 15, then every hour, until
it runs. A station that has run for 5 minutes counts as recovered: the feed
says "recovered" and the waits start from 1 minute again next time. It looks
at the USB bus only when a try is due, so it does not open radios every few
seconds ([issue 117](https://github.com/fantuznet/sdr-revival/issues/117)).

With `serve --no-autostart`, the box skips boot starts and their retries.
Recovery can still restart a failed station that you started manually.

While the TX guard is active, automatic receiver recovery and USB power
cycling wait. This does not consume a recovery attempt. The guard skips
new rule starts and keeps scheduled starts within their usual retry window.
If a temporary run ends during TX, the previous station can resume only
when the guard ends.

For a failed station, **Start** retries immediately. **Stop** cancels
automatic recovery and marks the station stopped on the dashboard and
kiosk. The next health check clears the job failure. The exit code and log
are still available until the next start. A retry already selected by
the recovery worker respects a subsequent Stop, Free or station switch.

Recovery also skips the following jobs and radios.

- a station stopped with **Stop**, until it is started again;
- every station of a radio freed with **Free** (for SDR++ or GNU Radio),
  until a station is started on it;
- a program that is not installed (the job says which: `sdrbox extras`);
- one-shot jobs such as timed recordings;
- a radio that a schedule or a [booking](radio-plan.md) is using at the moment
  (a schedule tries again on its own, see below).

While a station waits, the health check shows a WARN line `recovery` with
the number of tries and the last error, so alerts at `level: WARN` report
it; the failed job is already a FAIL. The Automation panel lists each
station waiting, with **Try now**, and a switch to turn recovery off. With
`--auto-power-cycle` and a `power:` hub port on the radio
([monitoring.md](monitoring.md)), the power watcher also cycles the port of
a failed radio; the two work together.

```yaml
autopilot:
  recover: true                 # default; false turns recovery off
  retry: [1m, 5m, 15m, 1h]      # waits between tries (the last one repeats)
  tries: 10                     # default, about 7 hours; then it gives up
  usb_reset: false              # default; true: 3 USB resets of a radio that does not
                                # answer, or a number of your own (at most 10)
```

**It does not try for ever.** After `tries` starts that did not last, the box gives up, writes a
FAIL line `recovery`, sends one alert and leaves the station to you. **Try now** or **Start**
gives all tries back. So does half an hour on the air. A station that fails sooner goes on with
the tries it had left, so a radio that comes and goes is not started again and again. A radio
that is plugged in again after the box gave up gets one more try, at most three times.

Only starts count. While a radio is missing, does not answer, or is open in another program, its
stations wait and keep their tries. The dashboard says which program has it. When the radio is
back, they start at once and not at the next try.

A radio that is on USB but answers nothing, such as an Airspy that lost its 10 MHz, has a
[chapter of its own](clock-reference.md#when-the-10-mhz-goes-away), with the switch **USB resets**.

The dashboard switches are kept in `/var/lib/sdrbox/autopilot.json`
(`--autopilot-state`), so they survive a restart; the stations file gives
the starting point.

## Rules: react to what the box hears

A `rules:` section turns decodes into actions, the way rtl_433 users wire
Home Assistant automations or SatNOGS stations post observations. Each rule
says what to look for and what to do:

```yaml
rules:
  emergency-squawk:             # an aircraft squawks an emergency code
    kind: adsb
    match: {squawk: "7[567]00"}
    alert: "Aircraft {label} ({ident}) squawks {data.squawk}"
  friend-is-back:               # a watched APRS station is heard again
    kind: aprs
    ident: [HB9XYZ-*]
    back_after: 2h
    alert: "{ident} is back on {station}"
  record-the-net:               # a page announces the net: record it
    station: pagers
    match: {text: "(?i).*net starts.*"}
    start: net-recorder
    for: 30m
    cooldown: 2h
```

What to look for (all given must match):

| Key | Matches |
| --- | --- |
| `station` | the station that decoded it; a name or list, wildcards `*` `?` |
| `kind` | the kind of decode, as the Tracks panel names it: `adsb`, `ais`, `aprs`, `pager`, `acars`, `sensor`, ... |
| `ident` | the sender (aircraft hex, MMSI, callsign, pager address, sensor id); wildcards, any case |
| `match` | `field: regular expression`, matched against the whole value; dotted names reach inside (`pos.alt`) |
| `back_after` | only when the sender is heard again after at least this long (30 min or more: the feed marks returns after 30 min) |

What to do:

| Key | Does |
| --- | --- |
| `alert` | send this text to the targets of the `alerts:` section; `{station}`, `{kind}`, `{ident}`, `{label}`, `{rule}` and `{data.field}` are filled in; `alert: true` sends a standard line |
| `start` + `for` | start this station (from the stations file) for a while, 10 minutes by default, then put back what ran before |
| `preempt` | `true` lets `start` take a radio running something other than its start-at-boot station |
| `cooldown` | fire at most once this often for each sender (default 5m; 0 = every decode) |
| `enabled` | `false` to keep a rule written but off |

A rule with neither `alert` nor `start` only counts: the panel shows how
often it fired and when. ADS-B rules see each aircraft from readsb's
`aircraft.json` when it is stored (first seen, a new flight or squawk, then
once a minute).

Limits that keep a chatty decoder from flooding anything: at most 50 rules,
30 alert messages an hour from rules in all (more are counted as dropped),
20 alerts waiting to be sent, 16 station starts waiting, and a rule's
`start` never takes a radio a schedule or a booking is using, nor (without
`preempt`) a radio someone started a station on. Stations only receive: no rule can
make the box transmit. A bad rule is refused when the stations file is
loaded, like any other mistake in it (`sdrbox check`).

The Automation panel lists the rules with how often each fired, when, and
what came of it (alert sent, station started, or why not), with a switch per
rule and one for all of them, and the recent automation events.

## Schedules on a box left alone

Which run gets a radio that two of them want, and what happens to the station that had it:
[Who gets which radio](radio-plan.md). Three things made long unattended runs go wrong, all
fixed:

- **Orbital elements.** They were fetched once when sdrbox started and kept
  until it restarted, so after weeks a satellite pass started minutes off.
  The scheduler now fetches them again every 12 hours in the background,
  keeps the old ones if the fetch fails, and shows the failure in the health
  check (WARN `orbital elements`) as well as on the Schedule panel. A pass
  that already ran is not run again when fresh elements move it by a few
  seconds.
- **A run that could not start.** If its radio was off the bus at the start
  time, the run was marked failed and lost. It is now tried again every
  30 seconds until its window ends (the Schedule panel shows "retrying" and
  why; the health check WARNs `schedule`), and only marked failed then.
- **A run whose program broke off.** It counted as done although it had stopped
  recording. It is now started again every 30 seconds while its window is open, at
  most 20 times, and a run that somebody ended is called "cut short" with the reason.

## Transmitting unattended

Automation never transmits: no schedule, rule or recovery starts a
transmission, and none is started again after a restart. The one thing that
repeats is a [beacon](transmit.md#repeat-it-a-beacon), which a person starts
with the callsign, within the licence's bands, behind the TX guard and for a
limited time. To let it run while nobody is at the station, the stations file
must name your notification to the regulator
([what OFCOM asks](transmit.md#while-nobody-is-at-the-station)). It leaves
recordings and scheduled runs alone, and the health check warns when it ended
because of a fault.

## When something breaks

One part that fails does not take the others with it. The health panel names
it, and with [alerts](#alerts) at `level: WARN` so does your phone.

| What happens | What the box does |
| --- | --- |
| The stations file is damaged or has a mistake in it | It starts with [the last one that worked](#a-damaged-stations-file) |
| The message log is damaged, deleted or cannot be opened | It starts a new one, or [keeps the messages in memory](troubleshooting.md#a-damaged-message-log) |
| The disk is full | The stations go on. New decodes wait in memory, 20,000 or 16 MB of them, and are stored once there is room |
| One section of the stations file has a mistake, or a part cannot start | That part is off, everything else runs: FAIL with its name until you correct it and restart |
| `tx_guard:` or `tx_console:` has a mistake | Nothing transmits. The guard still pauses receivers, with its defaults |
| Something cannot be checked during a transmission | The transmission ends |
| Work in the background fails | It is tried again at its next turn: WARN with the error, how often and since when |
| The computer has no memory or no free file handle for a decoder | The station is started again like one that ended |
| The network is away | [Alerts wait](#alerts) |
| Somebody or a time server sets the clock | Waiting times move along. After a jump of more than two days no message is deleted because of its age for a day |
| Power is cut | Settings are on the disk before they replace the old ones |

A box without power or with a dead network says nothing. A service outside or
another box can [notice that](#when-the-whole-box-falls-silent).

These faults were provoked with simulated radios on a server. A real power cut on a real SD card
is still to be tried ([issue 566](https://github.com/fantuznet/sdr-revival/issues/566)).

### A damaged stations file

After each start, and after each change on the dashboard, sdrbox keeps a copy of the stations
file as `stations.yaml.good` in the backup folder. When the file does not load, is empty, or was
cut off in the middle of a line, the box starts with that copy:

- the health panel says FAIL `stations file` with the reason, for example the line of the mistake;
- your file stays as it is, so you can repair it;
- transmitting is off, and so is editing stations on the dashboard;
- once the file is in order again, the health panel says so: `sudo systemctl restart sdrbox`.

`sdrbox check` tells you about a mistake before you restart. A file that loads and has no
radios in it is taken at its word. Without a copy, as on a box that never started with this
version, sdrbox does not start and names the newest backup that loads.

## Watchdogs

- **sdrbox.** `sdrbox.service` has `WatchdogSec=180`: sdrbox pings systemd
  from the web server's event loop, and only once the station manager
  answers. A hung dashboard or a deadlock between jobs stops the pings and
  systemd restarts the service (`journalctl -u sdrbox` shows "Watchdog
  timeout"). Running sdrbox outside systemd changes nothing.
- **The health check itself.** When it does not end within two minutes, most
  often because a driver waits for a radio that hangs, the health panel and
  the alerts say `health checks` FAIL. The other parts go on.
- **Raspberry Pi.** The Pi images turn on the Broadcom hardware watchdog
  (`/etc/systemd/system.conf.d/50-sdr-box-watchdog.conf`,
  `RuntimeWatchdogSec=15s`): if the kernel or systemd hangs, the Pi reboots
  by itself. On a PC, add the same file if the board has a watchdog
  (`ls /dev/watchdog*`; Intel boards: `iTCO_wdt`).

See also [monitoring.md](monitoring.md) for what the health check measures
and [security.md](security.md) for backups.
