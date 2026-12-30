# Airspy HF+ Dual Port and Discovery

What SDR box does with an Airspy HF+, and what this radio cannot do.

**Nobody has tried this on a real HF+ yet.** The code was tested with simulated radios, and
through GNU Radio and SoapySDR with a stand-in driver. What is left to try is in
[Field tests](field-tests.md) and in
[#563](https://github.com/fantuznet/SDR-revival/issues/563).

## What the radio is good for

| | Airspy HF+ |
| --- | --- |
| Range | 9 kHz to 31 MHz and 64 to 260 MHz. The Discovery is rated from 0.5 kHz; SDR box keeps to the range that both models share |
| Not in its range | 31 to 64 MHz, and everything above 260 MHz |
| Rate | 768 kS/s in every firmware |
| USB load | about 6 MB/s: any USB 2 port, or a Raspberry Pi |
| Bias tee, clock input | none |

It is a radio for short wave without a converter, and for narrow signals on 2 m, in the air
band and on the marine band. It is too narrow, or tunes too low, for the jobs in the second
column:

| Works | Does not |
| --- | --- |
| Short wave, FT8 and WSPR | Aircraft (ADS-B), 1090 MHz |
| APRS, ships (AIS), aircraft messages (ACARS), airband | Sensors at 433 and 868 MHz, 70 cm, pagers |
| Recording a Meteor-M satellite at 137.9 MHz | DAB+, 2 MS/s |
| Time signals, very low frequency (SID, sferics) | GPS, 1575 MHz |
| [Network watch](network-watch.md) between 64 and 260 MHz | TETRA, 380 to 430 MHz |

The whole list is in [platforms.md](platforms.md). The dashboard and `sdrdsp` refuse a
frequency or a rate that the radio does not have, and say why.

The Dual Port has one antenna socket for short wave and one for VHF. The Discovery has one for
both. [Models and firmware](airspy-families.md) has the details.

## Install the driver

`sudo ./scripts/01-install.sh` and the images bring everything. By itself:

```sh
sudo sdrbox extras install airspy-hf   # or: sudo ./scripts/14-airspy-hf.sh
sdrbox devices                         # the radio, with its serial
./scripts/02-check-devices.sh airspyhf # opens it and streams 768 kS/s
```

| System | Where the driver comes from |
| --- | --- |
| Ubuntu | the package `soapysdr-module-airspyhf` |
| Debian 13, Raspberry Pi OS | built from source at a [pinned release](../sdrbox/src/sdrbox/decoder-pins.txt), because Debian 13 has no package of it |
| Windows | in the bundle, from conda-forge |
| OpenWebRX+ container | its own copy |

A radio that is plugged in while its driver is missing shows up in `sdrbox doctor` with the
command to install it.

## What setup proposes

| Computer | Stations |
| --- | --- |
| PC with Linux | `airspyhf-web`: OpenWebRX+ on 40 m, 20 m and 2 m. It starts by hand |
| PC with Windows | APRS and ships, by hand. There is no OpenWebRX+ |
| Raspberry Pi or another edge node | shared with the main box |

You can add others, for example:

```yaml
devices:
  hf: {match: {driver: airspyhf, serial: "A74068C82F531693"}}
stations:
  aprs: {device: hf, run: decoder, decoder: direwolf, freq: 144.8M}
  meteor: {device: hf, run: recorder, freq: 137.9M, seconds: 900, autostart: false}
```

## Sample rates

SDR box opens the radio at 768 kS/s, because every firmware has that rate. The decoders get a
slice of it. A recording is made at 192, 384 or 768 kS/s.

Some firmware versions have other rates too: 256, 456, 512, 650, 912, 1024 or 1475 kS/s.
`SoapySDRUtil --probe=driver=airspyhf` lists what yours has. To use one in OpenWebRX+, write
`rate: 912k` on the station.

The driver takes an unknown rate without an error and keeps the old one. All frequencies on the
page would then be wrong. `sdrdsp` therefore asks the radio for its list first and refuses a
rate that is not in it.

## Gain

By default the radio sets its gain itself. Leave it so unless a strong station nearby disturbs
the reception.

| Stage | Values |
| --- | --- |
| `LNA`, the preamplifier | 0 or 6 dB |
| `RF`, the attenuator | -48 to 0 dB in steps of 6 |

A number sets both: `gain: 6` is the preamplifier on, `gain: -12` is 12 dB of attenuation. Both
switch the automatic gain off. [Tuning by itself](gain.md) at the start of a station is not used
for this radio. `sdrdsp autotune airspyhf 145.5M` tries the steps when you ask for it.

## Known limits

- An older `libairspyhf` can write past its memory while it reads the list of rates; the fix is
  in 1.8.2. Debian 13 and Ubuntu 26.04 have 1.6.8.
- Firmware is only read. Update it with Airspy's own program
  ([how to tell the models apart](airspy-families.md)).
