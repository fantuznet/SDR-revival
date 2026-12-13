# RF front end: antennas, filters, power and safety

Software cannot fix what happens before the antenna socket. This page
collects what to put between the antennas and the five radios, and the
limits that keep them alive. It is a checklist for the bench, not a
design for a particular mast.

## Input limits

Too much signal at the input overloads a receiver (false signals all over
the band) long before it destroys it. Keep strong signals out with filters
and attenuators, and never connect a transmitter to a receiver without an
attenuator.

| Radio | Damage limit at the antenna input | Notes |
| --- | --- | --- |
| HackRF One | −5 dBm ([HackRF FAQ](https://hackrf.readthedocs.io/en/latest/faq.html)) | The most fragile. The RF amp (14 dB) makes overload easier: leave it off near strong signals |
| RTL-SDR Blog V3, NESDR | check the maker's page | 8-bit: overloads easily; the V3's bias tee feeds 4.5 V into the antenna socket when on |
| Airspy R2 | check the maker's page | Bias tee on for the SpyVerter only |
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

The RTL V3, the Airspy and the HackRF can power an LNA or the SpyVerter over
the coax (bias tee). Two rules:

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
  refuses unless you add `--no-guard`. `GET /api/tx` shows the state.
- **Separation**: TX antennas away from RX antennas, ideally cross-polarised
  or on another mast; tens of dB of isolation matter more than any setting.
- **Power**: the bladeRF with the XB-300 amplifier draws more current than a
  USB 2 port gives. Use a USB 3 port (`sudo sdrbox doctor` warns when the
  bladeRF negotiated USB 2) or a powered USB 3 hub.

## Clock reference

One 10 MHz reference (a GPSDO) can discipline three of the radios: the
HackRF on CLKIN, the Airspy R2 on its clock input, and the bladeRF's
oscillator through its trim DAC. That removes the ppm error altogether and
keeps the radios in step with each other. Without one, measure each radio's
error with `sdrbox bench --carrier` ([bringup.md](bringup.md#clock-reference))
and set `ppm:` per device.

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
