# Detecting stalled receive stations

Set `stall_timeout` on an unattended station to restart it if its progress
indicator stops. Omit the setting to keep the usual restart-on-exit policy.
Choose an integer from 10 to 300 seconds. Allow time for driver startup and
gain tuning, which count towards the first deadline. `sdrbox setup` writes
300 seconds for new ADS-B stations. It does not change stations that are in the file.

For example, start with 30 seconds on a continuous receive station. Replace
the serial with the one reported by `sdrbox devices`.

```yaml
devices:
  stick: {match: {driver: rtlsdr, serial: "00000001"}}
stations:
  monitor:
    device: stick
    run: sdrdsp
    command: rx
    freq: 145.5M
    mode: nbfm
    out: "null"
    stall_timeout: 30
```

## What the supervisor measures

| Station | Heartbeat | What can still go undetected |
| --- | --- | --- |
| Continuous `sdrdsp rx` | Samples consumed at the channel IQ probe | Repeated, clipped or all-zero input that continues to flow |
| Continuous `sdrdsp multi` | Every enabled channel's IQ probe must advance | Problems downstream of the probes |
| `readsb` or `dump1090` | Periodic replacement or modification of the station's nonempty `aircraft.json` | A stalled upstream receiver while the JSON writer keeps running |

No received callsigns, signal strength or decoded packets are needed. A quiet
channel with flowing samples and an empty sky with fresh ADS-B output are
both healthy. The ADS-B check observes the **writer** only. On an Airspy,
for example, `readsb` can remain active after the separate `airspy_adsb`
feeder stops delivering data. Check the feeder and USB logs independently.
A full disk or a permissions error can also stop JSON updates.

Under systemd the [ADS-B](adsb.md) file normally lives in
`/run/sdrbox-jobs/decoded/<station>/`. Each watched station checks file
metadata at most twice a second. No file content or aircraft history is
copied for this check.

The controller supplies `--heartbeat` to the watched DSP job. It reports
progress at most once a second on stderr. The supervisor consumes the marker
without adding it to the station log or message store. There is a maximum of
64 watched jobs per supervisor. Each uses its existing worker. A watched
multi-receiver TOML file must use live sources with 1 to 64 active channels
in total. The smaller [shared capture](shared-capture.md) limits still apply
to inline channels. Use the standard station command without custom `args`.
Timed DSP jobs, replays and decoders without a periodic indicator cannot opt
in. Demo mode runs stand-in commands with the watch disabled.

## Stations without an indicator

Most decoders print only what they decode, and silence is normal on a quiet band. For
these the health panel compares with the message log: a station that has run for an hour
without a single message is a warning (`silent`) when something came in every ten
minutes at this time of day on at least three of the last seven days, and never nothing at
all. It goes out with the [alerts](maintenance.md#alerts) if their level is `WARN`.
Nothing is restarted, because the box cannot tell a hanging decoder from a loose
antenna. This also covers `readsb` behind an Airspy whose feeder stopped.

## Recovery

If the indicator stops for the configured interval, sdrbox records the
reason, terminates the process group and waits for exit before restarting.
A shared capture restarts all its channels together. The radio stays leased
through recovery. Stalls consume the normal restart budget even during
handover. The default delays are 1, 2, 5, 10 and 30 seconds. Five minutes
of progress reset the failure count.

If stalls exhaust the budget, the job stays failed for operator review.
Autopilot cannot reset the budget and a stall by itself does not request
a USB power cycle. Check the station log, available storage and cabling,
then start the station again. Manual Stop cancels pending restarts.
The job summary in `/api/status` includes `stall_timeout`, `stalls` since
the job started and `stall_error` for the most recent process attempt.
