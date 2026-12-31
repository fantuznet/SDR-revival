# Tracking: senders over time, links, fox hunting

The dashboard's tracking panels follow what the box hears over time instead
of one decode at a time. They live on the **Tracking** page of the
dashboard, next to the ADS-B receivers, GPS, TDOA and Gadgets panels.

| Panel | What it does | Data |
| --- | --- | --- |
| **Decoded** (live feed, Overview page) | every decode with what it is, its sender, signal level, radio and frequency, how often heard, which other stations heard it | `meta` of `/api/feed` and `/api/events` |
| **Tracks** | every sender in a time window, its timeline and levels per station, the links between senders, and [every visit](#every-visit-of-a-sender) of one | `GET /api/tracks`, `/api/tracks/one`, `/api/tracks/find`, `/api/tracks/history` |
| **Fox hunt** | a live level meter with a beep, measured levels by place, bearing lines and their crossing, and what else the box saw on that frequency | `GET /api/fox`, `POST /api/fox/reading`, `POST /api/fox/bearing` |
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

### APRS and pager levels

- **APRS** shows Dire Wolf's `audio_level` in its own audio units. Around
  50 is a useful target for one receiver. The preceding level line must
  match the sender or a hop in the path and arrive within two seconds of
  the frame. A digipeated frame measures the hop the radio heard. On an
  Airspy, a HackRF, a bladeRF or an edge node the audio comes from sdrdsp,
  which sets it so that a normal packet (2.5 to 3.5 kHz deviation) reads 40
  to 65. Up to v0.23.0 it read 150 to 200 there, so old and new messages of
  the same sender are not comparable.
- **Live pagers** using `sdrdsp rx` show the most recent filtered channel
  power as **dBFS (channel)**. The meter samples once per second. Several
  pages may share one reading and a short transmission may fall between
  samples. The message records `channel_dbfs` and the reading's age at
  decode in `channel_age_s`. This measures the whole channel, including
  noise and other transmitters.
- **Recorded POCSAG** in the Pagers panel shows sdrdsp's mean burst power
  (`level_db`) in dBFS. This measurement uses the samples of that burst.

The feed and Pagers panel show **unavailable** for missing readings. A live
channel reading expires after 1.5 seconds, when samples stop or when the
decoder restarts. A local RTL-SDR using `rtl_fm` supplies no channel meter.
File replays through multimon-ng also have no live meter. The corresponding
API level is `null`. Tracks omits missing readings from the mean and draws
separate charts for different scales. It omits a station's level summary
and series if that station mixed scales during the selected window.

## Tracks

**Tracks** lists every sender heard in the window (last hour, 6 hours,
24 hours, 7 days), newest first: how often it was heard, the rate per hour,
the stations that heard it with their mean level when available, its last
position and how many links it has. Filter by kind or by sender or name.
Tyre-pressure sensors are other people's cars: they are hidden unless
asked for, and never grouped.

Click a sender for its timeline: decodes per half hour over the last day,
the level of each decode per station, the stations (radio, frequency,
decoder) and its links. A sender in the live feed opens here directly
(`/track?focus=adsb:4b1805#p-tracks`).

Click the coordinates in **Tracks** or **Decoded**, or **Show on map** in
the timeline or APRS **Callsign log**, to open the [traffic map](traffic-map.md#open-a-sender).
The map shows the latest available position and the path up to that point.
An APRS object or relayed station gets its own marker. Its position stays
off the reporting station's path.

To get an alert when a watched sender returns, set `ident`, `back_after`
(at least 30 minutes) and `alert` in a [rule](maintenance.md#rules-react-to-what-the-box-hears).

### Every visit of a sender

The windows end at 7 days. To see how often one aircraft, ship, callsign or sensor came in all the
time that the message log covers, choose **whole log** and type the start of its call, name or
number, then click it. **Every visit in the message log** under a sender's timeline does the same.

| Part | What it says |
| --- | --- |
| Sentence | messages, visits and days, the first and the last time, the hour of the day it was heard on most days, and the strongest message |
| Calendar | a row for each day, a column for each hour. Filled: heard. Dot: not heard, though others of its kind were. Blank: nothing of its kind was received, so the box cannot tell |
| Strongest level over time | per station, when the decoder reports levels |
| Table | each visit: when, how long, how many messages, which stations heard it, and how far away it was |

A visit ends when nothing was heard for more than half an hour. Recordings that you played again do
not count.

- The log goes back 30 days unless `store:` in the stations file says otherwise
  ([how large it may get](../sdrbox/README.md#how-large-it-may-get)). The answer has at most the
  newest 100,000 messages, 300 visits and 92 days, and says when there was more.
- Tyre-pressure sensors are other people's cars. Their visits would say when somebody comes and
  goes, so they are not listed here at all.
- On a box with [accounts](accounts.md), viewers find no pagers here.
- Networks (DMR, TETRA, TETRAPOL) have [a history of their own](network-watch.md#history-over-days).

`GET /api/tracks/find?q=swr` (and `&kind=adsb`) finds senders;
`GET /api/tracks/history?kind=adsb&ident=4b1805` gives `visits`, `hours` and `listened` (numbers of
hours since 1970, UTC) and `levels`. Measured on a log of 1,000,000 made-up messages: 0.07 to 0.37 s
for a search, 0.004 s for an aircraft, 0.55 s for a sensor with 83,000 messages.

### Links

| Link | When |
| --- | --- |
| Same flight | an ADS-B aircraft and the ACARS messages that name its flight number or ICAO hex |
| Same operator | APRS stations of one callsign with different SSIDs (HB9XYZ-7, HB9XYZ-9) |
| Several radios | one sender heard by two or more stations. A ranking requires comparable mean levels from every listed station. Audio units and periodic channel readings are excluded. |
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
   (the [browser's location](#phone-location-for-fox-hunts-and-rf-surveys))
   or **Box position**. The level, floor and peak go with it. A reading
   needs a level, a bearing, a position or a note: an empty **Mark** is
   refused (the API answers 422).
4. Use a separate hunt for each transmitter and keep its tuned frequency fixed.
   Bearings from mixed channels or all within one metre of each other give no
   position. Move sideways until the directions cross at a clear angle.
   After two bearings from different places the panel draws the lines and
   **where they cross**, with how far the lines miss the crossing and the
   area the fox is in 95 % of the time. A bearing is off by an angle, so one
   taken nearby counts for more than one from far away, and one that you call
   sure counts for more than a guess. A bearing that points away from the
   crossing can indicate a reflection or the antenna's back lobe.
   From four bearings on, those that do not fit the others are marked and
   left out. A dashed circle shows
   [where the next bearing helps most](pointing.md#hunt).

On a phone in the field use the [Point page](pointing.md) instead: a larger
meter, a compass rose, the phone's compass and the same readings. The
[traffic map](traffic-map.md) draws the bearings and the crossing on a real map.

Readings are kept per hunt name in `<data dir>/fox/<hunt>.jsonl` and export
as GeoJSON (with the crossing and its area) or CSV. A reading may say how sure
its bearing is: `accuracy`, in degrees either side (one standard deviation).
Without it 8° count, for a Yagi turned by hand. Under the readings the panel lists
what else the box saw near the fox's frequency since the hunt began:
signal-hunter catches, decoded senders with a frequency, and TDOA fixes
([tdoa.md](tdoa.md)): when the fox is a key fob or a sensor, rtl_433 may
already have decoded it. A **Fox** button on each signal-hunter catch sends
its frequency to the meter.

In the last metres the meter saturates: add an attenuator, or turn so your
body shields the antenna and listen for the dip.

### Bearings from a direction finder

None of the box's own radios can measure a direction by itself. If you have a
unit that can, name it in the stations file and the panel gets two more
controls: **Take bearing** averages four seconds and keeps the result as a
reading, and **keep taking bearings** does so by itself whenever the bearing
turns by 5°, the unit moves by 30 m or five minutes have passed.

```yaml
# a KrakenSDR: its address (port 8081 unless you give another)
direction_finder: {kraken: 192.168.1.30}
```

```yaml
# a Doppler unit with the Agrelo serial format, %BBB/Q
direction_finder: {serial: /dev/ttyUSB0, baud: 4800, heading: 90}
```

| Setting | Meaning |
| --- | --- |
| `heading` | How the antenna is mounted: degrees added to every bearing, for example 90 when its front points east |
| `min_quality` | Weaker bearings are left out. Default 3 for a KrakenSDR (its confidence in dB) and 4 for a Doppler unit (0 is poor, 8 or 9 is best) |
| `baud` | Speed of the serial port, 4800 unless you give another |

- **KrakenSDR:** choose the output format **Kraken App** in its web page and
  tune one of its channels within 50 kHz of the fox. The bearing against north
  is its bearing plus the heading it reports. If it reports no position, the
  reading gets the box's own.
- **Doppler unit:** Linux only, and the `sdr` user needs access to the port:
  `sudo usermod -aG dialout sdr`, then restart sdrbox. A GPS on the same line
  (`$GPRMC`) gives the place, and the heading while you drive.
- A reading is refused, with the reason, when no new bearing arrives, all are
  weak, or they differ by more than 30°.
- An automatic run ends after two hours or 300 readings.
- The box only reads. It sends nothing to the unit.

Tested against a stand-in web page written like the KrakenSDR software writes
it, and a stand-in serial line. No real unit has been tried yet.

### Level by place

For a walking hunt with an omnidirectional antenna, leave **Bearing** blank.
Carry the receiver, keep its gain and antenna setup fixed, and update the
coordinates at each stop before you press **Mark**. A change of frequency,
radio or channel width stops the meter. Press **Start meter** to resume.
If the stream disconnects or no fresh reading arrives for 1.5 seconds,
the meter clears its level. You can still mark a position, bearing or note
while waiting for the next reading.

**Level by place** opens automatically for a hunt with positioned levels
and no bearings. For a mixed hunt, tick the box to switch from the bearing
plot. Of the last 2,000 readings, the heatmap uses those with a level,
coordinates and no bearing that match the latest such reading's frequency,
radio and channel width. Older readings with unknown settings stay in their
own group. New meter readings include `bandwidth_hz` in JSON and exports.

The grid adapts to the area walked. Each coloured cell shows the highest
recorded level in that cell. Hover for the reading number, level and
coordinates. Blank cells have no measurement. The legend gives the cell
size and the range in dB. The highest rise above the noise floor is shown
separately for the entire hunt. Reflections, receiver gain and obstructions
can all change the level, so a strong signal alone cannot locate the fox.

## Phone location for fox hunts and RF surveys

The phone locates the browser. If the radio stays at the box, use **Box
position** or **at the box** to place a measurement there. Walk with the
receiver for a walking survey. The dashboard requests a location only when
you use a device position control or start walking.

1. On the box's console or over trusted SSH, check the certificate fingerprint
   and the names and addresses it covers.

   ```sh
   sudo openssl x509 -in /etc/sdrbox/tls/server.crt -noout -fingerprint -sha256 -ext subjectAltName
   ```

2. On the phone use `https://<box>:8080` with a name or address listed on
   the certificate. Before login, compare the SHA-256 fingerprint shown by
   the browser with the box's output. If the browser supports trusting an
   individual certificate for this site, pin the verified public certificate.
   Keep `server.key` on the box. A warning bypass may still block location.
   On phones that require a trusted certificate authority, use a certificate
   issued by one the device trusts. See [Dashboard TLS](dashboard.md#https-and-certificates).
3. In **Tracking → Fox hunt**, tap **My position** and grant location access.
   Check the coordinates before pressing **Mark**. For an RF map check,
   use **Spectrum & RF → RF map → Pick a spot… → Use this device's position**.
   Verify the coordinates and cancel to leave the saved station unchanged.
4. If permission is denied, check the site's location permissions and the
   phone's location settings for the browser. If a fix times out or is
   unavailable, move to an area with better reception and retry. A walking
   survey stops on a location error. Start it again after the issue clears.

Plain HTTP over a LAN usually blocks device location. The localhost exception
only works on the machine hosting the dashboard. You can still enter coordinates
in **Fox hunt** or **Pick a spot…**, or select **where I click on the map**
for a single survey reading.

## How other projects do it

- [tar1090](https://github.com/wiedehopf/tar1090) keeps a per-aircraft
  signal level history; the **Tracks** level chart does the same for every
  kind of sender and per radio.
- [AIS-catcher](https://github.com/jvde-github/AIS-catcher)'s web view shows
  signal level and ppm per ship; its `signalpower` is what the feed shows.
- [KrakenSDR](https://github.com/krakenrf/krakensdr_doa) draws bearing lines
  from several places on a map and intersects them. The fox hunt does the
  same with bearings taken by hand, or [from such a receiver](#bearings-from-a-direction-finder).
- [df-aggregator](https://github.com/ckoval7/df-aggregator) draws an ellipse
  around where the bearings of several direction finders cross. The fox hunt
  works its area out from how sure each bearing is and how far away it was taken.
  More comparisons: [pointing.md](pointing.md#how-other-projects-do-it).
- PortaPack Mayhem's Fox Hunt / Level apps are the model for the meter and
  its beep.
