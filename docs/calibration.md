# Calibration

How far off is each radio's clock, does it drift, which gain suits which
band, and which antenna is best where. Everything is measured by
`sdrbox calibrate`, logged, shown on the dashboard, and summed up in a
report for the [calibration report](templates/calibration-report.md) issue.
Built and tested against simulated radios; not yet run on the real ones.

## Clock error (ppm)

Every radio's frequency comes from a crystal that is a few ppm off (an old
NESDR can be 30 ppm off; the RTL-SDR Blog V3's TCXO about 1 ppm). At
1090 MHz, 1 ppm is 1.09 kHz. Three ways to measure it, best first:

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

**GPS is the most precise without a clock input**, once a GPS antenna is
on the radio: the GPS panel measures each idle radio in the background and
logs it here ([gps.md](gps.md#how-the-clock-measurement-works)).
**DAB+ is the one to start with** when there is no GPS antenna: no extra hardware. DAB+ transmitters run
on GPS-disciplined clocks (their single-frequency networks need it), so
each ensemble is a frequency and timing reference far better than any
radio here. Switzerland has no 2G left for kalibrate, but DAB+ covers the
country. One recording gives two independent answers:

- **timing**: every 96 ms frame starts with the same phase reference
  symbol. A radio whose clock runs fast counts too many samples per frame.
  Locating that symbol in every frame gives the sample-clock error, with
  no ambiguity.
- **carrier**: the cyclic prefix of each OFDM symbol repeats its end; the
  phase between the two gives the frequency offset within +-500 Hz, and
  the timing answer picks which 1 kHz step it is in.

On all four radio types here the tuner and the ADC share one crystal, so
the two answers must agree. If they do not, something sits in between: a
converter's own oscillator, or a clock input that is half working. The
Airspy R2 cannot record at 2.048 MS/s, so it is measured with a carrier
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

Each measurement is appended to `/var/lib/sdrbox/calibration/log.jsonl`
(JSON lines; it goes into `sdrbox backup`). `sdrbox calibrate log` shows
per radio the latest value, the range seen, and the drift per day once
measurements span an hour or more. The dashboard's Calibration panel shows
the same with a small chart.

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
