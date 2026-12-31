# Transmitting from the dashboard

The dashboard has a TX page at `https://<box>:8080/tx` (the **Transmit** tab
in the row of page tabs). It sends from the HackRF or the bladeRF, only on the bands of
the TX allowlist, with your callsign, for a limited time, and it writes down
every step. It is for licensed amateurs: in Switzerland, an HB9 licence on
the bands it covers.

OpenWebRX+ stays receive-only. The page does not touch it, except that the
TX guard pauses the OpenWebRX+ station near the TX frequency (see below).

For a bladeRF Classic with an XB-200, check the [RX/TX cabling diagram](bladerf.md#full-duplex-rxtx-cabling)
and fit a rated dummy load at TXANT J2 before a bench test.

## Turning it on

The page is off until all three of these hold:

1. **TX is switched on**, in either of two ways:

   ```sh
   sudo sdrbox tx on        # takes effect at once, no restart
   sudo sdrbox tx off       # off again; stops what is on the air
   sudo sdrbox tx status    # what is still missing
   ```

   `sdrbox tx on` creates `/etc/sdrbox/tx-enabled`; only root can, so only
   an administrator of the box can turn TX on. The other way is the serve
   option, kept on until the service is changed again (keep any other
   options you already have in that file, such as `--allow-edit`):

   ```sh
   echo 'SDRBOX_ARGS=--allow-tx' | sudo tee /etc/default/sdrbox
   sudo systemctl restart sdrbox
   ```

2. **A dashboard token exists** (`sudo sdrbox token`). The rest of the
   dashboard may stay open on your LAN, but the TX page and its API need the
   login.
3. **Your licence is in `/etc/sdrbox/stations.yaml`**:

   ```yaml
   licence: {country: CH, callsign: HB9GUS}
   ```

   Every transmission identifies with this callsign. The page shows it and
   never lets you type another one.

Until then the page lists what is missing. Receiving is not affected.

On a box with [accounts](accounts.md#who-may-transmit) there is one more: **the person who
is logged in may transmit**, which only `sudo sdrbox user transmit <name> --callsign <call>`
can say. The token does not transmit there. Only the person who armed can send, and what
they have on the air stops when they lose the right. Anybody who is logged in may press
STOP.

### When the GPS puts the box elsewhere

The bands, the power and the call on the air follow the saved position. If the
last [GPS](gps.md) fix lies in another country, the page refuses to arm and to
send, says where the GPS and the saved position are, and offers both ways out:

- **Save the GPS position** when the GPS is right. This is the same as **Use as
  station location** in the GPS panel, and needs the same permission.
- **The GPS is wrong: dismiss it** when the box is where the saved position
  says. sdrbox writes down when and from which address, in the audit log too.
  The dismissal ends when the GPS moves on or the saved position changes.

A position typed by hand under **Location** on the Overview works as well. On
the box itself `sudo sdrbox tx dismiss-gps` dismisses the fix and `sudo sdrbox
tx status` shows whether one is in the way.

A fix that comes in after arming asks you to arm again, even if it agrees. One
that contradicts the saved position while something is on the air stops it, and
ends a beacon; the health check then warns. If the new fix cannot be compared,
because sdrdsp gives no answer, that stops it too. Another saved position, or
one that can no longer be read, stops what is on the air as well. A beacon then
looks at the new place before its next turn and ends if its call or its licence
no longer fits. How old a fix may be and what
counts near a border is in [countries.md](countries.md#when-the-gps-says-something-else).

## What an administrator can change

Everything that loosens a limit is a file only root can write, so it cannot
be changed from the browser:

| To | Change |
| --- | --- |
| Turn the page on or off | `sudo sdrbox tx on` / `off` |
| Add a band (6 m, 13 cm, ...) | `/etc/sdrdsp/tx-bands.toml` (copy `/usr/share/sdrdsp/examples/tx-bands.example.toml`); the page shows which file it uses. Only bands inside your licence's allocations are accepted |
| More power, the HackRF amplifier, longer transmissions | `tx_console: max_gain`, `allow_amp`, `max_seconds` in the stations file |
| [Beacons](#repeat-it-a-beacon) | `tx_console: beacon` in the stations file |
| Which receivers pause | `tx_guard: guard` and `pause` in the stations file |
| Transmit without pausing anything | `sdrdsp tx-test ... --no-guard` from a shell on the box; the page always uses the guard |

The place is the exception: whoever has the dashboard login can save the
position whose country's rules count (unless `--lock-location` forbids it), and
dismiss a [GPS position](#when-the-gps-puts-the-box-elsewhere) that contradicts it.

The callsign ID, the band check and the audit log cannot be switched off, and
the HackRF amplifier stays off [below 100 MHz](#do-not-break-the-hackrf) whatever the file says.

![TX page, armed](img/sdrbox-tx.png)

## What it sends

| Mode | On air | ID |
| --- | --- | --- |
| CW beacon | `<text> DE <CALL>` (VVV by default), a steady carrier, `DE <CALL> K` | Morse, start and end |
| Test tone (NBFM) | the same message as MCW (800 Hz keyed tone, FM), a 1 kHz tone, the ID again | MCW, start and end |
| APRS packet | 1 to 5 AX.25 UI frames, AFSK1200 over NBFM, `<CALL>>APZSDR` with your text, no digipeater path | the packet's source address |
| Playback | one of your own IQ recordings (the capture folders of the [workbench](workbench.md)) at its own sample rate, centred on the frequency | CW `DE <CALL>` 25 kHz above the centre, before and after |

For APRS, the source may carry an SSID (`callsign: HB9GUS-7` in `licence:`).
Playback sends the whole recording span, so all of it must fit inside one
band: a 2 MS/s recording needs 2 MHz of band, which in 2 m means centred on
145 MHz exactly. The HackRF sends 2 to 20 MS/s, so record at 2 MS/s or more if
you want to play a recording back on it. The recording must still be the one
that was checked: when its file was replaced or changed since, nothing is sent.

The page runs `sdrdsp tx-test` for each transmission, the same command you
can run by hand ([gnuradio/README.md](../gnuradio/README.md#transmit-tests-licensed-amateurs-only)).

## Preview a frequency

The **Frequency preview** card updates as you edit the frequency, mode or
recording. It uses the band limits and signal widths already loaded by the
page. The bar marks the estimated signal span and the local oscillator (LO).
Read the figures below it for the exact estimate, including the distance
to the closest band edge. A narrow signal can be smaller than one pixel.
For playback the estimate covers the recording's entire sample rate.

The preview works in the browser without sending a request, running a DSP
command or arming the radio. As before, editing an armed form disarms it.
This diagram does not measure anything or authorize a transmission: for the
signal itself see the next section. The existing checks still run when arming and transmitting.

### How close to the edge of a band

A radio's clock is never exact, and the frequency on the air is off by as much.
The check therefore keeps the edges of a band clear by the error a radio can
have: 20 ppm for a HackRF, which has a plain crystal, and 2 ppm for a bladeRF.

| Band | HackRF (20 ppm) | bladeRF (2 ppm) |
| --- | --- | --- |
| 2 m | 2.9 kHz | 0.3 kHz |
| 70 cm | 8.8 kHz | 0.9 kHz |
| 23 cm | 26 kHz | 2.6 kHz |

So an FM test on 145.993 MHz, 9 kHz wide, passes with a bladeRF and is refused
with a HackRF. The page always counts with these figures, also when the radio has a
better clock. On the command line `sdrdsp tx-test ... --clock-ppm 1` states what
yours can be off, for example one that runs on a GPS clock. A playback has no such
margin: there the whole rate of the recording must fit, which is more than its signal.

## Preview the signal

An armed request can be looked at before it is sent. **Preview the signal** in
the armed card runs `sdrdsp tx-test --preview` for exactly that request: the
same samples that would go to the radio go into a meter instead. No radio is
opened and no receiver pauses. It needs GNU Radio, as transmitting does, and
is refused while a transmission is on air.

The card then shows, for the first 10 s (less for a playback above
2.4 MS/s):

- the spectrum around the signal, 100 dB high, with the width that the band
  check counts with shaded, and a waterfall with the start at the top;
- the width that holds 99 % of the power, and how far below the signal
  everything outside the shaded width adds up to;
- the peak and average level of the samples, and how far the chosen gain and
  that average are below the most the radio can send. This is a relative
  figure: only a power meter tells milliwatts.

These are the numbers handed to the radio. What the radio adds is not in them:
harmonics, LO leakage, and the noise of the converter, which on the 8-bit
HackRF is far stronger than any fault of the samples. Calculated for 8 bits,
its strongest line is 51 to 58 dB below a steady carrier and 66 to 72 dB below
an FM signal.

### Images of the resamplers

The samples are made at 48 kHz and brought to the radio's rate in steps, which
can leave faint copies of the signal at multiples of 48 and 240 kHz. The band
check does not look at them, so they are measured: for CW, NBFM and APRS at 2,
2.4 and 8 MS/s and for a gadget at 2 MS/s they stay more than 80 dB below the
signal (about 90 dB, `tests/test_txpreview.py`). That is less than the
converter adds, so the band check needs no margin for them. This is a
measurement of the samples; nobody has compared it with a spectrum analyser on
a real radio yet.

## Arm, confirm, stop

1. Pick the radio, the mode and the frequency (a plain number is MHz:
   `432.5`; the line under the field says which band it falls in, where the
   LO goes, and warns when the signal's width or the LO would cross a band
   edge for the chosen mode or recording), set the TX gain, tick
   **Dummy load or filtered antenna connected** and press **Arm**. sdrbox
   checks the power limits and asks `sdrdsp tx-test --check` whether the
   signal and the LO (which leaks) both sit inside one band. A refusal is
   shown under the form.
2. The armed card shows what will go out: band, LO, length, and the receive
   stations the guard will pause, and [on request the signal itself](#preview-the-signal). Type your callsign and press
   **Transmit** within `arm_seconds` (60 s by default); the button stays
   grey until the callsign matches. One armed request at a time; arming
   again replaces it, and changing the form drops it. Editing the frequency
   clears the confirmation on the first keystroke.
3. **STOP** (or Escape on the page) asks sdrbox to interrupt sdrdsp.
   If the process is still running after 3 s, sdrbox requests a forced stop.
   It also stops by itself after its planned length plus 15 s (the on-air
   card counts this down), and when sdrbox stops. If STOP cannot reach
   sdrbox, the page says so under the button instead of failing silently.

`sudo sdrbox tx off` on the box stops what is on the air within a second or
so and ends a beacon, unless the service was started with the TX option.

The dashboard header shows **ON AIR** with the frequency while it sends.
Only one transmission runs at a time, and none while `sdrdsp tx-test` from
the command line holds the TX guard. From the moment the page reserves the
guard through process exit, `POST /api/tx/begin` and `/api/tx/end` return
HTTP 409. Use **STOP** on the page to stop a dashboard transmission.
A stuck transmitter keeps receivers paused even if the guard timer expires.
A failed launch releases the guard. Service shutdown leaves receivers off.

## Repeat it: a beacon

A beacon sends the armed signal again every few minutes: a CW text or an APRS
packet, always with your callsign. It is off until the stations file allows it:

```yaml
tx_console:
  beacon:
    hours: 2     # longest run for each confirmation, 0.5 to 4
```

Restart sdrbox, then choose under **Repeat** how often to send, press **Arm**
and confirm with your callsign as for a single transmission. The first one goes
out at the next minute that fits, not at once. The card at the top shows when
the next one is due and how many were sent; **STOP** (or Escape) ends the beacon
and whatever is on air.

- **At set minutes.** They count from midnight UTC: every 10 minutes from
  minute 4 means 12:04, 12:14 and so on. Stations that share a frequency can
  so take turns. sdrbox needs a few seconds for its checks first, so this is
  not exact enough for WSPR or FT8 periods.
- **Checked every time.** Before each transmission sdrbox checks the whole
  request again: the TX switch, the token, the callsign, the band and licence
  limits, the GPS, the [calling and emergency frequencies](#calling-and-emergency-frequencies),
  the gain and the radio. If one says no, the beacon ends.
- **Receivers go first.** A recording or a [scheduled run](maintenance.md#schedules-on-a-box-left-alone) that
  the TX guard would pause is not interrupted, and neither is another
  transmission. That turn is left out, not made up. Other receivers near the
  frequency are paused each time, as for a single transmission.
- **It listens first if you ask it to.** Under **Listen first** choose a radio of
  this box, which can be the transmitting one. Before each transmission it
  listens to the channel for a second (`sdrdsp listen`). If somebody is on it, the
  beacon listens again until the channel is free. After 30 seconds it leaves the
  turn out. The radio must be free, or held by a station that the transmission
  pauses anyway. That station then pauses while the beacon listens. A short
  capture, a reported overflow or a detected gap counts as "could not listen"
  and the turn is left out. Without hardware timestamps a reader catching up
  after a delay can hide a silent gap even in a full sample window. A
  radio that fails to listen three times in a row ends the beacon. It hears what
  its antenna hears: into a dummy load that is nothing, and a station behind a
  hill can be on the air unheard.
- **Without that it cannot tell** whether somebody else is using the frequency.
  Choose a free one, and keep an ear on it.
- **Limits.** On air a quarter of the time at most, an APRS packet every
  10 minutes at most, never with the HackRF amplifier.
- **It ends by itself** when its time is up, after three failures in a row (the
  health check then warns), and whenever sdrbox stops. A restart never starts
  it again.

It was tested with simulated radios and stand-ins, not yet on the air.

### Calling and emergency frequencies

A beacon would block a frequency on which others call or need help. So sdrbox
refuses one whose signal touches a calling or an emergency frequency of
amateur radio in the country the box is in, such as 145.500 MHz, and near a
border also in the country on the other side. The message names the frequency.

- It looks when you press **Arm** and again before each transmission. If the box
  has moved or the list has changed, the beacon ends.
- The width of the signal counts: 12.5 kHz for APRS, 1 kHz for CW. So does the
  radio's own carrier (LO), which leaks 100 kHz below the signal.
- The list comes from `sdrdsp tx-bands`. If sdrdsp is too old to give one, or it
  is damaged, every beacon is refused until you update sdrdsp.
- **A single transmission by hand** may use a calling frequency: that is what it is
  for. On an emergency frequency the armed card shows a warning. Listen first,
  and send nothing while emergency traffic is on it.
- Distress frequencies of other services, such as 121.500 MHz or marine channel
  16, are outside the amateur bands. Every transmission there is refused.

[countries.md](countries.md#calling-and-emergency-frequencies) says where the
list comes from. `sdrdsp country` shows it.

`sdrdsp tx-test` on the command line sends once and warns only of an emergency
frequency, before it starts. Do not start it from a timer or a script.

### While nobody is at the station

Without more, a beacon asks you to confirm that you stay at the station. In
Switzerland an unattended station must be
[notified to OFCOM](https://www.egov.swiss/en/amateur-radio/special-frequency-usage)
before it goes on air: this costs CHF 70, needs a CEPT (HB9) callsign, and a
technical manager must be reachable all the time it runs. OFCOM's
[leaflet](https://www.bakom.admin.ch/dam/de/sd-web/o7l5gAQXyfUB/Merkblatt%20Amateurfunk_DE.pdf)
(30 September 2026, section 1.3, in German) speaks of clubs that set up such a
station, and article 44 of the ordinance (VNF) lets only clubs put one into
operation, so ask OFCOM first whether you can notify one of your own. Other
countries have their own rules, from a notice to a permit that only clubs get:
**Rules where you stand** on the Ham radio page and `sdrdsp country FR` show
them. A visitor's licence does not cover an unattended station, so the page
refuses one abroad.

Then write the reference or the date of the notification into the stations file:

```yaml
tx_console:
  beacon:
    unattended: "OFCOM notification of 20 January 2027"
```

Now **Who is there** offers **Nobody**: up to 30 days, if you like only during
certain hours of the day. sdrbox cannot check the notification. It writes your
text into the audit log each time such a beacon starts.

Where to send: the
[IARU Region 1 band plan](https://www.iaru-r1.org/wp-content/uploads/2026/02/VHF_Handbook_V10_03_final.pdf)
keeps 144.400 to 144.490 MHz and 432.400 to 432.490 MHz for beacons only, and
wants no unattended station in the all-mode part of 2 m. Agree on a frequency
with the coordinator of your national society (in Switzerland the USKA) before
you use one of these. sdrbox checks the licence limits and keeps beacons off
calling and emergency frequencies. It does not check the rest of the band plan.

## Do not break the HackRF

The HackRF One's amplifiers, one for sending and one for receiving, are the
part that breaks most often. This is what the
[Mayhem wiki](https://github.com/portapack-mayhem/mayhem-firmware/wiki/Usage-cautions)
advises, and what the box does about it:

| Advice | On the box |
| --- | --- |
| No full power on low frequencies, above all not on medium wave: the chip is made for 100 MHz and up | `sdrdsp tx-test` and the page refuse the amplifier below 100 MHz. Without it the band is open: the signal then goes around the chip |
| Never transmit without an antenna or a dummy load, and use an antenna made for the frequency | You confirm it before each transmission. The box cannot measure it |
| Do not change the antenna while the radio has power, and do not touch bare metal of the antenna (static) | Unplug the radio's USB cable first |
| Do not receive next to a strong transmitter, even on another frequency. With the amplifier on, -5 dBm at the socket is the most | The TX guard pauses receivers near the frequency, and a HackRF that receives with its amplifier on whatever the frequency. It knows the gain that sdrbox sets, and the one you set in OpenWebRX+. Another program on a radio that is `free` it cannot see: close it yourself |

The box cannot protect a HackRF that you use from the PortaPack's own screen.
Leave **Amp** at 0 there. To avoid a transmission by mistake, hide the transmit
apps in Mayhem's
[App Manager or with its blacklist file](https://github.com/portapack-mayhem/mayhem-firmware/wiki/Settings#blacklist).

How to find out whether the amplifier for receiving is broken:
[gain.md](gain.md#is-the-hackrfs-amplifier-broken).

## The TX guard and the radio

When a transmission starts, the [TX guard](rf-frontend.md#transmitting-in-the-same-box)
pauses every running receive station within `tx_guard: guard` of what goes
on air (the whole signal and the LO: a 10 MS/s playback counts from its
edges, 5 MHz either side of the centre), the ones listed under
`tx_guard: pause`, every HackRF that receives with its amplifier on, and the
station that holds the transmitting radio. sdrbox then holds that radio's lease, so the
scheduler cannot start a station on it meanwhile. When the transmission
ends, the lease is released and the paused stations start again, including
one started from a menu or the panel on the transmitting radio. If you start
something else on a paused radio during the transmission, that stays, and the
paused station stays stopped; the record of the transmission names both.
If a second guard request selects a different radio in the same session,
receivers already paused on that radio remain scheduled to resume.
A quick start (from a radio menu, the survey or the Pagers panel's **Listen**)
refused because the radio is busy leaves the earlier receiver frequency
and modes intact.

On a HackRF with a PortaPack, the screen shows the frequency the radio is
tuned to, not the channel. `sdrdsp tx-test` puts the LO 100 kHz below the
signal so its leakage stays off the carrier: a packet on 144.800 MHz shows
144.700 MHz (the armed card lists this LO). Near a band's lower edge, where
the LO would fall outside, it goes 100 kHz above instead: CW on 144.050 MHz
has its LO on 144.150 MHz. A receive station on the HackRF
tunes 250 kHz above its channel, away from the radio's DC spike: APRS on
144.800 MHz shows 145.050 MHz, and a wide multi-channel station tunes
further off. The screen keeps the last frequency until something tunes the
radio again, so after a transmission it shows the TX LO until a station
starts on the HackRF.

## Limits

```yaml
tx_console:
  max_seconds: 120                      # longest transmission (tx_guard: max_seconds caps it too)
  max_gain: {hackrf: 10, bladerf: -10}  # TX gain ceilings in dB
  allow_amp: false                      # HackRF amplifier (about 11 dB)
  arm_seconds: 60                       # how long an armed request waits for Transmit
  audit_log: /var/lib/sdrbox/tx-audit.jsonl
  modes: [cw, nbfm, aprs, playback]     # leave out the modes you do not want
  beacon: {hours: 2}                    # allow beacons; without this line they are off
```

The page reserves 20 s of `tx_guard: max_seconds` for startup and shutdown.
A value of 20 s or less disables dashboard transmissions. The guard counts
the requested duration from the last receiver pause, leaving the full
interval available even when receiver shutdown is slow. The guard uses a
monotonic timer, so system clock corrections cannot shorten or extend a
command-line pause. The API still reports `started` and `until` as Unix
timestamps. The latter estimates the end at the last guard request.
If specified, `seconds` must be positive and finite.

The gain ranges are those of `sdrdsp tx-test`: HackRF VGA 0 to 47 dB,
bladeRF -35 to 25 dB. The defaults keep the HackRF at 10 dB and the bladeRF
at -10 dB at most, which is milliwatts. Raise them only after measuring the
output into an attenuator.

The band allowlist is the one every TX path uses: `$SDRDSP_TX_BANDS`, else
`/etc/sdrdsp/tx-bands.toml`, else `config/tx-bands.toml` in a checkout, else
the built-in 2 m, 70 cm and 23 cm.
`python3 -m sdrdsp tx-bands` prints it. Receive regions never change it
([regions.md](regions.md)). The bladeRF needs the XB-200 for 2 m; the
device's `options:` (for example `xb200: auto`) are passed to sdrdsp.

A configured file must contain 1 to 128 `[[band]]` entries in at most
64 KiB. Each entry needs a printable, nonblank name of up to 80 characters
and positive finite frequencies with `low < high`. One malformed entry
rejects the whole file. An explicit `SDRDSP_TX_BANDS` path must point to a
readable file. The built-in list applies only when no file was configured
or installed.

On top of the list sits a built-in licence ceiling: the amateur
allocations of the licence that the file names in a top-level
`licence = "CH-HB9"` (the default when the key is missing). 14 countries are
built in with their licence classes ([countries.md](countries.md)); the Swiss
table is OFCOM's
"Art. 6 VVNF Frequency bands allocated to the radio amateur service"
(27.10.2025, on the
[OFCOM amateur radio pages](https://www.bakom.admin.ch/en/amateur-radio)).
A band file can narrow the ceiling but never widen it: a band that does not
sit inside one allocation (88 to 108 MHz, 143 to 146 MHz, 70.0 to 70.5 MHz
across the 4 m gap) rejects the whole file, and every transmission is
checked against the ceiling again. A licence without a table is refused
rather than left unchecked. A file with nothing but the `licence` line stands
for 2 m, 70 cm and 23 cm as far as that licence has them. The page
also refuses to arm when the band file's licence country differs from
`licence: country` in the stations file, and shows the ceiling under
Licence limits.

In another country the station sends only what the licence and that country
both allow, and identifies as `F/HB9XYZ`; where the country does not accept the
licence it sends nothing. The country comes from the box's position, and after
a move the page asks you to arm again. In the USA the position also gives the
digit of the call district (`W6/HB9XYZ`). All of it
is in [countries.md](countries.md#at-home-and-abroad). The armed card shows the
call that goes on the air and what the tables say about power, which sdrbox
cannot measure.

Before arming hardware the page requests the current limits.
If the helper fails or reports incomplete data, update both packages together
and check `sdrdsp tx-bands` before trying again. Power limits and conditions in the tables (in Switzerland 23 cm from 1240
to 1260 MHz only after reporting to OFCOM, 13 cm above 20 W only after
notifying OFCOM) stay yours to keep.

## Audit log

Every arm, refusal, transmission, stop and end is one JSON line in
`/var/lib/sdrbox/tx-audit.jsonl`: time (UTC), event, client address, radio,
frequency, mode, gain, amplifier, the command line, the exit code and why it
stopped. A beacon adds a line when it starts, leaves a turn out and ends. A
dismissed GPS position adds one with both positions (`gps-dismissed`). On a box with
[accounts](accounts.md) each line also has the person and their own callsign. If the log cannot be written, nothing is armed or sent. `sdrbox backup`
keeps a copy. Protect this local file and its backups as private data.

The **Audit log** card requires dashboard login even when transmitting is
off. It follows the latest 25 lines. Choose **Review last 500** for a fixed
snapshot, then filter by event or mode. **Download JSON** saves only the
matching rows. **Return to live** resumes the short view. The on-air
indicator and **STOP** keep updating throughout the review.

The API and download now expose summaries only. They retain UTC time, event
and any available radio driver, frequency in Hz, mode, gain in dB, amplifier
flag, elapsed seconds, stop flag and exit code, and on a box with accounts the
person and their callsign. Client addresses, custom
device names, the station's callsign, messages, file paths, command lines, identifiers and
free-form output stay out of the history response. Timestamps and frequencies
can still reveal activity. Review the file before sharing.

Each read examines at most the newest 256 KiB and 500 lines. It skips malformed
records and lines over 64 KiB. Two reads may run at a time. A busy server
returns HTTP 429. A log that changes during a read or cannot be read safely
returns HTTP 503. For complete records use the local file.

## API

All need the login (cookie or `Authorization: Bearer <token>`) and POSTs the
`X-Sdrbox: 1` header, like the rest of the dashboard.

| Call | Does |
| --- | --- |
| `GET /api/tx/console` | state: enabled and why not, what the GPS says, radios, modes, bands, recordings, armed request, what is on air |
| `POST /api/tx/arm` | `{"device": "hackrf", "mode": "cw", "freq": "432.5M", "gain": 5, "amp": false, "text": "", "aprs_text": "", "packets": 1, "recording": "<capture id>", "dummy_load": true}`; for a beacon also `"beacon": {"every": 10, "minute": 0, "hours": 2, "present": true, "listen": "nesdr"}` or `{"every": 30, "unattended": true, "days": 7, "from": "08:00", "to": "20:00"}` |
| `POST /api/tx/fire` | `{"arm_id": "...", "confirm": "HB9GUS"}`: sends, or starts the beacon |
| `POST /api/tx/stop` | stops what is on air and the beacon |
| `POST /api/tx/disarm` | drops the armed request |
| `POST /api/tx/gps/dismiss` | `{"time": <time of the fix>}` from `gps` in the state: the GPS is wrong, the saved position counts. HTTP 409 when a newer fix has come in or none is in the way |
| `GET /api/tx/audit?limit=N` | Redacted summaries, newest first. The default is 50 lines, clamped to 1–500. |

## Trying it without radios

`sdrbox --simulate demo serve --allow-tx --token-file <file>` with a
`licence:` in the stations file shows the page with simulated radios. Arm and
the band check are real; Transmit runs a stand-in that sends nothing (the
page shows **simulated**). The audit log then goes to `tx-audit.jsonl` in the
data directory unless `tx_console: audit_log` says otherwise.
