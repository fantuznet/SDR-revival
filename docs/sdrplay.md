# SDRplay RSP

What SDR box does with an SDRplay receiver, and what you have to install yourself.

**Nobody has tried this on a real RSP yet.** The code was tested with simulated radios only.
What is left to try is in [Field tests](field-tests.md) and in
[#572](https://github.com/fantuznet/SDR-revival/issues/572).

## What the radio is good for

| | SDRplay RSP |
| --- | --- |
| Models | RSP1, RSP1A, RSP1B, RSP2, RSPduo, RSPdx, RSPdx-R2. The network receiver nRSP-ST has no such driver |
| Range | 1 kHz to 2 GHz in one piece, the RSP1 from 10 kHz |
| Rate | 2, 2.048 and whole numbers from 3 to 10 MS/s, and some rates below |
| Resolution | [14 bit up to 6 MS/s](https://sdrplay.com/wp-content/uploads/2026/06/RSP1B_Datasheet.pdf), then 12, 10 and 8 bit as the rate rises |
| Strongest input | [0 dBm](https://sdrplay.com/wp-content/uploads/2026/06/RSP1B_Datasheet.pdf) all the time |
| Clock input | on some models; SDR box does not use it |

It covers short wave without a converter and aircraft at 1090 MHz with one radio. All the
decoders of SDR box run on it: sensors, APRS, ships, aircraft, ACARS, pagers, airband,
satellite recordings, live spectrum, WSPR and FT8, TETRA and DMR. The whole list is in
[platforms.md](platforms.md).

## Install the driver

The driver of an RSP is in two parts. SoapySDRPlay3 is free software, and SDR box builds it.
Below it works SDRplay's own **API service**, a closed program with its own licence. You read
and accept that licence yourself. No script of SDR box does it for you, and no image contains
the program.

1. Get the API for Linux, version 3.15 or later, from
   [sdrplay.com/api](https://www.sdrplay.com/api/). SDRplay tests it on Ubuntu LTS up to 24.04
   only. Debian 13 and Ubuntu 26.04 are not on its list.
2. Run the downloaded file with `sudo` and answer its questions.
3. Plug the receiver in again, and install the rest:

```sh
sudo sdrbox extras install sdrplay   # or: sudo ./scripts/15-sdrplay.sh
sdrbox devices                       # the radio, with its serial
```

Without the API service the last step stops, changes nothing and prints these steps. A radio
that is plugged in while its driver is missing shows up in `sdrbox doctor` with the command.
On Windows, SDR box has no driver for an RSP.

## What setup proposes

A PC with Linux gets the station `sdrplay-web`: OpenWebRX+ on 40 m, 20 m and 2 m. It starts by
hand. On Windows and on a Raspberry Pi the radio stays free. You can add others:

```yaml
devices:
  rsp:
    match: {driver: sdrplay, serial: "2305012345"}
    options: {antenna: Antenna B, rfnotch_ctrl: true}
stations:
  aircraft: {device: rsp, run: decoder, decoder: readsb, freq: 1090M}
  sensors: {device: rsp, run: decoder, decoder: rtl_433, freq: 433.92M, autostart: false}
```

`readsb` has no driver for an RSP. SDR box runs its [own aircraft decoder](adsb.md) in its place.

## Options

| Option | Values |
| --- | --- |
| `antenna` | the input, by its name in the driver: `Antenna A`, `Antenna B`, `Antenna C`, `Hi-Z`, `Tuner 1 50 ohm`, `Tuner 1 Hi-Z` or `Tuner 2 50 ohm`, whichever your model has |
| `mode` | only for an RSPduo: `ST` uses one tuner ([one radio, several entries](openwebrx-devices.md#manual-hf-and-vhf-stations)) |
| `rfnotch_ctrl`, `dabnotch_ctrl` | `true` switches the filter against FM and medium wave, or against DAB, on. Not on every model |
| `agc_setpoint` | the level that the automatic gain aims at, in dBfs |

`SoapySDRUtil --probe=driver=sdrplay` prints what your model has.

## Gain

By default the radio sets its gain itself. Leave it so unless a strong station disturbs the
reception.

A number from 0 to 39 switches the automatic gain off: `gain: 20` is the middle, 39 the most.
The driver counts the other way round, in dB of reduction (`IFGR`, 59 to 20), and SDR box turns
that over. The input stage (`RFGR`) is apart: 0 is its most gain, and the highest number depends
on the model and the band. Set it with
`gain_stages: {IFGR: 40, RFGR: 2}` in an OpenWebRX+ station.
[Tuning by itself](gain.md) at the start of a station is not used for this radio.

## Bias tee

Every model after the RSP1 can power an amplifier through its antenna socket, with 4.7 V and
up to 100 mA. Where there are several sockets, only one of them can:
[antenna B on an RSPdx-R2](https://sdr-kits.net/documents/RSpdx-R2_Datasheet.pdf). Write
`bias_tee: true` ([how, and when not](bias-tee.md)).

## Known limits

- The driver takes an unknown rate without an error and keeps the old one. `sdrdsp` therefore
  refuses a rate that is not in the driver's list.
- The two tuners of an RSPduo work as one radio. Direction finding with both is not supported.
- The OpenWebRX+ container has an API service of its own. Whether it and the service of the
  computer get along was not tried.
- SoapySDRPlay3 0.5.3 is built, the last release before the driver's larger changes of
  autumn 2026. The [table of versions](../sdrbox/src/sdrbox/decoder-pins.txt) has the commit.
