# RF front end: antennas, filters, power and safety

Software cannot fix what happens before the antenna socket. This page
collects what to put between the antennas and the five radios, and the
limits that keep them alive. It is a checklist for the bench, not a
design for a particular mast.

## Antennas and which radio gets which

What is in hand ([hardware.md](hardware.md#rest-of-the-inventory)), and a
starting assignment. Swap freely; the stations file says which stick is
on which antenna through its serial number.

| Antenna | Radio | Stations |
| --- | --- | --- |
| ADS-B antenna (1090 MHz) | RTL-SDR Blog V3, serial 00001090 | `adsb` (readsb and the map, [adsb.md](adsb.md)) |
| VHF/UHF antenna, most sensitive | Airspy R2 or the bladeRF | OpenWebRX+ on 2 m / 70 cm, airband |
| VHF/UHF antenna, second | NESDR | ISM 433/868 (rtl_433), airband in the evening |
| VHF/UHF antenna, third | third RTL stick | APRS on 144.800 MHz (Direwolf) |
| Satellite antenna (name unknown) | Airspy R2 (best dynamic range) | Meteor-M LRPT on 137.9 MHz if it is a 137 MHz QFH or turnstile; other bands, see below |
| HF wire through the SpyVerter | Airspy R2 | HF in OpenWebRX+ |

To name the unknown satellite antenna, look at its shape and measure it: a
QFH (two twisted loops) or a turnstile (crossed dipoles over reflectors) of
about 50–70 cm is for 137 MHz; a helix or a small patch is for L band
(1.5–1.7 GHz, Inmarsat, [MetOp, Meteor and Elektro](weather-satellites.md)); a dish feed is for 2.4 GHz or above. Its
resonance on an antenna analyser, or a noise-floor sweep with `sdrdsp`,
settles it.

### ADS-B next to an airport

With an airport a few kilometres away, aircraft on approach arrive very
strong. Strong signals overload an 8-bit stick before weak ones are
lost, so near an airport:

- Start with the gain well below the maximum (`gain: 38.6` or lower on the
  `adsb` station) and raise it while the message rate on the map's graphs
  (`/graphs1090`) still climbs; back off when it drops.
- Use a 1090 MHz band-pass filter: the airport's radars and the mobile
  networks around it are the usual overload source.
- A mast LNA rarely helps here; if one is used, a filtered one, powered
  through the V3's bias tee (`bias_tee: true`).

## Satellite dish converters

The home-made down- and up-converters for the dish (typically for QO-100:
2.4 GHz up, 10.489 GHz down through an LNB) bring two hazards:

- **LNB supply voltage.** An LNB takes 12–18 V up the coax. That must never
  reach a radio input: power the LNB from a bias-T injector with a DC block
  towards the radio, and keep the radio's own bias tee off. 18 V into an RTL
  stick or the Airspy destroys the input.
- **Frequency error.** A standard LNB's oscillator is off by tens to
  hundreds of kHz at 10 GHz and drifts with temperature. Lock it to the GPSDO
  (a modified LNB with a 25 or 27 MHz reference input, fed from a
  synthesiser on the GPSDO), or correct on the QO-100 beacon. The up-
  converter, when it carries the HackRF or the bladeRF, needs the same
  reference and a band-pass filter; transmitting on 13 cm (2400 MHz) is not
  in the default TX band list (`config/tx-bands.toml`), add it there
  yourself if your licence covers it (2300 to 2450 MHz is inside the HB9
  allocations sdrdsp accepts).

### Plan a receive frequency offline

`sdrdsp converter` calculates the intermediate frequency (IF) to tune. It
opens no radio and changes no power, tone, clock or station settings.

```sh
sdrdsp converter --rf 10489.75M --preset ku-9750 --lo-ppm 1 --radio-ppm 20 --receiver 24M 1766M --json
sdrdsp converter --rf 7.1M --preset spyverter --input airspy-r2
sdrdsp converter --rf 145M --lo 155M
```

The first example puts a 10,489.75 MHz signal at 739.75 MHz with a 9,750 MHz
local oscillator (LO). Allow ±24,546 Hz for the two stated clock tolerances.
The second example gives 127.1 MHz. The third uses a high-side LO and gives
10 MHz with inverted spectrum. A higher input frequency moves lower on the
dial, so USB and LSB exchange places.

The Ku presets `ku-9750` and `ku-10600` use the absolute difference between RF
and LO. The `spyverter` and `ham-it-up` presets add 120 and 125 MHz respectively.
For a custom `--lo`, use `--mix sum` for addition. Check the active oscillator
and filter passband on your hardware. Presets describe only the mixer.

Both ppm arguments are unsigned error bounds and default to zero. The planner
checks both extremes of LO drift against opposite receiver clock errors. It
rejects a range that reaches zero IF or exceeds the single continuous tuning
range supplied with `--receiver`. Use `--bandwidth` for the full occupied
width in Hz (default zero for a single carrier). Allow separately for
Doppler and transmitter drift. The JSON output includes both dial limits in Hz.

### Check the receiver input

`--input` checks whether the full channel and clock allowance fit in one
continuous receiver tuning interval. Without an LO or preset, the RF signal
goes directly into the selected input. An additional `--receiver` range can
narrow the allowed interval. The planner never opens a radio or writes
firmware. A successful plan checks frequency limits only. Confirm SoapySDR
support, sample rates and reception on the actual hardware separately.

| Input | Published frequency limits |
| --- | --- |
| [RTL-SDR Blog V4](https://www.rtl-sdr.com/wp-content/uploads/2024/12/RTLSDR_V4_Datasheet_V_1_0.pdf) `rtl-blog-v4` | 500 kHz–1.766 GHz with a V4-compatible driver |
| [Airspy HF+ Dual Port](https://airspy.com/airspy-hf-plus/) `airspy-hf-dual-port` | 9 kHz–31 MHz or 64–260 MHz. Use the corresponding antenna port. |
| [Airspy HF+ Discovery](https://airspy.com/airspy-hf-discovery/) `airspy-hf-discovery` | 500 Hz–31 MHz or 64–260 MHz. Airspy reports reduced performance toward the upper end. |
| [Airspy R2](https://airspy.com/airspy-r2/) `airspy-r2` and [Mini](https://airspy.com/airspy-mini/) `airspy-mini` | 24 MHz–1.7 GHz native. For 7.1 MHz with a [SpyVerter R2](https://airspy.com/spyverter-r2/), use `--preset spyverter` to check the 127.1 MHz IF. |
| [Airspy Ranger](https://airspy.com/airspy-ranger/) `airspy-ranger` | Design targets of 500 Hz–31 MHz on HF and 31 MHz–2.6 GHz on VHF/UHF. |
| [SDRplay RSPdx-R2](https://www.sdrplay.com/rspdxr2/) `rspdx-r2-a`, `rspdx-r2-b` | SMA A or B, 1 kHz–2 GHz |
| `rspdx-r2-c` | BNC C, 1 kHz–200 MHz |

The three RSPdx-R2 connectors share **one tuner**. Changing inputs gives
successive readings. It cannot provide simultaneous phase measurements.
The Discovery profile is model-specific. The generic OpenWebRX+ `airspyhf`
profile keeps the shared 9 kHz lower limit.

Airspy describes the Ranger as under development. Its planning profile
allows 50 MHz, which falls in the HF+ tuning gap. It rejects channels that
cross 31 MHz because Airspy lists separate HF and VHF/UHF connectors.
This profile adds no live Ranger receiver or firmware updater.

```sh
sdrdsp converter --rf 7.1M --input airspy-hf-discovery --bandwidth 3k
sdrdsp converter --rf 10489.75M --preset ku-9750 --input rspdx-r2-a --bandwidth 3k --lo-ppm 1 --radio-ppm 20 --json
```

The second command plans a **QO-100 receive** channel. Check that the LNB
actually receives 10,489.75 MHz and uses a 9,750 MHz LO. The nominal IF is
739.75 MHz. An assumed 1 ppm residual LNB drift contributes 9,750 Hz and
20 ppm at the receiver contributes about 14,795 Hz. Including the 3 kHz
channel, the indicated tuning interval extends from about 739.723956 to
739.776046 MHz. This fits either SMA input but exceeds the BNC and
Discovery limits. Substitute measured worst-case tolerances after warm-up
and over temperature. A free-running LNB can drift far more. Keep the
[LNB supply isolated](#satellite-dish-converters) from every receiver.

## Using the oscilloscope and the logic analyzer

- **Before a clock input**: the GPSDO output's shape and levels into the
  real load (the radio's input, or 50 Ω for an attenuator chain). Square,
  between 0 V and the input's limit (3.3 V HackRF, 1.8 V bladeRF).
- **Supplies**: the 5 V on the powered USB hub and on the bias tee under
  load. Dips when an LNA or the bladeRF's XB-300 switches on explain
  dropouts that the bench shows as overflows.
- **TX tests**: with a 1PPS from the GPSDO on one logic analyzer channel and
  the PTT or relay line on another, the TX guard's pause and resume are
  visible to the millisecond.
- **Not on the antenna side**: an oscilloscope probe has no business on a
  receiver input carrying RF; measure RF with the SDRs themselves.

## Input limits

Too much signal at the input overloads a receiver (false signals all over
the band) long before it destroys it. Keep strong signals out with filters
and attenuators, and never connect a transmitter to a receiver without an
attenuator.

| Radio | Damage limit at the antenna input | Notes |
| --- | --- | --- |
| HackRF One | −5 dBm ([HackRF One docs](https://hackrf.readthedocs.io/en/latest/hackrf_one.html)) | The most fragile. The RF amp (about 11 dB) makes overload easier: leave it off near strong signals |
| RTL-SDR Blog V3, NESDR | check the maker's page | 8-bit: overloads easily; the V3's bias tee feeds 4.5 V into the antenna socket when on (the NESDR has none) |
| Airspy R2 | check the maker's page | Bias tee on only for the SpyVerter or a powered LNA |
| bladeRF x115 | check the maker's page | With the XB-300 the LNA sits in front: treat it as more fragile |

As a rule for the box: no more than about −10 dBm into any of them.

## Filters

- **FM broadcast band-stop (88–108 MHz)** in front of every radio used
  below 300 MHz, if you are near an FM transmitter. Without it the RTL
  sticks and the HackRF show FM stations everywhere.
- **Band-pass for the job**: a 1090 MHz filter (and LNA, see below) for
  ADS-B, a 137 MHz filter for weather satellites, the XB-200's own filter
  banks for 6 m and 2 m on the bladeRF.
- **Low-pass on HF** (SpyVerter path): a 30 or 60 MHz low-pass keeps VHF
  out of the up-converter.
- **On the transmitters**: a band-pass filter stays in line even with an
  antenna; both radios have strong harmonics
  ([hardware.md](hardware.md#transmit-bench)).

## LNAs and the bias tee

An LNA helps only at the antenna end of a long cable, never at the radio
end of a short one. Use filtered LNAs (filter before the amplifier) so a
strong out-of-band signal does not overload the LNA itself.

The RTL-SDR Blog V3/V4 (4.5 V, 180 mA), the Airspy (4.5 V) and the HackRF
(3.0-3.3 V, 50 mA) can power an LNA or the SpyVerter over the coax (bias
tee); the NESDR and the bladeRF x115 cannot. sdrbox keeps it off unless the
stations file says `bias_tee: true` ([bias-tee.md](bias-tee.md)). Two rules:

1. Bias tee on only for the radio whose antenna path has a powered device.
   Into a DC-shorted antenna (many loops, folded dipoles, some splitters) it
   shorts the supply and can damage the radio.
2. Splitters and filters in the line must pass DC, or the LNA gets nothing.

## One antenna, several radios

A resistive or transformer splitter costs at least 3.5 dB per two ways
(7 dB for four). Put the LNA before the splitter, not after. Only one port
may supply bias power. A splitter does not isolate well: a transmitter on
one port reaches the others almost unattenuated, so the TX radios never
share a splitter with receivers.

## Transmitting in the same box

The HackRF and the bladeRF can transmit while four receivers sit next to
them. A few milliwatts into an antenna a metre away can reach the
receivers' damage limits.

- **TX guard**: `sdrdsp tx-test` asks sdrbox first. sdrbox pauses every
  running receive station tuned within `tx_guard: guard` of the TX
  frequency (default 20 MHz) and those listed under `pause`, frees the
  transmitting radio, and starts them again afterwards, or after
  `max_seconds` at the latest. Without a reachable sdrbox, `tx-test`
  refuses unless you add `--no-guard`. `GET /api/tx` shows the state. The
  dashboard's [TX page](transmit.md) keeps receivers paused until its
  transmitter process exits, even if shutdown takes longer than planned.
- **Separation**: TX antennas away from RX antennas, ideally cross-polarised
  or on another mast; tens of dB of isolation matter more than any setting.
- **Power**: the bladeRF with the XB-300 amplifier draws more current than a
  USB 2 port gives. Use a USB 3 port (`sudo sdrbox doctor` warns when the
  bladeRF negotiated USB 2) or a powered USB 3 hub.

## Clock reference

The 10 MHz GPSDO is the box's reference. The HackRF (CLKIN) and the Airspy
R2 can run from it, the bladeRF's oscillator is trimmed to it, and the RTL
sticks are measured against carriers derived from it. Levels, wiring and
the order of the measurements: [bringup.md](bringup.md#clock-reference).
Use a distribution amplifier or suitable splitter. For the
[bladeRF Classic J71 input](bladerf.md#add-a-gps-reference-on-j71), use a
separate logic buffer and verify 0–1.8 V under the intended load before
connection. A fixed attenuator alone cannot establish a safe level.

## Grounding and lightning

- Ground the mast and every coax shield at the building entry, with a
  lightning arrestor (gas discharge type) per feed line, connected to the
  building's earth with a short, thick wire.
- Disconnect outdoor antennas when a storm comes; no arrestor protects a
  receiver input against a direct strike.
- A ground loop between the PC, the hub and the mast shows as hum and noise
  spikes: one earth point for everything.

## Interference from the PC itself

USB 3 ports and cables radiate around 2.4 GHz and can raise the noise floor
of anything nearby; switching power supplies radiate on HF. Ferrite chokes
on the USB cables, short shielded USB cables, the radios a little away from
the PC, and a linear or well-filtered supply for the hub all help. Compare
`sdrbox bench` levels with the PC's USB 3 devices on and off.

## Heat

The RTL V3 and the HackRF get hot in a closed case. Keep air moving past
the radios; the metal-cased RTL V3 drifts a little in frequency as it warms
up, which `sdrbox bench --carrier` shows as a ppm change between a cold and
a warm run. `/metrics` reports the hottest sensor in the PC
([monitoring.md](monitoring.md)).
