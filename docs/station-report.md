# The station report

One page for a day, a week or 30 days of this box: what each station heard and how that
compares with the time before, who was heard for the first time, how far away, what broke and
came back, satellite passes, and the lowest and highest values of your sensors. For a box that
runs by itself, it says in half a minute whether all is well.

- **On the dashboard**: Overview, **Station report**. It is made when you look at it, and again
  after ten minutes.
- **As a command**: `sdrbox report --days 7`
- **As a message**: every morning or once a week, to the same targets as
  [the alerts](maintenance.md#alerts)

## Have it sent

You need a target under `alerts:` in the stations file ([how to](maintenance.md#alerts)). Then add:

```yaml
report:
  at: mon 07:30       # days and one time, as in schedules: daily 20:00, weekdays 07:00
  days: 7             # how far back, 1 to 31
```

Without `days`, a report for one day of the week covers seven days, any other covers one.
Restart the service: `sudo systemctl restart sdrbox`. To see what it would look like now, and to
send one at once:

```bash
sdrbox report --days 7
sdrbox report --days 7 --send
```

A box that was off at that time sends the report up to 12 hours later, and otherwise leaves it
out. A report that does not get through waits and is sent again, as alerts are.

It looks like this (made-up numbers):

```text
Mon 21 Dec 07:30 to Mon 28 Dec 07:30
The box was not running for 4 h.
airspy present: failed for 3 h, well again.
adsb: 151,234 messages, 51% more than before.
pagers: nothing, 40 before.
Aircraft: 1,810, 7 of them new, up to 312 km away.
Satellite passes: 9 decoded, 3 with nothing in them.
Balcony: temperature -3.5 to 12°C, humidity 41 to 88 %.
```

The message has numbers, and the names of your stations, radios and sensors. Call signs, aircraft,
ships and pagers are on the dashboard only, because anybody who knows the name of a public ntfy
topic can read it.

## What the words mean

| It says | It means |
| --- | --- |
| more, fewer than before | Compared with as long a time just before. It says nothing when the message log does not go back that far. |
| new, not in the log before | No older message from the same sender. The log [has a size and an age limit](../sdrbox/README.md#message-store), so somebody who was here long ago can be new again. |
| up to so many km away | The farthest aircraft, ship or APRS station that your own antenna heard. Relayed positions do not count, nor do places farther than 700 km, which are mostly errors. It needs [the box's place](../sdrbox/README.md). |
| Hours with any | In how many hours of the period the station heard anything. |
| failed, warning | What the health checks said. The message names failures only; the page has the warnings too. |
| not running | The computer was off or asleep, or the service was stopped, for more than about 20 minutes (5 after an orderly stop). After a power cut the start is known to a quarter of an hour. |

Replayed recordings count nowhere.

Troubles are written into `/var/lib/sdrbox/report.json` from the first start of a version that has
the report. Before that nothing is known about them, and the report says so. The file keeps 70
days and at most 500 troubles, `sdrbox backup` saves it, and `sdrbox serve --report-state FILE`
puts it elsewhere.

`sdrbox report --json` prints everything the page shows. The dashboard reads the same from
`GET /api/report?days=7`.
