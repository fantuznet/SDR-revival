# CB radio, 27 MHz

Citizens' band radio has 40 channels from 26.965 to 27.405 MHz. The box can
listen there and read packet radio. **It never transmits on CB**: the transmit
limits hold amateur bands only ([transmit.md](transmit.md)).

## Listening

| Where | What |
| --- | --- |
| [OpenWebRX+](openwebrx-devices.md) | Profile `cb`: all 40 channels, opens on channel 19 (27.185 MHz, AM). With `regions: [CH]` also `cb-data`: channels 20 to 25, opens on channel 24 with the packet decoder on |
| Menu of a radio on the dashboard | **Watch CB channel 9** (27.065 MHz, FM) notes each signal. **CB packet radio, channel 24** starts Dire Wolf on 27.235 MHz |
| [Noise check of a survey](antenna-survey.md#bands-for-the-noise-check) | The band **CB** |
| [Band occupancy](band-occupancy.md) | Type 26.965 to 27.405 MHz with channels of 10 kHz |

A station with `profiles: [all]` or `[pmr]` gets the OpenWebRX+ profiles by itself.
For packet radio day and night, in `stations.yaml`:

```yaml
stations:
  cb-packet: {device: rtl-v3, run: decoder, decoder: direwolf, freq: 27.235M}
```

In Switzerland CB may be listened to freely ([regions.md](regions.md#what-may-be-received)).

### Which radio

| Radio | 27 MHz |
| --- | --- |
| Airspy R2 and Mini | Yes, without a converter: they start at 24 MHz |
| RTL-SDR Blog V3, NooElec NESDR | Yes, in normal mode: they start at 24 MHz. Direct sampling is not needed |
| HackRF One | Yes |
| bladeRF x40 and x115 | Only with the XB-200 board: alone they start at 300 MHz |

24 to 27 MHz is the lowest edge of an Airspy or RTL-SDR, and strong short-wave
stations can overload them.

### Which antenna

A quarter wave at 27.2 MHz is 2.75 m, a half-wave dipole about 5.2 m from end
to end. An antenna for 2 m, 70 cm or 1090 MHz is far too short: only strong
stations nearby come through. What works:

- a CB base antenna (half wave or 5/8 wave, 5 to 7 m high), or a mobile whip with
  a magnet foot on a large metal plate;
- a dipole of two wires of 2.6 m each. Hang it upright if you can, because most
  CB stations use vertical antennas.

## Packet radio

Packet radio on CB is the same signal as APRS on 2 m: AX.25 at 1200 baud, tones of
1200 and 2200 Hz on FM. So Dire Wolf, the packet decoder in OpenWebRX+ and
`sdrdsp gadget aprs decode` read it. Messages are in the log as APRS packets.
Frames of a connection between two stations appear too, with Dire Wolf's note in
front, such as `(I cmd, n(s)=0, ...)`. Only packets with an APRS position come onto
the map.

Channels for data, from OFCOM's page on CB in its state of April 2013
([copy, in Italian](https://www.camperisti.ch/wp-content/uploads/2015/03/UFCOM-Radiocomunicazione-a-uso-generale-CB.pdf)).
They are a recommendation made by CB associations. Today's page shows the table
as a picture, which could not be read here.

| Channel | MHz | Use |
| --- | --- | --- |
| 20, 21, 22 | 27.205, 27.215, 27.225 | data, Switzerland |
| 23 | 27.255 | data, Switzerland |
| 24 | 27.235 | packet radio contacts (Switzerland, Liechtenstein, Germany) |
| 25 | 27.245 | packet radio network and links (Switzerland, Liechtenstein, Germany) |

The numbers are not in the order of the frequencies: channel 23 lies above 24 and 25.

### What was tested

Made-up packets only, on 1 January 2027: with a deviation of 1.5, 2 and 2.5 kHz Dire Wolf
1.7 and the box's own decoder read every packet. They also did with an equally
strong station on the next channel. With one 20 dB stronger
they read none, because the receive filter is made for channels of 12.5 kHz and CB
has 10 kHz ([#633](https://github.com/fantuznet/SDR-revival/issues/633)). No CB signal has been
received with the box yet ([#632](https://github.com/fantuznet/SDR-revival/issues/632)), and how
much packet radio is left on CB today is not known.

## Swiss rules for sending data on CB

Read on 1 January 2027, as extracted text and not as the original files. This is a
summary that points to the rules, not legal advice.

- **CB needs no licence since 1 January 2013**
  ([OFCOM](https://www.bakom.admin.ch/en/citizens-band-cb-radio)).
- **Data still needs a call sign** of six characters, which OFCOM assigns on request
  ([ordinance AEFV, article 47c](https://juriup.ch/de/gesetze/aefv/aefv-2026-07-01.pdf),
  as of 1 July 2026). It costs CHF 35, and CHF 25 for each five years
  ([eGov portal](https://www.egov.swiss/de/packet-radio/rufzeichen-beschreibung)).
  The portal also has a
  [search of assigned call signs](https://www.uvek.egov.swiss/de/packet-radio/rufzeichen-suche-beschreibung).
- **Channels, modes, power:** 26.960 to 27.410 MHz in steps of 10 kHz, without 26.995,
  27.045, 27.095, 27.145 and 27.195 MHz. FM and AM with 4 W, SSB with 12 W PEP. An
  external antenna is allowed, an external amplifier is not
  ([RIR1102-02](https://www.ofcomnet.ch/api/RIR/1102/02), edition 6.1).
  This text lists FM, AM and SSB as modes of speech and does not mention data.
- **The equipment must conform.** A radio may be set up and operated only if it meets the
  interface requirements (spectrum ordinance
  [VNF, article 9](https://www.lexaris.de/book/version/documentflat/head/3494635)), and one put into
  service must comply with the ordinance on telecommunications installations
  ([FAV, article 32](https://www.droit-bilingue.ch/de-en/7/78/784.101.2-32-36.html)).
  For CB the reference is the standard EN 300 433, which covers
  [speech and data](https://standards.iteh.ai/catalog/standards/sist/453dacd4-5ceb-4995-86eb-e5b4a52eb3ab/sist-en-300-433-v2-1-1-2016).
  Customs says the same of CB sets: only conforming ones may be operated
  ([FOCBS](https://www.bazg.admin.ch/de/jedermannsfunk-cb-funk)).
- **The exception for home-made equipment is for amateur radio.** It covers
  radios "for radio amateurs" that are not on the market, kits, and sets that an amateur
  changed ([FAV, article 25](https://www.droit-bilingue.ch/de-en/7/78/784.101.2-25-28.html)).
  CB is not amateur radio, so an amateur licence does not help there. The other ways out are a
  licence for radio trials, limited in place and time (VNF, articles 31 and 32), and test
  transmitters that specialists use on telecommunications installations.
- **Operating equipment that does not conform** can cost a fine of up to CHF 100,000
  ([FMG, article 52](https://www.droit-bilingue.ch/de-en/7/78/784.10-52-95.html)).

A HackRF is not such a radio. Its makers say that it
["has not been tested for compliance with regulations governing transmission of radio signals"](https://hackrf.readthedocs.io/en/latest/hackrf_one.html),
and it has no filter against harmonics. A bladeRF board is no CB set either. So a call sign
for CB data does not make it legal to send with one. The way that the rules leave open is a
conforming CB set of at most 4 W with a packet modem (TNC, or a sound card with Dire Wolf)
on its microphone and loudspeaker sockets. The box can receive what it sends.

Not settled: whether OFCOM counts packet tones as covered by the FM speech mode of
RIR1102-02. That it assigns call signs for this use speaks for it. OFCOM answers such questions at
<kf-fk@bakom.admin.ch>.
