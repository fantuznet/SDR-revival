# Airspy models, firmware and GPS references

With the receiver idle, run `sdrbox firmware status --offline`. This skips
online release checks and still probes local radios. Record the full serial,
firmware string and advertised sample rates. Confirm the model on the
enclosure before changing firmware or attaching a clock.

What SDR box does with an HF+: [Airspy HF+](airspy-hf.md). Firmware for the R2 by others:
[community firmware](airspy-community-firmware.md).

| Model | Identification and firmware | GPS-disciplined oscillator (GPSDO) |
| --- | --- | --- |
| Airspy One R0 | `airspy_info` can report `AirSpy NOS` for either R0 or R2. Check the board revision. | Verify the connector and wiring for that revision before considering an external clock. |
| [Airspy One R2](https://airspy.com/airspy-r2/) | NOS with Si5351C. Check the clock source and loss flags at idle. | Stock rc10-6 selects a 10 MHz reference on MCX at power-up when present. |
| [Airspy Mini](https://airspy.com/airspy-mini/) | `AirSpy MINI` uses the same stock One image. Check the advertised rates. | Internal oscillator. No Si5351C or documented external clock input. |
| [HF+ original / Dual Port](https://airspy.com/airspy-hf-plus/) | `airspyhf_info` part ID 1. Use the HF or VHF antenna socket for the band. | Both sockets are RF inputs. No documented reference input. |
| [HF+ Discovery](https://airspy.com/airspy-hf-discovery/) | Part ID 2. One switched RF input. Check the first samples after a rate change. | Internal clock with tuning correction. No documented reference input. |
| [Ranger](https://airspy.com/airspy-ranger/) | Part ID 3. Report only. No verified firmware package. | Airspy lists a 10 MHz MCX clock connector and a trimmable VC-TCXO. Confirm direction, electrical limits and lock indication with Airspy before use. |

## Check the firmware family

**Airspy One.** Board ID 0 alone cannot identify a model. At startup,
[rc10-6 checks for the Si5351C](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L420-L437)
and selects the NOS configuration if it responds. Otherwise it selects Mini.
The [standard rate lists](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc10)
are 10 and 2.5 MS/s for NOS and 6 and 3 MS/s for Mini. The Mini also has
an [alternate 10 MS/s configuration](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_mini_conf.c#L209-L235).
**10 MS/s alone is ambiguous.**
The R2 has [rates it does not list](#rates-that-the-r2-does-not-list) too.

- [rc8](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc8)
  introduced actual SPI flash reads. Earlier firmware returned internal
  memory. Do not rely on those reads for a backup or rollback.
- [rc9](https://github.com/airspy/airspyone_firmware/releases/tag/v1.0.0-rc9)
  unified tuner correction across R0, R2 and Mini. For older or unknown
  versions, confirm the calibration procedure with Airspy. Review
  [backup and recovery limits](firmware.md#airspy-one-backups) before any write.

**HF+ and Ranger.** Use the [part ID](https://github.com/airspy/airspyhf/blob/2e2bf92e989fea791f5065caaa1d0a5b9e2c2919/libairspyhf/src/airspyhf.h#L81-L87).
If the ID is unknown, stop at identification. For Dual Port and Discovery, use only Airspy's
Windows updater from the model page. The [firmware history](https://airspy.com/downloads/hfplus_changelog.txt)
lists R6.0.1 and special recovery for the original R1.00.00. A retry after
a failed update does not guarantee rollback. Never use an Airspy One image
or flash tool on these receivers. If streaming starts but no samples arrive,
check the advertised rates and [stop before switching rates](https://github.com/airspy/airspyhf/issues/68).

## Rates that the R2 does not list

Stock firmware has a [second table](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_nos_conf.c#L215-L283)
for the R2 with **12, 6 and 4.096 MS/s**. The radio does not report them, so programs show
only 10 and 2.5. A program that asks libairspy for one of them by its value should get it.
SDR box does not offer them for an R2.

| I/Q rate | USB, 16 bit | USB, packed |
| ---: | ---: | ---: |
| 12 MS/s | 48 MB/s | 36 MB/s |
| 10 MS/s | 40 MB/s | 30 MB/s |
| 6 MS/s | 24 MB/s | 18 MB/s |
| 4.096 MS/s | 16.4 MB/s | 12.3 MB/s |

Tried on one R2 with stock firmware on 31 December 2026, at 6 and 4.096 MS/s
([figures](https://github.com/fantuznet/SDR-revival/issues/586)):

- A minute has the right number of samples. On a 10 MHz clock both rates are exact, within
  0.025 ppm of a DAB+ transmitter.
- The rates come from another clock circuit in the chip than 10 and 2.5 MS/s, and **the radio
  adds lines of its own**. At 4.096 MS/s about 20 of them stand in the picture at low and
  middle gain, the strongest 76 dB below full scale and 0.576 MHz above the centre. At
  6 MS/s there is one that comes and goes, 1 MHz below the centre, 72 to 77 dB below
  full scale. At 10 and 2.5 MS/s there was at most one, at -84 dB.
- 12 MS/s was not tried, and neither were the packed samples.

## Check the reference separately

On R2, verify the [10 MHz, 3.3 V CMOS signal](https://github.com/airspy/airspyone_host/wiki/Troubleshooting#how-to-check-external-clock-is-active)
under load before connection. Start the GPSDO first. A signal attached
later can appear while the crystal remains selected. Check the
[selected source and GPSDO lock independently](clock-reference.md#checking-a-receiver-on-debian).
The [external clock plan](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L482-L499)
bypasses the stored crystal correction.

On HF+, the [driver applies a signed correction to tuning](https://github.com/airspy/airspyhf/blob/2e2bf92e989fea791f5065caaa1d0a5b9e2c2919/libairspyhf/src/airspyhf.c#L1536-L1544).
The 1 ppb setting step says nothing about sample-clock lock, phase or UTC
alignment. Avoid compensating the same error again in the station settings.
Keep the GPSDO output off GPIO. For an RF test signal, use isolation and
attenuation and verify the level before connecting to the antenna input.

## Simulate an RF pilot for HF+

These commands generate I/Q samples in memory. They need no hardware.
They model a stable 10 MHz tone, 100 kHz above the tuning frequency to
avoid DC. They do not change any stored correction.

```sh
sdrdsp bench simulate 9.9M --rate 768k --seconds 1 --carrier 10M --simulate-ppm 0.5
sdrdsp bench simulate 9.9M --rate 768k --seconds 1 --carrier 10M --simulate-ppm -0.5
```

A fast clock shifts the tone down by about 5 Hz. A slow clock shifts it
up by the same amount. Check the sign of `ppm` and compare
`carrier_offset_hz` with 100,000 Hz. A missing pilot gives no ppm reading.
Reject a run with dropped samples even if the tone appears accurate.
This tests the estimator with a shared synthetic tuning and sampling
error. It cannot prove hardware lock, calibrate a physical HF+ or
distinguish sample-rate error from tuning error on its own.

For the R2, use [separate clock snapshots](receiver-performance.md#check-the-r2-reference)
to compare the reference before and after each run. A 10 MHz RF pilot is
below the R2's native tuning range.
