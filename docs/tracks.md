# Tracking: senders over time, links, fox hunting

The dashboard's tracking panels follow what the box hears over time instead
of one decode at a time. They live on the **Tracking** page of the
dashboard, next to the ADS-B receivers, GPS, TDOA and Gadgets panels.

| Panel | What it does | Data |
| --- | --- | --- |
| **Decoded** (live feed, Overview page) | every decode with what it is, its sender, signal level, radio and frequency, how often heard, which other stations heard it | `meta` of `/api/feed` and `/api/events` |
| **Tracks** | every sender in a time window, its timeline and levels per station, and the links between senders | `GET /api/tracks`, `GET /api/tracks/one` |
| **Fox hunt** | a live level meter with a beep, readings with bearings, where the bearings cross, and what else the box saw on that frequency | `GET /api/fox`, `POST /api/fox/reading` |
| **Gadgets** | the sensor bestiary and the signal hunter (with what a decoder made of each burst) | `GET /api/gadgets` |

Everything is worked out on the box from the message store and the
hunter's log. Nothing is sent anywhere, and nothing here transmits.

## Details in the live feed

Each decode in **Decoded** now says, above the raw message:

- what it is (ADS-B, AIS, APRS, Pager, ISM, ACARS) and its **sender**
  (aircraft hex, MMSI, callsign, pager address, sensor id), which links to
  the sender's track;
- the **signal level** the decoder printed: `rssi` from readsb, dump1090
  and rtl_433 (`-M level`, with `snr`), `level` from acarsdec,
  `signalpower` from AIS-catcher;
- the **frequency**: the one the decoder reported (rtl_433, acarsdec) or
  the one the station is tuned to, and the station's **radio**;
- **new** the first time a sender is heard (since sdrbox started, or in the
  last hour of the store), otherwise the **n-th time**, and **back after**
  when it was silent for over half an hour;
- **also**: other stations that heard the same sender in the last five
  minutes, with their level, so two radios can be compared at a glance;
- the position, if the message has one, and the decoder's key facts
  (altitude and speed, ship name and course, APRS path, page text,
  temperature...).

Direwolf and multimon-ng print no level, so APRS and pager lines have none.

## Tracks

**Tracks** lists every sender heard in the window (last hour, 6 hours,
24 hours, 7 days), newest first: how often it was heard, the rate per hour,
the stations that heard it with their mean level (best first), its last
position and how many links it has. Filter by kind or by sender or name.
Tyre-pressure sensors are other people's cars: they are hidden unless
asked for, and never grouped.

Click a sender for its timeline: decodes per half hour over the last day,
the level of each decode per station, the stations (radio, frequency,
decoder) and its links. A sender in the live feed opens here directly
(`/track?focus=adsb:4b1805#p-tracks`).

### Links

| Link | When |
| --- | --- |
| Same flight | an ADS-B aircraft and the ACARS messages that name its flight number or ICAO hex |
| Same operator | APRS stations of one callsign with different SSIDs (HB9XYZ-7, HB9XYZ-9) |
| Several radios | one sender heard by two or more stations, ranked by mean level: which antenna and radio hear it best |
| Burst decoded | a signal-hunter catch that a decoder understood within 1.5 s and 300 kHz |
| Together | two senders heard within 2 s of each other at least three times, and in most of the rarer one's bursts: a weather station's sensors, a pager group call |

`GET /api/tracks?window=6h&kind=ism&q=bresser&limit=200` gives the tracks,
links and matched catches as JSON; `GET /api/tracks/one?kind=ais&ident=269000001&window=24h`
one sender's timeline, levels and path.

## Fox hunt

Find a hidden transmitter with a directional antenna and the dashboard on a
phone or laptop:

1. Pick a radio that no station uses and type the fox's frequency. **Start
   meter** opens the live spectrum of that radio 250 kHz beside the fox (so
   the radio's DC spike stays out of the channel) and measures the power in
   the chosen channel width ten times a second.
2. The meter shows the level, how far it is over the quietest level of the
   last minute, a peak marker that falls slowly, and the last minute as a
   line. **beep** adds a tone whose pitch climbs from 300 Hz to 2 kHz over
   40 dB, the scale of `sdrdsp gadget fox` ([gadgets.md](gadgets.md#fox-hunt-meter)).
3. Turn the antenna to the loudest direction and press **Mark** with the
   bearing (0 = north, 90 = east) and the place: typed, **My position**
   (the phone's GPS; browsers only allow it over https or on the box
   itself) or **Box position**. The level, floor and peak go with it.
4. After two bearings from different places the panel draws the lines and
   **where they cross** (least squares over all bearings), with how far
   the lines miss the crossing. A bearing that points away from the
   crossing is flagged: a reflection, or the antenna's back lobe. Without
   bearings, the strongest reading over its floor is the closest place so
   far.

Readings are kept per hunt name in `<data dir>/fox/<hunt>.jsonl` and export
as GeoJSON (with the crossing) or CSV. Under the readings the panel lists
what else the box saw near the fox's frequency since the hunt began:
signal-hunter catches, decoded senders with a frequency, and TDOA fixes
([tdoa.md](tdoa.md)): when the fox is a key fob or a sensor, rtl_433 may
already have decoded it. A **Fox** button on each signal-hunter catch sends
its frequency to the meter.

In the last metres the meter saturates: add an attenuator, or turn so your
body shields the antenna and listen for the dip.

## How other projects do it

- [tar1090](https://github.com/wiedehopf/tar1090) keeps a per-aircraft
  signal level history; the **Tracks** level chart does the same for every
  kind of sender and per radio.
- [AIS-catcher](https://github.com/jvde-github/AIS-catcher)'s web view shows
  signal level and ppm per ship; its `signalpower` is what the feed shows.
- [KrakenSDR](https://github.com/krakenrf/krakensdr_doa) draws bearing lines
  from several places on a map and intersects them; the fox hunt does the
  same with bearings taken by hand, without a coherent receiver.
- PortaPack Mayhem's Fox Hunt / Level apps are the model for the meter and
  its beep.

Ideas not built yet: a heatmap of readings without bearings (level by
place), a Doppler or coherent bearing source feeding readings
automatically, alerts when a watched sender comes back, and tracks drawn on
the [traffic map](traffic-map.md).
