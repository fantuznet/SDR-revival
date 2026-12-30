# Bring-up test plan

The first time on real hardware, in order. Each step has a number that
passes or fails, so a result can be written down and compared later. One
issue per step is open in the
[Hardware bring-up milestone](https://github.com/fantuznet/sdr-revival/milestones)
(issues 8 to 13). Report each with the "Hardware report" issue form, the
`sdrbox bench` table and a `sudo sdrbox doctor` report.
Without a signal generator, a [small clock generator board](signal-generator.md) with an
attenuator gives a carrier for the clock tests.

[Field tests](field-tests.md) lists which of these steps, and which other parts of the box,
have been seen to work on a real radio. [Your first evening](first-evening.md) goes on where
this plan ends.

Nothing here transmits, except step 7, which is optional and needs your
licence.

## What to have on the bench

| Item | Why |
| --- | --- |
| 50 Ω SMA terminator for each radio | Noise floor with nothing connected: a clean number to compare radios and days |
| One wideband antenna, a short SMA cable, an FM band-stop filter | First signals; the filter avoids overload near FM transmitters (see [rf-frontend.md](rf-frontend.md)) |
| 10 MHz GPSDO, 40–50 dB of SMA attenuators, an SMA T or splitter | The clock reference for every radio (see "Clock reference" below) |
| Oscilloscope | GPSDO level and shape before it goes into a clock input; USB 5 V and LNA supply ripple |
| Logic analyzer | Optional: timing of the GPSDO's 1PPS, a PTT or relay line during TX tests |
| Powered USB 2 hub (ideally one [uhubctl](https://github.com/mvp/uhubctl) can switch) | The RTL sticks; lets sdrbox power-cycle a hung stick |
| 30 dB SMA attenuator, dummy load, band-pass filter | Only for step 7 (TX) |

## Clock reference

The box's reference is the 10 MHz GPS-disciplined oscillator (GPSDO). Every
frequency measurement in this plan traces back to it: the radios that can
take 10 MHz run from it directly, and every other radio is measured against
a carrier derived from it. Switzerland has switched off 2G, so the usual GSM
tool (kalibrate) finds nothing here anyway.

Before connecting anything, look at the GPSDO output on the oscilloscope
into a 50 Ω load and into high impedance: shape (square or sine), high and
low level, and that it never goes below 0 V. Many GPSDOs have a sine output
of +7 to +13 dBm that swings negative; that one must not go into a 3.3 V
clock input.

### Radios that take the 10 MHz

| Radio | Input | What it wants | What you can check |
| --- | --- | --- | --- |
| HackRF One | CLKIN (SMA) | 10 MHz square, 3.3 V, never above 3.3 V or below 0 V; high impedance ([HackRF docs](https://hackrf.readthedocs.io/en/latest/external_clock_interface.html)) | `hackrf_clock -i` says "clock signal detected"; stock firmware selects at stream start. Check shared P22 and [PortaPack routing](clock-reference.md#checking-a-receiver-on-debian) first |
| bladeRF Classic x40 / x115 | **J71 pin 1** signal, **J71 pin 2** ground | 10 MHz or 1 PPS logic, **0–1.8 V** including transients. Verify pin 1 and scope the receiver end under the intended load before connecting. Use level conversion for 3.3 V. | [Cabling and tamer setup](bladerf.md#add-a-gps-reference-on-j71). Leave CLK (J62) disconnected with the XB-200. Check both modes with `sdrbox clock`. |
| Airspy R2 | MCX reference input | [10 MHz, 3.3 V CMOS](https://github.com/airspy/airspyone_host/wiki/Troubleshooting#how-to-check-external-clock-is-active) for the [R2](https://airspy.com/airspy-r2/) firmware plan. One R2 accepted about 0.1 to 2.15 V from an LBE-1418 at 32 mA; verify the level at the receiver | Check input selection and PLL status after USB startup |
| RTL-SDR Blog V3, NESDR | none (only by modifying the board) | | measured against the reference, `ppm:` in the stations file |

Mark the radios that run from the reference with `clock: external` in the
stations file. sdrbox then refuses a `ppm:` for them (they need none), and
`sdrbox bench --carrier` fails them if they read more than 0.2 ppm off,
which warrants checking the reference path and measurement quality.
On a Classic, select `clock: external` for an active J71 tamer or a standalone
[J62 input](bladerf.md#when-to-use-j62). With only a stored trim, leave
`clock: internal` and use the measured ppm.
`sdrbox clock` reports the evidence available from each idle radio, compares it
with `clock:`, and shows the GPSDO's fix and PPS when gpsd sees its receiver
([clock-reference.md](clock-reference.md)).

The SpyVerter makes its 120 MHz shift from its own oscillator: anything
received through it carries the SpyVerter's error on top of the Airspy's,
so calibrate HF with an HF carrier (below), not by trusting the Airspy's
lock. The SpyVerter R2 also has an
[internal 10 MHz reference input](https://airspy.com/spyverter-r2/), a u.FL
connector on the board [next to the output SMA](https://www.rtl-sdr.com/a-review-of-the-spyverter-r2/).
It has not been tried here and the level it needs is not documented in
those sources ([#10](https://github.com/fantuznet/SDR-revival/issues/10)).

### Carriers for the other radios

Use one of these as `sdrbox bench --carrier F`, best first:

1. **Harmonics of the GPSDO itself.** A 10 MHz square wave also carries
   every odd multiple: 30, 50, 70 ... 150 MHz. Through 40 to 50 dB of
   attenuation into the radio they are carriers at exactly known
   frequencies, with nothing transmitted. Try `--carrier 150M`; the bench
   needs 10 dB of SNR and says so when the line is too weak.
2. **The HackRF on CLKIN as a signal source**, cabled into a dummy load
   with an attenuator chain (at least 60 dB to the receiver): `sdrdsp
   tx-test hackrf 144.3M cw --callsign HB9GUS --dummy-load
   --carrier-seconds 45 --no-guard` while `sdrbox bench --carrier 144.3M
   --seconds 30` runs. This is a transmission: amateur band, your licence,
   into a dummy load only. `--no-guard` because sdrbox is stopped for the
   bench.
3. **Atomic-clock carriers** for the HF path: DCF77 on 77.5 kHz or ALS162 on
   162 kHz (France), through the SpyVerter or RTL direct sampling.
4. **A strong local FM station**: good to about 1 ppm, enough to find a
   badly wrong stick, not to calibrate a TCXO.

Write each RTL stick's result into the stations file as `ppm:` under the
device. sdrbox then passes it to every decoder, sdrdsp job and OpenWebRX+.

## Steps and pass marks

Stop sdrbox before benching (`sudo systemctl stop sdrbox`): `sdrbox bench`
opens the radios itself.

| Step | Issue | Do | Pass |
| --- | --- | --- | --- |
| 1. Host | #8 | `sudo sdrbox doctor`; check "USB link per radio" and the USB tree | Every radio on the link it needs (bladeRF 5000 Mbit/s, others 480), usbfs limit 0, no USB errors in the kernel log |
| 2. Each radio alone, terminator on | #9 to #12 | `sdrbox bench <name> --seconds 60` | 0 dropped samples, rate within 0.5 %, level recorded |
| 3. Clock | #9 to #12 | GPSDO on the radios that take it; `sdrbox bench --carrier <F> --seconds 30` with a carrier from the GPSDO | `clock: external` radios within 0.2 ppm of the test carrier; each RTL stick's ppm written to the stations file, the Blog V3 within about 2 ppm of 0 |
| 4. First signals, antenna on | #9 to #12 | OpenWebRX+ or `sdrdsp rx`: FM broadcast, airband; the ADS-B station with its own antenna ([adsb.md](adsb.md)) | Audio clear; aircraft on the map at :8078 and in the dashboard feed |
| 5. All together | #13 | `sdrbox bench --together --seconds 600` | 0 dropped samples on every radio over 10 minutes |
| 6. Long run | #13 | `sudo systemctl start sdrbox`, 24 hours with the usual stations | Health log clean; `sdrbox_stream_overflows_total` and `sdrbox_usb_errors_total` stay at 0 ([monitoring.md](monitoring.md)); temperatures below 70 °C |
| 7. TX (optional) | #11, #12 | `sdrdsp tx-test` into the attenuator and dummy load, with sdrbox running | Refused outside the band list; the TX guard pauses nearby receive stations and resumes them ([rf-frontend.md](rf-frontend.md#transmitting-in-the-same-box)) |

If step 5 drops samples: move the HackRF or the Airspy to the other USB
controller, then a PCIe USB 3 card ([hardware.md](hardware.md#usb-layout)).
If step 6 shows USB errors: a different cable or powered hub first, then
`power: {hub, port}` and `sdrbox serve --auto-power-cycle`.

## Reading a bench report

[Compare two saved reports](receiver-performance.md#how-to-measure-a-gain)
offline before drawing conclusions about firmware, host or driver changes.

```text
| Radio | Check | Result | Detail |
| rtl-v3 (rtlsdr) | dropped samples | PASS | 0 overflows in 60 s |
| rtl-v3 (rtlsdr) | sample rate | PASS | 2.4000 of 2.4 MS/s |
| rtl-v3 (rtlsdr) | level | INFO | -47.3 dBFS, DC -38.1 dBFS |
| rtl-v3 (rtlsdr) | clock | WARN | +3.12 ppm measured, stations file has 0: set `ppm: 3.1` under devices: rtl-v3 |
```

- **dropped samples**: overflow reports from the driver, and signal that is
  missing by the clock without a report ("0.0066 s missing"). Anything above 0
  is a USB, CPU or power problem, never normal. One report can stand for a lot of
  signal, and how much depends on the radio
  ([monitoring.md](monitoring.md#what-one-overflow-means)).
- **sample rate**: samples that really arrived per second. Far below the
  asked rate means the radio or its USB link cannot keep up.
- **level**: total power in dBFS. With a terminator it is the radio's own
  noise at that gain. Compare it with the next run, not with other radios.
- **clock**: positive ppm means the radio's clock runs fast. A sudden change
  between runs points to temperature or a failing oscillator.

Reports are kept as JSON in `/var/lib/sdrbox/bench/`.
