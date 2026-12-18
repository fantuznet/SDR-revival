# Calibration

Measure receiver clock error and drift, compare antennas and choose gain
per band. The dashboard and `sdrbox calibrate` share a measurement log.
The CLI also generates a [calibration report](templates/calibration-report.md).
Automated checks use simulated radios and synthetic signals. Physical
receiver qualification is still pending.

## Measure and save in the dashboard

1. Open **Spectrum & RF → Calibration** (`/spectrum#p-calibration`).
   Choose a free local radio with a serial number. Check antenna power
   before attaching equipment. DAB acquisition now honors the radio's
   [bias tee](bias-tee.md) and driver settings, including on the CLI.
2. Choose **DAB+ · Band III** and **Scan Band III** or a known local channel.
   Alternatively, select **Known carrier** and enter a verified frequency.
   Press **Measure**. DAB captures last 2 or 5 seconds per measurement.
   The carrier check runs for 2 seconds and analyzes up to the first
   4,194,304 samples to bound memory use. Scanning takes
   longer than a single capture. Only one calibration runs at a time.
   **Cancel** stops the capture. The helper has a 90 second deadline.
3. Review the offset and its reference. DAB shows the selected channel,
   frame count, prefix correlation and timing estimate. A carrier
   measurement shows signal-to-noise ratio. Repeat after warm-up and
   cross-check a second reference before changing a correction.
4. Accepted real readings are saved in history even when station editing
   is disabled. **Download recent clock history (JSON)** exports clock
   measurements including GPS. A simulation shows an example only.
5. To change the receiver configuration, enable
   [station editing](dashboard.md#editing-stations) and use **Save … ppm**
   after measuring. The editor validates the stations file, creates a
   backup, writes the selected device's `ppm` and reloads the configuration.
   A receiver with an external clock keeps zero. If the device changes,
   the settings change or you leave the page, measure again before saving.

The controller accepts only the latest verified dashboard measurement per
radio, for 30 minutes or until a restart. It keeps at most 16 pending
corrections. A downloaded file cannot supply a correction. Editing is off by
default. The dashboard view and JSON export cover up to the last 2,048 log
lines within the most recent 1 MiB. If the log reaches 8 MiB, archive it
before taking more readings from this panel. The CLI reads the full log.

### Choosing a reference

The known-carrier field accepts a frequency such as `145M` or `10 MHz`.
Suggestions include international time broadcasts WWV, WWVH and CHU.
Reception depends on region, propagation and antenna. These short readings
use only the carrier frequency. Ionospheric Doppler, fading, nearby tones
and oscillator drift can bias the estimate, particularly on HF. A high
signal-to-noise ratio alone cannot identify the transmitter.

HF reception needs compatible hardware. For example, a supported RTL-SDR
with direct sampling already configured can use an HF reference. The
dashboard keeps the reference at least 100 kHz above the tuning centre.
Above 1.67 GHz it increases the offset to 60 ppm of the reference frequency
to keep the search clear of DC. It checks the radio's range without switching signal
paths or compensating for an external converter's oscillator. DAB requires
normal Band III reception at 2.048 MS/s.

The estimator assumes the ADC and tuner share a clock. It divides the
difference between expected and observed offsets by the tuned frequency
plus the observed offset. Accounting for both clocks matters most on HF.
The carrier check subtracts the DC mean before windowing and rejects
peaks near DC or at a search edge. Both methods require a driver sample
rate readback within 1 Hz of the request. The carrier check also requires
the sustained sample rate to be within 0.5%. A mismatched rate can mimic
a clock error, for example when a driver selects another supported rate.

GSM (2G) frequency correction bursts and UMTS (3G) pilot channels require
their own synchronizers. Their channel centres are unsuitable inputs to a
continuous-carrier estimator. No cellular signal decoding is performed.

## Clock error (ppm)

Every radio's frequency comes from a crystal that is a few ppm off (an old
NESDR can be 30 ppm off; the RTL-SDR Blog V3's TCXO about 1 ppm). At
1090 MHz, 1 ppm is 1.09 kHz. The following are reference choices and
indicative targets. Accuracy depends on the signal and the hardware.

| Method | Needs | Accuracy | Command |
| --- | --- | --- | --- |
| Lock the radio to the 10 MHz GPS reference | A radio with a clock input (HackRF, bladeRF, Airspy R2) | Better than 0.01 ppm; then nothing to correct | [bring-up, clock reference](bringup.md#clock-reference); mark it `clock: external` |
| GPS satellites | An active GPS antenna on the radio (bias tee), one position fix for the ephemeris | A few parts per billion in 1 s | GPS panel, **Measure clock** ([gps.md](gps.md)); runs by itself on idle radios |
| DAB+ broadcast | A Band III antenna (any VHF antenna), a radio that records at 2.048 MS/s | About 0.01 ppm in 10 s | `sdrbox calibrate ppm --dab scan` |
| A carrier you trust | A generator, or the HackRF on the GPSDO sending CW into a dummy load | Depends on the carrier; the GPSDO-locked HackRF is as good as the GPSDO | `sdrbox calibrate ppm --carrier 145.000M` |

An Airspy can also keep its correction in its own flash, so every program
gets it without a `ppm:` line: `sdrbox firmware calibrate airspy --from-log
<name>` after a measurement ([firmware.md](firmware.md#sdrbox-firmware-calibrate-airspy)).
`sdrbox firmware status` shows whether each Airspy R2 and HackRF is really
on the 10 MHz reference.

With a suitable antenna the **GPS** panel can measure idle radios in the
background and [log precise readings](gps.md#how-the-clock-measurement-works).
**DAB+** is a practical starting point where a local ensemble is available.
Single-frequency networks need tight frequency and timing synchronization.
One recording gives two related estimates.

- **timing**: every 96 ms frame starts with the same phase reference
  symbol. A radio whose clock runs fast counts too many samples per frame.
  Locating that symbol in every frame gives the sample-clock error, with
  no ambiguity.
- **carrier**: the cyclic prefix of each OFDM symbol repeats its end; the
  phase between the two gives the frequency offset within +-500 Hz, and
  the timing answer picks which 1 kHz step it is in.

When the tuner and ADC share one crystal, the two estimates should agree.
Disagreement can point to a converter's oscillator, a bad reference input
or poor reception. The dashboard rejects dropped samples, a weak prefix
correlation (below 0.15), fewer than four frames, a timing uncertainty above
0.2 ppm or disagreement beyond the larger of 0.2 ppm and three timing
standard errors. The scan rejects steady tones with high correlation
across the entire symbol. The Airspy R2 cannot record at 2.048 MS/s,
so it is measured with a carrier
(or locked to the GPSDO).

```sh
sudo systemctl stop sdrbox                  # radios are opened directly
sudo sdrbox calibrate ppm --dab scan        # every radio, strongest ensemble
sudo sdrbox calibrate ppm rtl-adsb --dab 12C --seconds 20
sudo sdrbox calibrate ppm hackrf --carrier 145.000M
```

The table says, per radio, the value to put in the stations file
(`devices: <name>: ppm:`). A radio marked `clock: external` must read
within 0.2 ppm, otherwise it is not locked to the reference (cable, level,
or a radio that did not switch over) and the check fails. Without sdrbox:
`python3 -m sdrdsp calibrate dab rtlsdr:serial=00000001 --scan`.

## Drift log

Real clock measurements are appended to `/var/lib/sdrbox/calibration/log.jsonl`
(JSON lines; it goes into `sdrbox backup`). `sdrbox calibrate log` shows
per radio the latest value, the range seen, and the drift per day once
measurements span an hour or more. The dashboard's Calibration panel shows
recent measurements with a small chart. Use a separate `--log` for simulated
CLI clock readings to keep them out of the default log.

Crystals drift most in the first 10 to 20 minutes after power-up and with
room temperature. To see it, measure at power-up and every 10 minutes for
an hour, for example from a systemd timer or cron:

```sh
*/10 * * * * root sdrbox calibrate ppm rtl-adsb --dab 12C --seconds 10 >/dev/null
```

(Only while the radio is free: the measurement needs it to itself.)

## Gain and noise-floor maps

```sh
sudo sdrbox calibrate noise rtl-aprs --antenna roof-collinear \
    --bands 88M:108M,144M:146M,430M:440M --gains 0,10,20,30,40
```

For every band and gain the radio is stepped across the band and each step
measured: noise floor, strongest signal, number of signals 10 dB over the
floor, and how many samples hit full scale. The suggested gain per band is
the highest that does not clip and keeps sample peaks 1 dB under full
scale. The floor rising with gain until it stops rising faster than the
gain is where the antenna's own noise takes over: more gain past that point
adds nothing but overload risk.

`sdrbox calibrate noise` runs `sdrdsp noisemap` on the station's radio and
keeps the result in the calibration log. On a radio sdrbox does not manage
(or with `simulate`), run it directly:

```sh
python3 -m sdrdsp noisemap airspy --bands 1574M:1577M --gains 10,15,20 --antenna gps-patch
```

## Antenna ranking

Measure each antenna on the same radio, same bands, same gains:

```sh
sudo sdrbox calibrate noise rtl-aprs --antenna roof-collinear
sudo sdrbox calibrate noise rtl-aprs --antenna attic-dipole
sudo sdrbox calibrate noise rtl-aprs --antenna discone
sdrbox calibrate antennas
```

Antennas are compared per band at the highest gain at which none clips:
more signals over the floor ranks first, then the strongest signal's
margin. A low floor alone is not a good sign: a deaf antenna is quiet too.
Signals come and go, so measure the antennas back to back, or repeat and
compare. For a true sensitivity number, use a known signal (a beacon, the
GPSDO-locked HackRF through a fixed attenuator) and compare its level.

## Report

`sdrbox calibrate report` writes the summary (radios and clocks, drift,
antenna ranking, suggested gains) in Markdown, ready for the calibration
report issue; `--out FILE` saves it.

## Background

Methods considered from the community, and why these were picked:

- [CalibrateSDR](https://www.rtl-sdr.com/?p=49349) showed DAB+ as a
  calibration source; here it is done with both timing and carrier so the
  two can be cross-checked.
- [LTE-Cell-Scanner](https://www.github.com/brchiu/LTE-Cell-Scanner) also
  works where 2G is gone, but needs a wider, faster radio and its own
  build; DAB+ needs neither.
- [kalibrate-rtl](https://www.github.com/apnof/kalibrate-rtl) (GSM) has
  nothing to listen to in Switzerland.
