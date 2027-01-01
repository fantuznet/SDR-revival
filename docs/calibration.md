# Calibration

Measure receiver clock error and drift, compare antennas and choose gain
per band. The dashboard and `sdrbox calibrate` share a measurement log.
Both can generate a [calibration report](templates/calibration-report.md).
Automated checks use simulated radios and synthetic signals. An
[Airspy R2](https://github.com/fantuznet/SDR-revival/issues/10) and a
[HackRF One](https://github.com/fantuznet/SDR-revival/issues/12) have been
measured on Debian 13; full receiver qualification is still pending.

## Measure and save in the dashboard

1. Open **Spectrum & RF → Calibration** (`/spectrum#p-calibration`).
   Choose a free local radio with a serial number. Check antenna power
   before attaching equipment. Busy receivers are labelled in the list.
   **Rescan USB** updates the inventory after you plug in a radio.
   Calibration uses the radio's configured [bias tee](bias-tee.md) and
   driver settings unless you override antenna power for this measurement.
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
default. The dashboard view, report and JSON export cover up to the last 2,048 log
lines within the most recent 1 MiB. If the log reaches 8 MiB, archive it
before taking more readings from this panel. The CLI reads the full log.

### Antenna power

**Bias tee** offers the configured setting, **Off** or **On** for an
Airspy, HackRF or a switchable RTL-SDR identified by its Blog USB strings
or configuration. A radio without a power setting defaults to off.
The dashboard requires `--allow-edit` to override off with on for a real
receiver. Confirm that the antenna takes DC before each powered capture.
Choosing a different radio clears the override. The stations file stays
unchanged. The CLI offers the same overrides for one named receiver.

```sh
sudo sdrbox calibrate ppm airspy --dab scan --no-bias-tee
sudo sdrbox calibrate noise airspy --antenna passive --no-bias-tee
# Only for a connected LNA rated for this receiver's antenna voltage
sudo sdrbox calibrate noise airspy --antenna powered-lna --bias-tee
sudo sdrbox bias-tee set airspy off
```

**Power may remain on after completion, cancellation or failure.**
Switch it off before reconnecting equipment. Never feed DC into a
shorted antenna, a signal generator or an unprotected receiver.
Power shown in history records the requested setting. It cannot establish
the actual voltage at the connector. SoapyHackRF can report a failed
power change while returning the requested state. If that diagnostic
appears in the helper output, the dashboard and CLI reject the reading
even when the command succeeds. Check the port before rewiring.

API clients should read the receiver's `receiver_id` from
`GET /api/calibration` and send it with `confirm_dc: true` when posting
a powered capture to `/api/calibration/measure` or
`/api/calibration/noise`. This includes inherited
power. Set `bias_tee: false` to override a powered setting on a supported
receiver. Refresh the identity after a restart, configuration change or
radio swap.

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
paths or compensating for an external converter's oscillator. DAB needs
Band III reception and a supported sample rate.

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
| DAB+ broadcast | A Band III antenna and a receiver supporting 2.048 MS/s or an Airspy R2 or Mini | Check the reported timing uncertainty and carrier agreement | `sdrbox calibrate ppm --dab scan` |
| A carrier you trust | A generator, or the HackRF on the GPSDO sending CW into a dummy load | Depends on the carrier; the GPSDO-locked HackRF is as good as the GPSDO | `sdrbox calibrate ppm --carrier 145.000M` |

An Airspy One can keep a crystal correction in flash for all programs.
Before a measurement intended for `sdrbox firmware calibrate airspy --from-log
<name>`, verify the receiver is using its internal clock. For the R2, run
`sdrbox clock` or use **Clock reference → Probe** immediately before
measuring. The [correction checks](firmware.md#sdrbox-firmware-calibrate-airspy)
require a recent DAB+ or carrier measurement tied to the same receiver.
Older logs remain available for inspection. Measure again to create the
identity and source records required for a write.
[Clock reference](clock-reference.md) checks the Airspy R2 PLL status and
HackRF CLKIN presence. A PortaPack can supply its own signal on CLKIN.
The probe cannot identify the GPSDO or measure its frequency.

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
or poor reception. The dashboard and CLI reject dropped samples, a weak prefix
correlation (below 0.15), fewer than four frames, a timing uncertainty above
0.2 ppm or disagreement beyond the larger of 0.2 ppm and three timing
standard errors (at most 0.3 ppm).

A steady tone repeats itself like a cyclic prefix does. The check subtracts
what the tone adds, so a tone alone no longer looks like an ensemble, and one
inside a real ensemble no longer pulls the carrier value. When a tone is all
that was received, the message names its frequency. A tone within 50 ppm of a
multiple of 10 MHz can come from the connected 10 MHz reference itself: try a
channel away from it.

A scan measures the strongest channel first. If that gives no usable result
it tries the next, up to three channels in all and for at most a minute. The
channels it gave up on are listed as `passed_over` in the output.

A calibration that fails, from the dashboard or a schedule, leaves one line
with the reason in the service log (`journalctl -u sdrbox`).

A timing uncertainty above 1 ppm means that no ensemble was received, and the
message says so: `No reliable DAB signal`. `Implausible clock offset` is kept
for a clear signal more than 200 ppm away, which points to a wrong frequency.
History leaves out DAB results from older versions with a timing uncertainty
above 0.2 ppm. They stay in the log file.

The reported ppm is the timing value once it is precise: at least 20 frames
and an uncertainty of 0.02 ppm or less, which a few seconds of a good signal
give. Until then it is the carrier value. The carrier also depends on the
channel. On an Airspy R2 locked to a GPS clock it read -0.009 ppm on 10B and
+0.117 ppm on 12A, where the timing read 0.000 and 0.001 ± 0.002 ppm. A HackRF
One on the same clock read +0.029 and +0.021 ppm by carrier, 0.000 and -0.011
± 0.002 ppm by timing. The steps in which a tuner can be set are the likely
cause ([#210](https://github.com/fantuznet/SDR-revival/issues/210)).

The check removes the DC spike that a HackRF and other zero-IF radios add
at the centre, where DAB has no carrier. Tested on a real HackRF One with
two ensembles, not on a bladeRF.

On a HackRF and an Airspy the check tries three gains for a moment and keeps
the one that receives the ensemble best: 68, 48 and 30 dB on a HackRF, with
the amplifier off, and 45 dB (every stage at its highest) and steps 17 and 9 of
its [linearity preset](gain.md#an-airspy-has-no-gain-in-db) on an Airspy. A weak
ensemble can stay below a HackRF's 8-bit steps at 30 dB. An Airspy
R2 on an antenna with weak signals received only noise on 10B at its default
15 dB, and the ensemble with a quality of 0.80 at 30 dB and 0.89 at 45 dB. Those
were overall gains. The two steps have about the same total as the 30 and 15 dB
of that test, shared out over the stages, and are not yet tried on the radio.
`sdrdsp calibrate dab hackrf 12C --gain 40` sets one gain.

When two transmitters of a network arrive about equally strong, the arrival
time can jump from one to the other within a recording. The check uses the
frames from the one it heard most and leaves the others out (`jumped` in the
`sdrdsp` output). If fewer than 40 % of the frames agree, it gives no value
and asks for another channel. Tested with synthetic signals.

The Airspy R2 and Mini receive at 2.5 and 3 MS/s respectively. For live
DAB, sdrdsp checks the advertised and actual sample rates, then uses SciPy
to filter and convert the samples to 2.048 MS/s. Conversion uses the
nominal rate ratio to preserve the clock error being measured. Live Airspy
captures are limited to 10 seconds per measurement, other radios to 20.
File input still requires 2.048 MS/s. Synthetic signals cover both Airspy
rates in automated tests. The R2 has also measured two live ensembles at
2.5 MS/s, the Mini has not been tried. Verify reception on your hardware
before relying on a correction.

### Airspy troubleshooting

- DAB, carrier checks and noise sweeps query the receiver's advertised
  sample rates. A Mini may reject the R2's 2.5 MS/s and keep sampling at
  6 MS/s. Carrier checks now choose the lowest supported rate automatically.
  Check the capture rate in the result before applying a correction.
- If the rate query fails, free the receiver in Overview and close any
  other software using it. Check the SoapyAirspy driver and USB access,
  then use **Rescan USB**. A failed query and an unsupported rate are
  different conditions.
- If no ensemble is found, try a known local channel and a Band III
  antenna. The SpyVerter R2 passes VHF through when unpowered. Use
  `--no-bias-tee` and check for an external supply. A missing broadcast
  cannot establish a clock error.
- If the example configuration still says `clock: external`, verify the
  10 MHz source is connected. Use `clock: internal` for a standalone
  receiver running on its own crystal.

```sh
sudo systemctl stop sdrbox                  # radios are opened directly
sudo sdrbox calibrate ppm --dab scan        # every radio, strongest ensemble
sudo sdrbox calibrate ppm airspy --dab scan --seconds 5
sudo sdrbox calibrate ppm rtl-adsb --dab 12C --seconds 20
sudo sdrbox calibrate ppm hackrf --dab 10B --gain 48   # a fixed gain in dB
sudo sdrbox calibrate ppm hackrf --carrier 145.000M
```

Release the radio from any other program before testing. If you stopped
the service, run `sudo systemctl start sdrbox` afterwards.
When your account has USB access
and can write the chosen log you can run calibration without `sudo`.
Discovery skips desktop audio and automatic network discovery. The CLI
queries configured drivers only when every radio has a `match.driver`.
A driverless match also checks all supported local SDR drivers to catch
ambiguous devices.

Read the verdict before changing `devices: <name>: ppm:`.

- **INCONCLUSIVE** means the capture could not establish a reliable offset.
  A timing estimate alone can select the wrong 1 kHz carrier step. Check
  reception and retry on a known ensemble, for example
  `sudo sdrbox calibrate ppm hackrf --dab 5C --seconds 20` for channel 5C.
- **INCONCLUSIVE** with "Unplug the radio" is another case: the timing is
  certain, so the clock is known, but the radio tunes beside its frequency.
  On a HackRF this happens when a program sets a gain in the moment after it
  starts the radio. One setting of the mixer chip is lost, and every frequency
  is then about 850 Hz off until the radio is unplugged
  ([#508](https://github.com/fantuznet/SDR-revival/issues/508)). The DAB+
  check and the network watch write that setting again themselves. The check
  says so when it did.
- **FAIL** for a radio marked `clock: external` means a validated reading
  exceeded ±0.2 ppm. Check the 10 MHz input, cable, signal level and clock
  selection. Keep the configured correction at zero. This comparison cannot
  establish whether the radio's PLL has locked.
- **PASS** and **WARN** indicate usable measurements. A warning suggests
  reviewing an internal clock correction after another measurement.

Both **INCONCLUSIVE** and **FAIL** return a nonzero exit status. Neither
adds a reading to the clock history. A **FAIL** against an external clock is
kept in the log as a missed reference (`ppm_miss`), so that the
[clock panel](clock-reference.md#is-the-10-mhz-right-measure-it-against-dab)
does not go on showing an older match. It is never used as a correction. A
scan can still save successful readings from other devices. The summary
counts only readings in the history.

For a standalone DAB measurement without sdrbox, use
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

### Sweep in the dashboard

1. Open **Spectrum & RF → Calibration**, select a free local receiver
   and choose **Noise sweep** under **Measurement**. Check the bias tee
   before connecting the antenna. Changing receiver clears the antenna
   label and power override and loads the new receiver's defaults.
2. Enter comma-separated bands such as `144M:146M,430M:440M` and gains
   such as `0,10,20`. Leave **Sample rate** on **Automatic** for the
   receiver default or choose the same rate for repeat measurements.
3. Leave **Antenna label** blank to preview. A label of up to 100
   printable characters saves a real sweep in the calibration log.
   Confirm any requested antenna power, then choose **Start noise sweep**.
   **Cancel** stops the helper. Power can remain on after capture.
4. Review noise density, peak level, signals, clipping and suggested gain
   per band. The sweep leaves station settings unchanged. Simulated
   receivers show illustrative results and never add to the log.
5. Switch power off before changing antennas. Repeat with a different
   label and matching settings to update **Antenna ranking**. Use
   **Refresh ranking** to include readings from another session or the CLI.

The panel shares one calibration slot with clock measurements and leases
the receiver until the helper exits. It allows up to eight bands and eight
gains, 128 captures of 0.1 seconds each and 67,108,864 samples in total.
The deadline is 90 seconds including retunes. Automatic Airspy rate
selection checks the budget at every possible native rate. Choose a
specific supported rate or reduce the bands or gains if a sweep is too
large. Update sdrbox and sdrdsp together for the density and peak fields.

API clients can send a JSON object of up to 4 KiB to
`POST /api/calibration/noise` using the same authenticated session and
`X-Sdrbox` header as other dashboard writes. For example, on an unpowered
receiver named `rtl-aprs` the following request saves two readings.

```json
{"device":"rtl-aprs","bands":"144M:146M","gains":"0,20","rate":"2.4M","antenna":"roof"}
```

Omit `antenna` for a preview or `rate` for automatic selection.
`GET /api/calibration` lists each receiver's available rate choices
in samples per second, default bands and gains, power controls and
receiver identity. See [Antenna power](#antenna-power) before enabling DC.
The response to a sweep includes `rows`, `saved` and `simulated`.

### Sweep from the command line

Run `sdrbox calibrate noise` to see configured names before opening a
radio. A device name alone runs a preview. To save results for comparison,
give the antenna a descriptive label. The label identifies a physical
setup in the log. It cannot switch an antenna port or control its power.
Check the radio's bias tee setting before connecting an antenna.

```sh
sdrbox calibrate noise airspy                          # preview, no log write
sdrbox calibrate noise airspy --antenna bench          # save as "bench"
sdrbox calibrate noise airspy --rate 3M --gains 5,10,15 # Mini, explicit rate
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

HackRF and RTL-SDR take 8-bit samples. At low gain their own steps are
louder than the antenna's noise, and the floor then says nothing about the
antenna. Such a reading carries `adc_limited: true`. Signals above the floor
still count. On one HackRF One at 8 MS/s the floor stayed at about -77.5 dBFS
per bin from 30 to 64 dB of gain and rose only from 72 dB, with the amplifier on. That was with
SoapyHackRF's own shares. [LNA first](gain.md#a-hackrfs-gain) the antenna is heard from about 62 dB on.

`sdrbox calibrate noise` runs `sdrdsp noisemap` on the station's radio.
The Airspy default gains are steps 0, 5, 10, 15 and 20 of its
[linearity preset](gain.md#an-airspy-has-no-gain-in-db), a HackRF's 0, 20,
40, 48, 56, 62 and 68 dB, [LNA first and without the amplifier](gain.md#a-hackrfs-gain). HackRF results
from before that name no stages and stay in separate groups. The helper queries
the receiver for its lowest supported native sample rate. Use `--rate`
to request a specific rate. A mismatch or interrupted capture fails the
sweep. Compare labelled results at matching sample rates, antenna power
settings and gains. Older results without power or rate metadata, and Airspy
results from before a gain was a step, stay in separate groups.

Each CLI sweep allows 64 bands, 64 gain settings and up to 1,024 captures.
The sample limits are 4,194,304 per capture and 268,435,456 per sweep.
Total requested dwell time is capped at 300 seconds. Reduce the bands
or gains if a sweep exceeds these limits. On a radio sdrbox does not
manage (or with `simulate`), run the helper directly.

```sh
python3 -m sdrdsp noisemap airspy --bands 1574M:1577M --gains 10,15,20 --antenna gps-patch
```

## Antenna ranking

Sweep gains are requested values. On a HackRF they never switch on its RF
amplifier. The amplifier and the antenna bias tee have independent controls.

The noise floor (`floor_dbfs_hz`) is a density in dBFS/Hz. The strongest
tone (`peak_dbfs`) uses coherent Hann-window scaling in dBFS. A tone
between FFT bins can read low. The ranking margin in dB compares the
peak and floor on the same per-bin scale (`peak_db` minus `floor_db`).
Subtracting the density directly from the tone level would mix units.
Older log entries without the new fields retain their per-bin comparison.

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

**Download report (Markdown)** in Calibration exports recent clock
measurements, antenna rankings and suggested gains as `calibration.md`
from `GET /api/calibration/report.md`. The report includes configured
radio names and antenna labels. Review these before sharing. It omits
the controller hostname, hardware selectors and raw helper output.
The dashboard allows two concurrent downloads and reports up to 2 MiB.
Use the CLI for a larger report or the full log.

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
