# Bring-up test plan

The first time on real hardware, in order. Each step has a number that
passes or fails, so a result can be written down and compared later. One
issue per step is open in the
[Hardware bring-up milestone](https://github.com/fantuznet/sdr-revival/milestones)
(issues 8 to 13). Report each with the "Hardware report" issue form, the
`sdrbox bench` table and a `sudo sdrbox doctor` report.

Nothing here transmits, except step 7, which is optional and needs your
licence.

## What to have on the bench

| Item | Why |
| --- | --- |
| 50 Ω SMA terminator for each radio | Noise floor with nothing connected: a clean number to compare radios and days |
| One wideband antenna, a short SMA cable, an FM band-stop filter | First signals; the filter avoids overload near FM transmitters (see [rf-frontend.md](rf-frontend.md)) |
| A known carrier for clock calibration | See "Clock reference" below |
| Powered USB 2 hub (ideally one [uhubctl](https://github.com/mvp/uhubctl) can switch) | The RTL sticks; lets sdrbox power-cycle a hung stick |
| 30 dB SMA attenuator, dummy load, band-pass filter | Only for step 7 (TX) |

## Clock reference

`sdrbox bench --carrier F` measures each radio's clock error in ppm from a
carrier at a known frequency. Switzerland has switched off 2G, so the usual
GSM tool (kalibrate) finds nothing here. Options, best first:

1. A signal generator locked to a 10 MHz GPS reference (GPSDO). The HackRF
   (CLKIN) and the Airspy R2 (external clock input) can also take that 10 MHz
   directly, and the bladeRF's oscillator can be locked to it or to 1PPS
   ([Taming your VCTCXO](https://github.com/Nuand/bladeRF/wiki/Taming-Your-VCTCXO)).
2. A carrier steered by an atomic clock: DCF77 on 77.5 kHz or ALS162 on
   162 kHz (France), through the SpyVerter or RTL direct sampling. This
   checks the HF path only.
3. A strong local FM station's carrier: good to about 1 ppm, enough to find
   a badly wrong stick, not to calibrate a TCXO.

Write the result into the stations file as `ppm:` under the device. sdrbox
then passes it to every decoder, sdrdsp job and OpenWebRX+.

## Steps and pass marks

Stop sdrbox before benching (`sudo systemctl stop sdrbox`): `sdrbox bench`
opens the radios itself.

| Step | Issue | Do | Pass |
| --- | --- | --- | --- |
| 1. Host | #8 | `sudo sdrbox doctor`; check "USB link per radio" and the USB tree | Every radio on the link it needs (bladeRF 5000 Mbit/s, others 480), usbfs limit 0, no USB errors in the kernel log |
| 2. Each radio alone, terminator on | #9 to #12 | `sdrbox bench <name> --seconds 60` | 0 dropped samples, rate within 0.5 %, level recorded |
| 3. Clock | #9 to #12 | `sdrbox bench --carrier <F> --seconds 30` | ppm measured and written to the stations file; the RTL Blog V3 and the Airspy within about 2 ppm of 0 |
| 4. First signals, antenna on | #9 to #12 | OpenWebRX+ or `sdrdsp rx`: FM broadcast, ADS-B on 1090 MHz, airband | Audio clear; ADS-B messages in the dashboard feed |
| 5. All together | #13 | `sdrbox bench --together --seconds 600` | 0 dropped samples on every radio over 10 minutes |
| 6. Long run | #13 | `sudo systemctl start sdrbox`, 24 hours with the usual stations | Health log clean; `sdrbox_stream_overflows_total` and `sdrbox_usb_errors_total` stay at 0 ([monitoring.md](monitoring.md)); temperatures below 70 °C |
| 7. TX (optional) | #11, #12 | `sdrdsp tx-test` into the attenuator and dummy load, with sdrbox running | Refused outside the band list; the TX guard pauses nearby receive stations and resumes them ([rf-frontend.md](rf-frontend.md#transmitting-in-the-same-box)) |

If step 5 drops samples: move the HackRF or the Airspy to the other USB
controller, then a PCIe USB 3 card ([hardware.md](hardware.md#usb-layout)).
If step 6 shows USB errors: a different cable or powered hub first, then
`power: {hub, port}` and `sdrbox serve --auto-power-cycle`.

## Reading a bench report

```text
| Radio | Check | Result | Detail |
| rtl-v3 (rtlsdr) | dropped samples | PASS | 0 overflows in 60 s |
| rtl-v3 (rtlsdr) | sample rate | PASS | 2.4000 of 2.4 MS/s |
| rtl-v3 (rtlsdr) | level | INFO | -47.3 dBFS, DC -38.1 dBFS |
| rtl-v3 (rtlsdr) | clock | WARN | +3.12 ppm measured, stations file has 0: set `ppm: 3.1` under devices: rtl-v3 |
```

- **dropped samples**: overflow reports from the driver. Anything above 0 is
  a USB, CPU or power problem, never normal.
- **sample rate**: samples that really arrived per second. Far below the
  asked rate means the radio or its USB link cannot keep up.
- **level**: total power in dBFS. With a terminator it is the radio's own
  noise at that gain. Compare it with the next run, not with other radios.
- **clock**: positive ppm means the radio's clock runs fast. A sudden change
  between runs points to temperature or a failing oscillator.

Reports are kept as JSON in `/var/lib/sdrbox/bench/`.
