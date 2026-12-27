# Comparing Airspy interruptions on Debian

Use `scripts/airspy-report.py` from the source checkout with Python 3.11 or
later. It reads local logs and writes aggregate JSON to stdout. It never
opens a receiver, requests a profile change or contacts the running service.

Collect logs on the Linux receiver. You can analyse copies on Windows
using `py -3.12 scripts/airspy-report.py` with the same arguments from
the checkout root. Keep the original log encoding and timestamps. Use
ordinary local files. Windows UNC paths, device names and alternate
data streams are refused. The script shares the checkout's file reader
and requires no SDR installation.

The six seconds without a picture at a change of band are explained: `one_rate: true`
[ends them](openwebrx-devices.md#an-airspy-that-stops-for-6-seconds-between-bands)
([#115](https://github.com/fantuznet/SDR-revival/issues/115)). For any other gap, compare
equal periods of [fixed-profile, switching and native reception](openwebrx-devices.md#diagnosing-interrupted-airspy-reception).
Keep the radio, USB port, gain and baseline rate constant. Record any rate
changes, CPU load and listener gaps separately. Count only time actually
monitored. Do not reconnect an external reference to reproduce a startup
failure. Use the [clock checks](clock-reference.md#checking-a-receiver-on-debian)
and existing kernel messages for that investigation.

## Preparing one interval

Use the actual start time, duration and USB route of your session. Check
the physical port mapping for that boot. The example uses port `1-4` and
the default device name `airspy`. Use `--device NAME` for an OpenWebRX+
source logged as `owrx.source.sdrbox-NAME`.

Run from the checkout in Bash. Keep the original logs private. They may
contain addresses, callsigns and other sensitive data.

```bash
umask 077
folder=$(mktemp -d)
start=2026-12-19T16:00:00Z
seconds=3600
first=$(date -u -d "$start" +%s)
last=$((first + seconds))
sudo journalctl -k --quiet --utc --no-pager -o short-iso-precise \
  --since "@$first" --until "@$last" >"$folder/kernel.log"
sudo docker logs --timestamps --since "$first" --until "$last" openwebrx \
  >"$folder/stream.log" 2>&1
```

OpenWebRX+ names the changes of band and sample rate in its detailed log. Switch
that on before the session; the container restarts, which cuts off listeners:

```bash
sudo docker exec openwebrx sh -c 'mkdir -p /etc/openwebrx/openwebrx.conf.d &&
  printf "[core]\nlog_level = DEBUG\n" >/etc/openwebrx/openwebrx.conf.d/sdrbox-debug.conf'
sudo docker restart openwebrx
```

Remove that file and restart again to switch it off. The detailed log grows
quickly and the container keeps its last 30 MB, so export it right after the
session.

Check that both commands succeeded and the logs cover the interval. For
a previous boot, add `-b -1` to `journalctl` if that boot is still retained.

To record changes as they happen, use the following commands in a private
folder during the session, one per observed event. For a completed session
supply equivalent timestamps from your notes. Omit `--markers` if unknown. With
the detailed log they are only needed for what OpenWebRX+ cannot know.

```bash
date -u '+%FT%TZ profile' >>"$folder/markers"
date -u '+%FT%TZ restart' >>"$folder/markers"
```

```bash
python3 scripts/airspy-report.py --port 1-4 --start "$start" --seconds "$seconds" \
  --kernel "$folder/kernel.log" --stream "$folder/stream.log" --markers "$folder/markers"
```

For a native comparison use `--source native` and a **dedicated** timestamped
Airspy RX process log in place of Docker output. For example, export an
existing standalone receiver's unit with the same journal command above,
replacing `-k` with `-u YOUR-RX-UNIT`. A mixed supervisor log cannot identify
which radio produced an unlabelled timeout. Do not supply IQ or audio.

## Reading the result

- The interval includes its start and excludes the end. Each line starts
  with an ISO timestamp including its UTC offset. Timeouts per hour use
  the requested duration. A missing stream gives a null rate. Check
  `matching_lines` before interpreting zeros, especially after log rotation.
- `messages` counts log lines. One physical event can produce several
  enumeration errors. A timeout alone provides no evidence of a USB drop.
- Each timeout counts at most once per category, within ten seconds on
  either side of a USB message or up to ten seconds **after** a marker.
  A timeout can match several categories. Missing marker data gives null
  associations. Timing alone cannot determine the cause.
- `openwebrx_log` compares the timeouts with what OpenWebRX+ logged up to ten
  seconds before: the start of the radio's program, another band
  (`profile`), another sample rate or frequency. Without the detailed log only
  the start is known and the rest is null.
- `timeouts_with_nothing_near` are the timeouts that follow none of these and
  have no USB message beside them. Many of them point to single bad USB
  transfers, so try another cable or port. Timeouts that come after
  `sample_rate` point to the restart of the stream at the new rate: one rate for all
  bands avoids those ([how](openwebrx-devices.md#an-airspy-that-stops-for-6-seconds-between-bands)). Measured on an Airspy R2 (26 December 2026,
  OpenWebRX+ 1.2.133, one listener, a new band every 15 seconds): each of 6
  changes between 2.5 and 10 MS/s gave one timeout after a second and no picture
  for 6 seconds, because OpenWebRX+ waits 5 seconds before it opens the radio
  again. 107 changes between bands of the same rate gave none, with a new picture
  after 0.3 to 0.4 seconds.
- Share the aggregate report and reviewed software versions only. The
  helper accepts regular files up to 16 MiB each, lines up to 16 KiB,
  200,000 lines and 20,000 events total. Use shorter intervals if needed.
  The maximum interval is 24 hours. `--window` accepts 1–120 seconds.
