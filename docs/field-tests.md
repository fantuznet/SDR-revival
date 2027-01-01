# Field tests

Much of this project was written without the radio at hand: against simulated radios,
recordings and made-up signals. This page is the honest list of what was seen to work on
a real radio, and what was not tried yet.

The dashboard has the same list: **Guide**, panel **Field tests**. There you can note
your own results.

## Two kinds of ticks

| Tick | Who gives it | Where it is kept |
| --- | --- | --- |
| **Proven by the project** | Somebody tried it, and wrote it down in the GitHub issue: the day, the radio, and what was seen. | In the list that comes with sdrbox |
| **Your result** | You, on your own box: passed, works partly, or failed. | On your box, in `/var/lib/sdrbox/fieldtests.json` |

On your box your own result counts more than the project's. A point that was proven
elsewhere and fails on your radio is open again, until a newer result of yours says
otherwise.

A tick stands for one radio on one day. It does not say that every radio of that kind,
every band or the next version works too.

## Note a result

1. Open **Guide → Field tests**. Choose *only what this box's radios can do* to see what
   you can try now.
2. Open a test. It says which radio it needs and what else, and links to the panel where
   you do it.
3. Press **Note a result** at a point. Give the day, the radio and what you saw, then
   press **It passed**, **It works partly** or **It failed**. A failure is as useful as a
   pass.
4. **Copy the results for the issue** makes a text for the test's GitHub issue. Read it
   once more and paste it there as a comment.

A result names the kind of radio and never its name or serial number. The issues are
public: keep places, names and other people's traffic out of the note.

Nothing is sent anywhere by itself, and the dashboard never asks GitHub. A simulated box
(`--simulate`) shows the list and takes no results: simulated radios prove nothing. The
results are part of the box's [backup](security.md#backups).

On the command line, reading only:

```sh
sdrbox fieldtests list               # every test, and how far it is
sdrbox fieldtests show bias-tee      # the points of one test
sdrbox fieldtests report bias-tee    # this box's results, as text for the issue
```

If the file of the results cannot be read, the panel says so and takes no new ones. It
never writes over a file that it cannot read.

## How the list stays true

The list is [fieldtests.yaml](../sdrbox/src/sdrbox/fieldtests.yaml). Each test belongs to
one GitHub issue, and each point to one line of the task list in that issue's first post.

- A point is proven only when the issue or the feature's own page says so, with the day, the
  radio and what was seen.
- A new feature that was not tried on a real radio gets an issue with the label
  `hardware`, and its points on the list.
- `python3 scripts/ci/field_tests.py compare` reads the issues and prints every
  difference: a tick that only one of the two has, a line that is new, an issue that is
  missing. It changes nothing. It runs every Monday
  ([field-tests.yml](../.github/workflows/field-tests.yml)) and
  [before a release](releasing.md#cut-a-release), not on pull requests.
- `python3 scripts/ci/field_tests.py docs` writes the list into this page. A test fails
  when the page is older than the list.

The procedures for some of the tests are in [bringup.md](bringup.md) (the first evening of
each radio, with pass marks) and [field-checklist.md](field-checklist.md) (GPS clock, web
receiver, TETRA and DMR).

## The list

<!-- field tests: begin -->

Compared with the issues on 2027-01-01: 72 of 454 points proven.

### The computer and its radios

#### The computer and its USB ports

[Issue 8](https://github.com/fantuznet/sdr-revival/issues/8) · 2 of 4 proven · [how it works](bringup.md#steps-and-pass-marks)

It takes a PC with Debian 13 or Ubuntu 26.04.

- [x] The host report names processor, memory and USB controllers. *2026-12-31, Debian 13: Core i5-3470 with 4 threads, 31.3 GB, one USB 3 and two USB 2 controllers*
- [ ] After the installation “01-install.sh --check” finds nothing missing.
- [x] After “04-workstation.sh” the USB buffer limit is 0 and the computer's clock is synchronised. *2026-12-31, Debian 13: limit 0, chrony within a millisecond*
- [ ] Which radio is on which rear port is written down (“lsusb -t”).

#### First run of the RTL-SDR sticks

[Issue 9](https://github.com/fantuznet/sdr-revival/issues/9) · 3 of 4 proven · RTL-SDR · [how it works](bringup.md)

- [ ] Every stick is found, each with a serial number of its own.
- [x] “02-check-devices.sh rtlsdr” passes. *2026-12-31, RTL-SDR: 2.4 MS/s for 60 seconds without a lost sample, with the repaired script*
- [x] The aircraft station shows aircraft in the dashboard and in the message log. *2026-12-31, RTL-SDR: 6 aircraft in the message log in 20 minutes of a quiet night, and the one in the air in the panel*
- [x] The 433 MHz station decodes sensors. *2027-01-01, RTL-SDR: 25 messages of two weather sensors in three minutes*

#### First run of the Airspy R2 and the SpyVerter

[Issue 10](https://github.com/fantuznet/sdr-revival/issues/10) · 3 of 4 proven · Airspy R2 / Mini · [how it works](bringup.md)

- [x] “airspy_info” answers, and the firmware version is written down. *2026-12-20, Airspy R2: firmware v1.0.0-rc10-6*
- [x] “02-check-devices.sh airspy” passes. *2026-12-31, Airspy R2: 10 MS/s for 60 seconds, 600 million samples in 60.0 s*
- [ ] Short wave through a SpyVerter works in OpenWebRX+, with its power from the bias tee.
- [x] The schedule for the Meteor satellites records a real pass. *2026-12-26, Airspy R2: Meteor-M2-3 at 45°, the full 15 minutes, and the radio given back*

#### First run of an Airspy HF+

[Issue 563](https://github.com/fantuznet/sdr-revival/issues/563) · 0 of 10 proven · Airspy HF+ · [how it works](airspy-hf.md)

It takes an antenna for short wave and one for VHF.

- [ ] “sudo sdrbox extras install airspy-hf” installs the driver, and “sdrbox devices” lists the radio.
- [ ] “02-check-devices.sh airspyhf” passes for a minute.
- [ ] The live spectrum shows a known station at the right frequency, without gaps.
- [ ] Short wave works in OpenWebRX+: a broadcast is at its frequency.
- [ ] The APRS station receives packets from the air.
- [ ] The ship or ACARS station receives messages from the air.
- [ ] WSPR or FT8 stations are decoded on short wave.
- [ ] A recording of 15 minutes at 768 kS/s has no lost samples.
- [ ] “gain: 6” and “gain: -12” make a steady signal stronger and weaker by about that much.
- [ ] The Windows bundle finds the radio, and its live spectrum runs.

#### Two Airspy R2 on one computer

[Issue 564](https://github.com/fantuznet/sdr-revival/issues/564) · 0 of 5 proven · Airspy R2 / Mini · [how it works](hardware.md#two-airspys-on-one-computer)

It takes two Airspy R2 on one computer.

- [ ] Both are found by serial, and each station keeps its radio when the cables are swapped.
- [ ] “02-check-devices.sh airspy --together” passes with each radio in its own port.
- [ ] Behind one USB 2 hub samples are lost, and “sdrbox board” has said so beforehand.
- [ ] Two stations at 10 MS/s run for an hour without lost samples.
- [ ] With “bitpack: true” the same signals come in with a quarter less USB traffic.

#### First run of an SDRplay RSP

[Issue 572](https://github.com/fantuznet/sdr-revival/issues/572) · 0 of 11 proven · SDRplay RSP · [how it works](sdrplay.md)

It takes SDRplay's API service, installed by hand, and an antenna for the bands you test.

- [ ] “sudo sdrbox extras install sdrplay” explains the API service when it is missing, and builds the driver once it is there.
- [ ] “sdrbox devices” lists the radio with its serial, and “sdrbox doctor” names it.
- [ ] The live spectrum shows a known FM station at the right frequency, without gaps, at 2 and at 10 MS/s.
- [ ] “antenna: Antenna B” listens at the other input of a model with several.
- [ ] “gain: 10” and “gain: 30” make a steady signal weaker and stronger by about 20 dB.
- [ ] Aircraft are decoded at 1090 MHz.
- [ ] A sensor and the APRS station receive messages from the air.
- [ ] A recording of 15 minutes at 2 MS/s has no lost samples.
- [ ] “bias_tee: true” powers an amplifier, and “false” takes the power away. Measure it first.
- [ ] OpenWebRX+ opens the radio while the computer's own API service is running.
- [ ] An RSPduo with “mode: ST” keeps its tuner.

#### Short wave on an RTL-SDR Blog V4

[Issue 573](https://github.com/fantuznet/sdr-revival/issues/573) · 0 of 6 proven · RTL-SDR · [how it works](more-radios.md)

It takes an RTL-SDR Blog V4 and an antenna for short wave.

- [ ] “sdrbox devices” and “About this radio” name the V4 and its range from 500 kHz.
- [ ] The live spectrum at 7.1 MHz shows short wave stations at their frequencies.
- [ ] It refuses 7.1 MHz on a plain stick beside it, and says why.
- [ ] WSPR or FT8 stations are decoded on 40 m.
- [ ] Aircraft at 1090 MHz come in as well as on a V3.
- [ ] “bias_tee: true” powers an amplifier.

#### First run of a HackRF Pro

[Issue 574](https://github.com/fantuznet/sdr-revival/issues/574) · 0 of 5 proven · HackRF One · [how it works](more-radios.md)

It takes a HackRF Pro and an antenna for medium wave.

- [ ] “sdrbox devices” names the HackRF Pro, and “About this radio” says 100 kHz to 6 GHz.
- [ ] The live spectrum at 1 MHz shows a medium wave station at its frequency.
- [ ] A decoder for the HackRF One receives messages from the air.
- [ ] “sdrbox firmware status” names the board and offers only images for the Pro.
- [ ] With an older libhackrf it still works as a HackRF One.

#### First run of the bladeRF x115 with its XB-200

[Issue 11](https://github.com/fantuznet/sdr-revival/issues/11) · 0 of 3 proven · bladeRF x115 · [how it works](bladerf.md)

- [ ] Firmware and FPGA image load, and their versions are written down.
- [ ] “02-check-devices.sh bladerf” passes on a USB 3 port.
- [ ] 2 m and 70 cm play in OpenWebRX+, and 6 m through the XB-200.

#### First run of the HackRF One with a PortaPack

[Issue 12](https://github.com/fantuznet/sdr-revival/issues/12) · 2 of 3 proven · HackRF One · [how it works](bringup.md)

- [x] In its HackRF mode the PC sees the radio as 1d50:6089, and the Mayhem version is written down. *2026-12-31, HackRF One: Mayhem v2.4.0, switched to HackRF mode over USB, then 1d50:6089*
- [x] “02-check-devices.sh hackrf” passes on a USB port of its own. *2026-12-31, HackRF One: 20 MS/s for 60 seconds, slowest second 39.8 MiB/s*
- [ ] SDR++ and “sdrdsp rx hackrf” receive.

#### All radios at the same time

[Issue 13](https://github.com/fantuznet/sdr-revival/issues/13) · 0 of 4 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](bringup.md#steps-and-pass-marks)

It takes all radios of the box.

- [ ] “02-check-devices.sh all --together” loses no samples.
- [ ] “05-smoke-test.sh” passes in all points.
- [ ] Every station runs for 24 hours and the health log stays clean.
- [ ] The dashboard shows live data and logs, takes an edit, and asks for its login.

#### Gain, tuning and sensors on each radio

[Issue 329](https://github.com/fantuznet/sdr-revival/issues/329) · 7 of 9 proven · Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](gain.md)

It takes an antenna for the band.

- [x] With the default gain a weak signal stands out more than with the order of stages used before. *2026-12-26, Airspy R2: a weaker DAB+ ensemble came to a quality of 0.97 instead of 0.66*
- [x] A DAB+ station plays in OpenWebRX+ without setting the gain by hand. *2026-12-26, Airspy R2: all four programmes that were tried played*
- [x] 433 MHz sensors: the narrow slice hears at least as many as the whole 2.5 MHz. *2026-12-26, Airspy R2: 155 messages from 17 sensors, against 72 from 7*
- [x] No “readStream timeout!” in the log of OpenWebRX+ while listening and changing bands. *2026-12-26, Airspy R2: none in 60 changes of band in 40 minutes, with one_rate*
- [x] On 2 m and airband the spike in the middle of the HackRF's band is not on the signal you listen to. *2026-12-26, HackRF One: the spike is 1 MHz and 0.6 MHz beside it*
- [x] 433 MHz sensors on a HackRF: the narrow slice hears at least as many as 2 MHz. *2026-12-26, HackRF One: 87 messages from 6 sensors in 12 minutes, against 10 from one in 6*
- [ ] OpenWebRX+ starts the bladeRF with 30 dB and shows a normal waterfall.
- [ ] With its “ppm:” set, a radio that does not run on the GPS clock shows a known carrier in OpenWebRX+ where it should be.
- [x] When the aircraft map is stopped, the ADS-B receivers panel says so, and the note goes away after its start. *2026-12-26, Debian 13: reported off after 22 seconds, running again after 31*

#### The start gain of a HackRF

[Issue 651](https://github.com/fantuznet/sdr-revival/issues/651) · 4 of 10 proven · HackRF One · [how it works](gain.md#a-hackrfs-gain)

It takes an antenna for the band.

- [x] The noise of a recording rises by about 10 dB at 433 and 868 MHz against the start before, and the amplifier stays off. *2027-01-01, HackRF One: 10.2 dB at 433.9 MHz and 9.8 dB at 868.3 MHz, as the table of gains says*
- [ ] Away from the FM band a HackRF starts at 68 dB (AMP 0, LNA 40, VGA 28), and a weak signal stands out more than with a gain of 48.
- [x] A view that holds strong FM stations starts at 56 dB, and nothing is at full scale. *2027-01-01, HackRF One: 9.4 dB below full scale at 97.6 MHz; a gain of 68 filled it*
- [ ] In OpenWebRX+, bands outside the FM band start at LNA 40 and VGA 28 and show a clean waterfall.
- [ ] With the HackRF, rtl_433 and AIS-catcher hear at least as much as with the LNA and VGA they had before.
- [ ] A new antenna survey and noise map work, and older results are marked and not compared with them.
- [ ] A high pass of METEOR-M2-4 recorded with the HackRF gives a picture.
- [ ] On a second HackRF the table of gains comes out within about 2 dB.
- [x] At 1090 MHz, LNA 40 and VGA 28 are compared with what readsb has now (LNA 32, VGA 48). *2027-01-01, HackRF One: 2.5 dB better by the noise; the count of aircraft messages changed too much to tell*
- [x] The same table is measured at 2.4 GHz, where hackrf_sweep keeps its own start. *2027-01-01, HackRF One: 12.5 dB better than LNA 32, VGA 16*

#### Power for an amplifier through the antenna cable (bias tee)

[Issue 124](https://github.com/fantuznet/sdr-revival/issues/124) · 3 of 8 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](bias-tee.md)

It takes a multimeter, and nothing on the antenna socket.

- [x] An Airspy gives about 4.5 V when it is switched on, 0 V when off, and follows the station. *2026-12-26, Airspy R2: 4.58 V on, 0 V off, also at the start of a program*
- [x] A HackRF gives 3.0 to 3.3 V when it is switched on, 0 V when off, and follows the station. *2026-12-26, HackRF One: 3.25 V on, 0 V off, also at the start of a program*
- [ ] An RTL-SDR Blog V3 is recognised as one, and is switched off before a station that does not ask for power.
- [ ] On a stick without a bias tee nothing changes.
- [ ] “bias_tee: true” on a bladeRF x115 is refused with a clear message.
- [x] A radio changes from one station to the next without a failed start, also from and to OpenWebRX+. *2026-12-26, HackRF One: 12 changes in a row, all started*
- [ ] OpenWebRX+ powers the antenna of an Airspy with “bias_tee: true”.
- [ ] The power of an RTL-SDR stays on when rtl_433, dump1090 or rtl_fm start.

#### bladeRF 1: the spike in the middle stays off the signal

[Issue 268](https://github.com/fantuznet/sdr-revival/issues/268) · 1 of 6 proven · bladeRF x115 · [how it works](gain.md#remove-the-bladerfs-dc-offset)

It takes an antenna for 2 m or 70 cm on the bladeRF.

- [ ] OpenWebRX+: on the bands “aprs” and “ism433” the spike is beside the signals.
- [ ] ADS-B in OpenWebRX+ decodes at least as many messages as with “rate: 4M”.
- [ ] A recording has no peak in its middle.
- [ ] The calibration at the start of a station works on two bands, and with “Calibrate now”.
- [ ] Sensors, pagers and APRS decode on the bladeRF.
- [x] The same spike of a HackRF is measured, and the sensors are heard beside it. *2026-12-26, HackRF One: 9 to 12 messages beside the spike, 2 on it, in 85 seconds each*

#### Writing the bladeRF's firmware

[Issue 241](https://github.com/fantuznet/sdr-revival/issues/241) · 0 of 6 proven · bladeRF x115 · [how it works](firmware.md#bladerf-fx3-firmware-and-fpga-images)

It takes a computer that can stay on during the writing.

- [ ] “sdrbox firmware erase-autoload” makes its backup and ends well.
- [ ] “sdrbox firmware flash bladerf-fx3” writes version 2.4.0.
- [ ] “sdrbox firmware status” shows it, with the FPGA image that the PC loads.
- [ ] “sdrbox firmware backups” lists the backups with their versions.
- [ ] Only for use without a PC: the FPGA image starts from the radio's own memory.
- [ ] How long backup and writing take is written down.

#### GPS clock LBE-1418

[Issue 191](https://github.com/fantuznet/sdr-revival/issues/191) · 1 of 7 proven · [how it works](clock-reference.md#leo-bodnar-gps-reference-clock)

It takes a Leo Bodnar LBE-1418 on USB, with no radio on its outputs for the points that change a setting.

- [x] “sdrbox gpsdo status” reads the clock without root. *2026-12-20, LBE-1418: read as a normal user in the group plugdev*
- [ ] The settings are the same as in the maker's own tool.
- [ ] Without its antenna the clock reports the loss, and counts it.
- [ ] A new output strength is read back, and the maker's tool shows the same.
- [ ] A new frequency on output 2 leaves output 1 at 10 MHz.
- [ ] The clock makes 800 MHz.
- [ ] The health check warns while the clock's antenna is off.

#### An Airspy loses its 10 MHz and gets it back

[Issue 449](https://github.com/fantuznet/sdr-revival/issues/449) · 0 of 13 proven · Airspy R2 / Mini · [how it works](clock-reference.md#when-the-10-mhz-goes-away)

It takes an Airspy R2 on a 10 MHz clock, and a station that runs on it.

- [ ] Without its 10 MHz the radio's card says within a minute that it does not answer and why, and so does the station's log.
- [ ] The alert arrives, once.
- [ ] “sdrbox clock” names the radio that does not answer.
- [ ] The station's program ends by itself when the 10 MHz goes away. If it hangs, that is worth noting.
- [ ] With the 10 MHz back and the USB cable unplugged and plugged in, the station runs again within half a minute, without a click.
- [ ] A watch of DMR and TETRA networks takes the radio back too.
- [ ] A station that was stopped by hand before stays stopped.
- [ ] Plugged in without the 10 MHz the radio works on its own crystal.
- [ ] With the 10 MHz back and the cable not touched, a USB reset brings the radio back.
- [ ] After a USB reset without the 10 MHz the radio stays in the list of “lsusb”.
- [ ] With “USB resets” switched on, the box brings the station back by itself after a minute without the 10 MHz.
- [ ] The radio is on a hub whose power the box can switch.
- [ ] Radios that stood idle for an hour still open and stream: the box's question every 10 seconds does not disturb them.

#### An Airspy R2 takes the 10 MHz without a new plug-in

[Issue 585](https://github.com/fantuznet/sdr-revival/issues/585) · 0 of 2 proven · Airspy R2 / Mini · [how it works](clock-reference.md#when-the-10-mhz-goes-away)

It takes an Airspy R2 on stock firmware, a 10 MHz clock, and a small program that sends the radio's restart command.

- [ ] Started without the 10 MHz and restarted by command with it, the radio runs from the 10 MHz. Note how long it is off USB.
- [ ] A radio that already runs from the 10 MHz comes back on it in ten restarts out of ten.

#### An Airspy R2 at 6 and 4.096 MS/s

[Issue 586](https://github.com/fantuznet/sdr-revival/issues/586) · 1 of 2 proven · Airspy R2 / Mini · [how it works](airspy-families.md#rates-that-the-r2-does-not-list)

It takes an Airspy R2 on stock firmware, and for one point a 10 MHz clock.

- [ ] At 6 and at 4.096 MS/s a minute has the right number of samples, and no more spurs or noise than at 10 and 2.5 MS/s.
- [x] On a 10 MHz clock both rates are exact. *2026-12-31, Airspy R2: within 0.025 ppm of a DAB+ transmitter, like 10 and 2.5 MS/s*

#### Station check-up: noise, steady carriers and a leaking 10 MHz clock

[Issue 453](https://github.com/fantuznet/sdr-revival/issues/453) · 3 of 8 proven · RTL-SDR, Airspy R2 / Mini or HackRF One · [how it works](checkup.md)

It takes an antenna, and for some points the 10 MHz clock with its cables.

It only receives, and one check takes about half a minute.

- [x] A check at 1090 MHz runs through on an RTL-SDR, and two checks one after the other give the same noise within about 1 dB. *2026-12-31, RTL-SDR: -106.8 and -107.4 dBFS/Hz, 17 seconds each*
- [ ] The panel says that carriers sit on the multiples of 10 MHz when the GPS clock leaks. They are weaker with a short shielded USB cable, and gone when the clock has no power.
- [ ] On an Airspy that runs from the 10 MHz the panel says that this alone proves nothing. Then again without the 10 MHz cable, after its USB cable was unplugged and plugged in.
- [x] A check at 145 MHz and one at 433.5 MHz on a HackRF One. *2026-12-31, HackRF One: -116.0 and -116.5 dBFS/Hz at gain 48, with the lines of the radio told from those outside*
- [ ] A switching supply near the antenna, on and off at 145 MHz: the noise or new lines show it.
- [ ] With the antenna taken off, the lines marked “outside” go away and those marked “radio” stay.
- [x] A station pauses for a check from the panel, and goes on afterwards. *2026-12-31, RTL-SDR: the aircraft station stopped and ran again, two times of two*
- [ ] How long a check takes on a Raspberry Pi, and how much memory.

#### Radio planner: a radio changes hands

[Issue 451](https://github.com/fantuznet/sdr-revival/issues/451) · 2 of 7 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](radio-plan.md)

It takes a station on the radio, a schedule for the same radio, and for one point a second box.

- [ ] A program of your own gets the Airspy from its station for five minutes. The station and OpenWebRX+ come back after it.
- [x] A program that took a radio without booking it is named, with a warning when a run is planned. *2027-01-01, HackRF One: named as a program that sdrbox does not run, with a warning within 3 seconds of planning a run, gone 8 seconds after the program ended*
- [ ] A radio unplugged during a planned run and plugged in after a minute: the run says why it waits, and records the rest.
- [ ] A station started from another box while this one records: the question comes up there, and “Leave it” leaves the recording whole.
- [ ] A network watch starts on the free radios, and the one that records joins after its run.
- [x] A satellite pass from start to picture on the Airspy, with the planner at work. *2027-01-01, Airspy R2: METEOR-M2-4, 25° high: 1285 frames and pictures of all channels, decoded without a click*
- [ ] How long the change takes on each radio, after OpenWebRX+ and after a decoder.

#### Receiving with the graphics card

[Issue 335](https://github.com/fantuznet/sdr-revival/issues/335) · 0 of 6 proven · [how it works](nvidia.md)

It takes a GeForce GTX 745 or 750, or a Raspberry Pi 4.

- [ ] “sdrbox gpu status” names card, driver and free memory.
- [ ] “sdrdsp accel --sweep” says from how many channels on the card is faster.
- [ ] “sdrbox perf run --areas dsp” is kept as a result.
- [ ] 16 channels run for an hour on the card, without falling back and without growing memory.
- [ ] When the card stops, reception goes on with the processor.
- [ ] The same sweep on a Raspberry Pi 4.

#### The Si5351A signal generator

[Issue 591](https://github.com/fantuznet/sdr-revival/issues/591) · 0 of 6 proven · RTL-SDR or HackRF One · [how it works](signal-generator.md)

It takes the generator board, its USB adapter, an SMA cable and attenuators of 60 dB.

- [ ] “sdrbox siggen status” finds the board on Debian or Ubuntu, without sudo.
- [ ] The same on Raspberry Pi OS, whose kernel has no driver for the adapter.
- [ ] With 60 dB in the cable, “sdrbox siggen check nesdr 28M 100M 144.3M 432.9M --attenuator 60” hears all four, the last as a multiple.
- [ ] Ctrl-C, a closed terminal and “kill” each end the signal.
- [ ] “sdrbox siggen calibrate hackrf --attenuator 60”, on the GPS clock, gives less than 50 ppm, and twice the same within 1 ppm.
- [ ] Its strength at 2 and 8 mA, measured, is not above 14 dBm.

#### A band watched for a day

[Issue 611](https://github.com/fantuznet/sdr-revival/issues/611) · 0 of 6 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](band-occupancy.md)

It takes an antenna for 144 MHz, and a repeater or beacon you know.

- [ ] After an hour on 144 to 146 MHz, a repeater or beacon you know stands on its channel.
- [ ] On a band wider than the radio's sample rate, nothing of one part shows up in the next one.
- [ ] With the antenna off, few channels count as in use: those that do are the radio's own carriers.
- [ ] A strong station nearby does not mark the channels around it at the usual gain.
- [ ] After a night on a schedule the radio goes back to its other station, and the day is hatched.
- [ ] Processor load and lost samples stay low while other stations run.

#### The history of each radio

[Issue 613](https://github.com/fantuznet/sdr-revival/issues/613) · 0 of 6 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](monitoring.md#radio-history)

It takes a box that runs for a week.

- [ ] After a day of normal use, the row In use agrees with the stations that ran.
- [ ] A real overflow, such as an RTL-SDR at 3.2 MS/s on a busy computer, stands at the right radio.
- [ ] An RTL-SDR unplugged for ten minutes shows a USB disconnect and an absence, at that radio only.
- [ ] The same for an RTL-SDR behind a hub.
- [ ] Opening a bladeRF does not show up as a USB reset.
- [ ] Calibrations on a warm and a cool day show how the clock error of an RTL-SDR moves.

### DMR, TETRA and TETRAPOL networks

#### TETRA networks on the air

[Issue 200](https://github.com/fantuznet/sdr-revival/issues/200) · 2 of 2 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](tetra.md)

- [x] A real network is read with its country and network code and its system information. *2026-12-24, bladeRF x115: four networks on 13 carriers*
- [x] The clock error that a network gives for the radio agrees within 0.5 ppm with another reference. *2026-12-24, bladeRF x115: within 0.41 ppm of DAB+, on eight carriers*

#### A DMR repeater

[Issue 235](https://github.com/fantuznet/sdr-revival/issues/235) · 2 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](dmr.md)

It takes an amateur DMR repeater within reach.

- [x] “Find channels” lists the repeater at its frequency, with the published colour code. *2026-12-24, bladeRF x115: found with colour code 1, as published*
- [x] The live monitor hears a call. *2026-12-26, Airspy R2: two calls, one in each time slot*
- [ ] The time slot in use is the one that a DMR radio shows.

#### Two or more radios share the watching

[Issue 354](https://github.com/fantuznet/sdr-revival/issues/354) · 4 of 5 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](network-watch.md)

It takes two radios for 400 to 470 MHz.

- [x] The radios share the band, and the plan settles instead of changing all the time. *2026-12-26, Airspy R2 and HackRF One: one change of plan in the first 9 minutes, then none for 3 hours*
- [x] TETRA: channels that a cell hands out are found on the air, and busy at those times. *2026-12-26, Airspy R2 and HackRF One: slots of main carriers busy in 46 % of the looks after a hand-out, 0.8 % at other times*
- [ ] DMR: the channel numbers of a Tier III site match its channel plan.
- [x] A channel that two radios hear is one row. *2026-12-26, Airspy R2 and HackRF One: 3 channels heard by both, one row each*
- [x] Processor load with all radios watching, and whether blocks were skipped. *2026-12-26, Airspy R2 and HackRF One: 49 % of an Intel i5 from 2012, no lost samples*

#### Channel numbers, neighbour sites and the history of a network

[Issue 416](https://github.com/fantuznet/sdr-revival/issues/416) · 2 of 8 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](network-watch.md#history-over-days)

It takes a DMR Tier III network, and some days of listening.

- [ ] From one control channel the radios find the other sites by themselves.
- [x] Channel numbers get a frequency, and none comes out as contradicted. *2026-12-27, Airspy R2 and HackRF One: 12 of 24 numbers of two networks, 10 of them by the timing of calls, none contradicted*
- [ ] A frequency found by the timing of calls agrees with a certain source.
- [ ] Frequencies guessed from the grid are heard.
- [ ] The load of the control channel agrees with the DMR networks panel.
- [ ] After two days “Over days” shows the busy hours, and marks no site as new or silent by mistake.
- [x] TETRA: the radios follow neighbour cells out of the chosen part of the band, and the plan settles. *2026-12-26, Airspy R2 and HackRF One: 9 cells looked for, 3 heard; no change of plan in 20 minutes*
- [ ] Size of networks.db after a week, and the processor load while the panel reads it.

#### TETRAPOL networks (Polycom, INPT)

[Issue 461](https://github.com/fantuznet/sdr-revival/issues/461) · 3 of 8 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](tetrapol.md)

It takes an antenna for 390 to 395 MHz, and the right to listen there.

- [x] A radio watches the band “tetrapol-390” for an hour, the plan settles, and no samples are lost. *2026-12-27, Airspy R2: settled after 3 minutes, 37 cells of two networks, none lost in 938 blocks*
- [ ] One radio stays on a control channel, the other finds the channels it hands out.
- [ ] The frequencies found for channel numbers agree with a certain source, and none is wrong.
- [x] A cell that another one announces is found under its number. *2026-12-27, Airspy R2: on 35 of 70 announced numbers a cell of the same network was heard*
- [x] A channel shows a call while somebody talks, and none while it is free. *2026-12-27, Airspy R2: in use in 281 of 320 looks just after it was handed out, silent in 3165 of 3793 others*
- [ ] After two days “Over days” shows the busy hours, and marks no cell as new or silent by mistake.
- [ ] What the strong carriers are that the scan finds and the reader does not.
- [ ] What the reader says about radios that talk directly to each other.

#### What networks say about their neighbours

[Issue 296](https://github.com/fantuznet/sdr-revival/issues/296) · 0 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](tetra.md)

- [ ] TETRA: announced neighbour cells can be found on the air, and all cells have the same security class.
- [ ] DMR: announced neighbour sites and their frequencies match sites found on the air.
- [ ] A Capacity Plus, Connect Plus or XPT system is named correctly.

#### Recording clear DMR calls

[Issue 441](https://github.com/fantuznet/sdr-revival/issues/441) · 0 of 9 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](clear-traffic.md)

It takes an amateur DMR repeater, best with a hand-held radio for a test call of your own.

- [ ] Each call is one entry, with the right start, length, time slot and colour code.
- [ ] The share of wrong bits is near 0 with a strong signal, and rises without the antenna.
- [ ] “Play” gives speech that can be understood, on a computer and on a phone.
- [ ] A direct call between two radios is recorded as well.
- [ ] A call with privacy switched on is counted and not kept.
- [ ] A text message of your own radio appears letter for letter. An encrypted one, and a position, are only counted.
- [ ] Several channels at once: how many, the processor load, and whether signal was left out.
- [ ] Airspy, HackRF and bladeRF record as well as an RTL-SDR.
- [ ] Test mode ends by itself at the time shown, and nothing outside the amateur bands is kept after it.

#### Recording clear TETRA calls

[Issue 443](https://github.com/fantuznet/sdr-revival/issues/443) · 0 of 6 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](clear-traffic.md)

It takes a TETRA network that you may listen to.

- [ ] Calls on a carrier with its own control channel are recorded.
- [ ] A call on a second carrier is kept when the control channel is recorded too, else counted as not confirmed.
- [ ] Nothing is kept of an encrypted call.
- [ ] The share of wrong bits fits the signal, and the sound can be understood.
- [ ] How many clear calls stay “not confirmed as clear”, and how long a call goes on before the network says it.
- [ ] A short and a long text message of your own radio appear letter for letter.

### Satellites

#### Weather pictures by themselves, and one sample rate for the Airspy

[Issue 389](https://github.com/fantuznet/sdr-revival/issues/389) · 6 of 7 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](satellite-pictures.md)

It takes an antenna for 137 MHz outdoors, SatDump.

- [x] A scheduled pass is recorded and decoded without a click, and its pictures appear in the panel. *2026-12-26, Airspy R2: Meteor-M2-4 at 88°: 2483 frames, 19 pictures*
- [x] With “keep: reduced” the full recording goes, and the small one can be decoded again. *2026-12-26, Airspy R2: 1.06 GB stayed of 10.6 GB*
- [ ] A pass on 137.1 MHz becomes pictures. So far all were on 137.9 MHz.
- [x] The other receivers lose no samples while a pass is decoded. *2026-12-26, Airspy R2 and HackRF One: none lost at 83 % processor load*
- [x] With “one_rate: true” an Airspy changes bands in OpenWebRX+ without a gap of 6 seconds. *2026-12-26, Airspy R2: 0.3 to 0.4 s in ten changes*
- [x] Processor load with “one_rate”, against the load without. *2026-12-26, Airspy R2: 14 % instead of 6 % on 2 m, 16 % both ways on DAB+*
- [x] APRS and ACARS still decode at the high rate. *2026-12-26, Airspy R2: 6 APRS messages in 4 minutes, 4 of ACARS in 110 seconds*

#### Weather satellites at 1.7 GHz

[Issue 595](https://github.com/fantuznet/sdr-revival/issues/595) · 0 of 9 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](weather-satellites.md#the-first-evening-at-17-ghz)

It takes a dish with a helix feed or a long helix, and a filtered amplifier for 1.7 GHz.

- [ ] The carrier of Elektro-L3 at 1693 MHz shows on the Point page, strongest where the panel says it is.
- [ ] “Beam above the phone” has the number at which the page says “On the aim” where the signal is strongest.
- [ ] A chosen pass of MetOp is recorded and gives a picture.
- [ ] The meter reads along while the station records, and no samples are lost by it.
- [ ] A pass of Meteor-M N2-4 on 1700 MHz gives a picture. Is N2-3 there too?
- [ ] A broadcast of Elektro-L3 gives a picture of the whole Earth, at the time in the list.
- [ ] The Arctic Weather Satellite on 1707 MHz gives a picture.
- [ ] “keep: frames” deletes the recording and keeps the frames, from which SatDump makes the pictures again.
- [ ] How long one MetOp pass takes to decode, and how much memory.

#### A long helix on its printed holder

[Issue 609](https://github.com/fantuznet/sdr-revival/issues/609) · 0 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](helix-holder/README.md#building-it)

It takes a 3D printer or a print shop, 2 m of copper wire, a metal plate, a filtered amplifier for 1.7 GHz, and for the match a network analyser.

- [ ] The printed parts fit together, and the wire goes through all holes. Try the hole gauge first.
- [ ] The match lies between 1690 and 1710 MHz, and whether the plastic beside the wire moves it.
- [ ] A pass of Meteor-M on 1700 MHz or of MetOp is heard with the antenna in the hand.

#### Amateur satellites and the ISS

[Issue 422](https://github.com/fantuznet/sdr-revival/issues/422) · 4 of 11 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](amateur-satellites.md)

It takes an antenna for 435 to 438 MHz outdoors, with a view of the sky.

- [x] “Satellites worth recording” lists tonight's passes with reasons. *2026-12-27, Airspy R2: 89 passes of 33 satellites with their reasons, and four AMSAT reports*
- [x] The radio goes to the satellite's frequency for a pass, and back to its station after it. *2026-12-27, Airspy R2: a night of passes, recorded and decoded without a click, and back to the network watch after each*
- [ ] A picture of the ISS on 437.550 MHz, 31 December 2026 to 8 January 2027.
- [ ] A picture of RS40S on 437.625 MHz.
- [ ] Packets at 9600 baud of LASARsat or GRBBeta.
- [ ] The Morse beacon of RS-44 on 435.605 MHz.
- [ ] APRS packets of SONATE-2 on 145.825 MHz.
- [x] The result says how far the signal was from its frequency: less than 3 kHz, or the radio's clock is off. *2026-12-27, Airspy R2: between 0 and 0.8 kHz on every signal, with a 10 MHz GPS clock*
- [ ] A recording without a signal is deleted after 15 minutes, one with a signal stays 14 days.
- [x] What a decode costs the other radios, and how long it takes for a pass of 10 minutes. *2026-12-27, Airspy R2: 16 to 35 s for a pass of 8 to 10 minutes, once 130 s; a HackRF beside it lost no samples*
- [ ] With gr-satellites its telemetry stands beside the packets.

#### What the Doppler shift of a pass tells

[Issue 454](https://github.com/fantuznet/sdr-revival/issues/454) · 2 of 12 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](amateur-satellites.md#the-doppler-shift)

It takes an antenna for 435 to 438 MHz outdoors, with a view of the sky.

- [x] Satellites of recorded passes are found by the curve of their frequency, also when the decoder reads nothing. *2026-12-27, Airspy R2: ten satellites named, eight of them within 0.7 ppm of their listed frequencies*
- [x] In a pass with packets or a picture, the curve and the decoder give the same frequency within 500 Hz. *2027-01-01, Airspy R2: ISS picture on 437.550 MHz, -211 Hz from the curve and -196 Hz from the decoder*
- [ ] After passes of three satellites the panel says how far off the radio is, and its calibration or the GPS clock says the same.
- [ ] A pass on a radio with its own crystal shows the error that its calibration has.
- [ ] “Details” says where to tune during a pass, and a second receiver tuned there hears the satellite.
- [ ] A pass that is said to be visible is seen with the eyes.
- [ ] The picture of a pass and the planner's details are readable on a phone outdoors.
- [ ] `sdrbox satpictures orbit` tells the next pass of a new satellite better than its published orbit.
- [ ] The time in which a steady signal fades is the same in two passes of one day.
- [ ] The curve of a Meteor-M pass gives the same error of the radio as its calibration or the GPS clock.
- [ ] “Frequency over the weeks” shows the passes of one satellite for two weeks, in the sun and in the shadow.
- [ ] A signal of a new satellite gets its name from the launches of the last 30 days, or comes again when the box says.

#### L-band: safety bulletins of Inmarsat, and Iridium

[Issue 423](https://github.com/fantuznet/sdr-revival/issues/423) · 0 of 1 proven · RTL-SDR, Airspy R2 / Mini or HackRF One · [how it works](inventions.md#inmarsat)

It takes a patch or helix antenna for 1525 to 1660 MHz with an amplifier, and a decoder that the box does not bring yet.

- [ ] A recording of the bulletins from the box's own antenna.

### Other decoders

#### Weather balloon, FM station names and GPS interference

[Issue 294](https://github.com/fantuznet/sdr-revival/issues/294) · 1 of 8 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](inventions.md#radiosonde)

It takes an antenna for 403 MHz, one for FM, and some hours of aircraft.

- [ ] The experiment “radiosonde” hears a balloon at 403 MHz.
- [ ] The balloon rises on the Map, where SondeHub shows it too.
- [ ] Its temperature appears after about a minute.
- [x] “Find stations” at 98 MHz names the local FM stations within a minute. *2026-12-31, RTL-SDR: four stations within a minute, the two strong ones with their names*
- [ ] With the register on the RF map, distances and transmitters look right.
- [ ] The time of the last scan moves on every few seconds, also on a Raspberry Pi.
- [ ] GPS interference stays green on a normal day.
- [ ] A day agrees with gpsjam.org for the same region.

#### A station that moves takes its place from GPS

[Issue 576](https://github.com/fantuznet/sdr-revival/issues/576) · 0 of 6 proven · [how it works](gps.md#a-station-that-moves)

It takes a GPS receiver that gpsd reads, and one drive.

- [ ] Standing for an hour, the place does not change.
- [ ] On a drive the GPS panel says “Under way”, and the place is right within 200 m.
- [ ] The aircraft decoder readsb takes the new place without a restart.
- [ ] AIS-catcher or dump1090 starts again after 40 km, once.
- [ ] Ten minutes after the stop the panel says “Standing”, and the 3D reception map counts again.
- [ ] Back home, the map goes on with the setup from before the drive.

#### Experiments that found nothing yet

[Issue 313](https://github.com/fantuznet/sdr-revival/issues/313) · 0 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](inventions.md)

It takes a powered GPS antenna that sees the sky, or a 2 m antenna that points at the GRAVES radar.

- [ ] “gps-tof” hears satellites that a GPS receiver hears at the same time.
- [ ] “meteors” hears echoes in a night.
- [ ] “radio-check” passes on a healthy radio.

#### FT8 stations on the Map, and the map on a touch panel

[Issue 337](https://github.com/fantuznet/sdr-revival/issues/337) · 0 of 6 proven · [how it works](traffic-map.md)

It takes WSJT-X with a radio for short wave, or a 7 inch touch panel.

- [ ] WSJT-X receives FT8 for an hour, and its squares appear on the Map within a minute.
- [ ] Stations and locators agree with WSJT-X's own window.
- [ ] The same for FT4, and the Map stays quick with a log of more than 100 MB.
- [ ] Touch panel: buttons and markers can be hit with a finger, and names read from half a metre.
- [ ] A Raspberry Pi redraws the map with 50 aircraft without a visible pause.
- [ ] After a night on the map the browser has not grown.

#### Scan list in a handheld, and the short-wave beacons

[Issue 377](https://github.com/fantuznet/sdr-revival/issues/377) · 0 of 2 proven · [how it works](countries.md)

It takes an FM handheld that CHIRP can write, or a radio for short wave.

- [ ] The scan list, written into a handheld with CHIRP, has the right shift and tone.
- [ ] One beacon of the NCDXF is heard at the second that the Beacons part names.

#### Receiving in another country

[Issue 373](https://github.com/fantuznet/sdr-revival/issues/373) · 0 of 1 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](regions.md)

It takes an evening in Italy, Germany, Austria, Spain, Great Britain or the USA.

- [ ] The bands of that country's region receive what they name.

#### The own weather sensor at 868 MHz

[Issue 590](https://github.com/fantuznet/sdr-revival/issues/590) · 0 of 5 proven · RTL-SDR or HackRF One · [how it works](dashboard.md#an-own-sensor)

It takes a Feather RP2040 RFM69 and a BME280 board with their cable, and an antenna for 868 MHz.

- [ ] The board starts with the five files, and its red light blinks once a minute.
- [ ] A station at 868.3 MHz shows it in the Sensors panel as Fineoffset-WH25, with believable values.
- [ ] The spectrum view shows its signal in the middle of 868.35 MHz, less than 200 kHz wide.
- [ ] From the balcony or the garden it reaches the box for a day with few gaps.
- [ ] Its small cable pulled out and put back: three blinks, then it goes on by itself.

#### CB radio and packet radio at 27 MHz

[Issue 632](https://github.com/fantuznet/sdr-revival/issues/632) · 0 of 7 proven · RTL-SDR, Airspy R2 / Mini or HackRF One · [how it works](cb-radio.md)

It takes an antenna for 27 MHz.

- [ ] In OpenWebRX+ with the profile cb a CB station is heard, on the channel it says it uses.
- [ ] The quick start “Watch CB channel 9” notes a signal, and stays quiet without one.
- [ ] The quick start “CB packet radio” reads a packet on channel 24 or 25, and it stands in the message log.
- [ ] OpenWebRX+ with the profile cb-data reads the same packet.
- [ ] The callsign log shows the sender of that packet; a Swiss call sign for CB data has the tag CB data.
- [ ] On one route, numbered packets on 27.235 and on 144.8 MHz show how far each band carries.
- [ ] With the CB antenna, short-wave broadcast does not overload the radio at 27 MHz.

### Antennas, maps and direction finding

#### Point page with a real Yagi

[Issue 414](https://github.com/fantuznet/sdr-revival/issues/414) · 1 of 17 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](pointing.md)

It takes a directional antenna held by hand, a phone, a radio that no station uses.

- [ ] “Check” on three to five known directions: how far off the readings are, and whether the correction helps.
- [ ] The level follows the antenna without a delay that bothers.
- [ ] With the antenna at rest on a steady signal the number is steady.
- [ ] Close to a strong transmitter the page turns the gain down by itself, neither too early nor too late.
- [ ] A signal with pauses: the meter holds its level between two pulses, and a sweep gives a usable bearing.
- [x] Tuned 5 to 10 kHz off, the page says so, and one tap puts the meter on the signal. *2027-01-01, RTL-SDR and HackRF One: 7 kHz beside, the page said 7.0 and 7.1 kHz, and one tap set the meter on the signal*
- [ ] Android: the needle agrees with a map bearing, and how much the metal of the antenna pulls it.
- [ ] iPhone: the same, lying flat and held upright.
- [ ] The phone asks for its motion sensors, and the compass starts after a yes.
- [ ] The needle follows a quick turn, and a whole turn brings the direction closer to the map.
- [ ] After “It points at … now” the bearing is still right when you turn away and back.
- [ ] A turn all around finds the known bearing, and beam width and front to back come near the data sheet.
- [ ] Three bearings on a known transmitter: it is inside the area on the map.
- [ ] One wrong bearing among five is marked, and the suggested next place makes the area smaller.
- [ ] A bearing and a sweep taken without the box arrive later, once each and with their own time.
- [ ] A satellite is strongest where the page says, through its Doppler shift.
- [ ] Outdoors: the screen stays on and is readable, and the tone is loud enough.

#### 3D reception map

[Issue 274](https://github.com/fantuznet/sdr-revival/issues/274) · 0 of 14 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](reception-3d.md)

It takes some days of aircraft from the box's own antenna.

- [ ] The first start reads the stored messages, and decoding does not stutter meanwhile.
- [ ] Skyline and relief match what one sees from the antenna.
- [ ] The share of signals from beyond the terrain is plausible.
- [ ] The advice for a blocked direction matches what stands there.
- [ ] After moving the antenna, “Start a new setup now” and a day of traffic give a useful comparison.
- [ ] The picture turns smoothly on the PC and on a phone.
- [ ] “Live now” agrees with the ADS-B panel.
- [ ] The correction for the air pressure fits the day's weather.
- [ ] “Try another height or place” gives about the reach that is heard, at the height the antenna has.
- [ ] “Find the best places” names hills that one would expect.
- [ ] The file opens in Google Earth, with everything in its place.
- [ ] “sdrbox reception” gives the same numbers as the panel.
- [ ] “Over time” stays within about 1 dB in a week, without a false warning.
- [ ] With 6 dB less gain for three days, the panel and the health check warn.

#### The land around in the 3D reception map

[Issue 382](https://github.com/fantuznet/sdr-revival/issues/382) · 0 of 6 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](reception-3d.md#the-land-around)

It takes the terrain to 200 km, and stations with a known place.

- [ ] “Get the terrain to 200 km” fetches the tiles, and the box stays responsive.
- [ ] “From the antenna” shows the skyline that one sees from the roof.
- [ ] Five to ten repeaters or beacons on 2 m and 70 cm: heard where the map says open, not heard where it says closed.
- [ ] APRS stations heard directly stand on land that the map calls open.
- [ ] Turning a directional antenna to a marked slope helps where there is no direct way.
- [ ] The picture turns smoothly with the wide terrain.

#### How often aircraft are heard, and what is missed

[Issue 464](https://github.com/fantuznet/sdr-revival/issues/464) · 0 of 10 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](reception-3d.md#how-often-what-is-missed-and-why)

It takes some days of aircraft from the box's own antenna.

- [ ] “What is missed, and why”: the reasons per direction match what stands there.
- [ ] The share heard is compared with “Missed aircraft (online data)” of the same hour, per distance.
- [ ] After a change known in dB (cable, amplifier, 6 dB less gain) the reach moves by about what the table says.
- [ ] Aircraft on the ground appear on the runways, and not in the numbers of the sky.
- [ ] With the box's own decoder more aircraft have a place than before, and none a wrong one.
- [ ] APRS through a digipeater is drawn at the digipeater.
- [ ] Points of the air band appear near the ADS-B points of the same aircraft.
- [ ] The reach at 1000 m fits a light aircraft or an approach that one can see.
- [ ] The three shells turn smoothly on the PC and on a phone.
- [ ] In Google Earth the two inner spaces look like the picture on the page.

#### The new chapters and files of the 3D reception map

[Issue 473](https://github.com/fantuznet/sdr-revival/issues/473) · 0 of 11 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](reception-3d.md#how-many-of-the-messages-arrive)

It takes some days of aircraft from the box's own antenna; a second radio, a balloon or a 3D printer for some of them.

- [ ] “Messages received”: after a day the share falls steadily with the distance.
- [ ] “Messages received”: the share of the ships fits what one sees on the water.
- [ ] “By hour of the day” finds something that is switched on at the same hours for three days.
- [ ] “play a day” runs smoothly on the PC and on a phone, and agrees with the sky.
- [ ] “Two antennas in one picture” with two radios on 1090 MHz for some days: the verdict is believable.
- [ ] The planner's share for another height comes true a week after the antenna was raised.
- [ ] “Weather balloons” after one whole flight: the share fits that of another decoder.
- [ ] “Fixed senders”: the FM stations that are missing cannot be heard with a car radio either.
- [ ] “Aircraft that are never heard” shows both counts after an hour of “Missed aircraft (online data)”.
- [ ] The STL file is printed without support, and the .glb file opens in Blender.
- [ ] On a Raspberry Pi: times, load and size of the database after a week.

#### Known senders judge the antenna

[Issue 577](https://github.com/fantuznet/sdr-revival/issues/577) · 1 of 10 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](inventions.md#known-senders)

It takes one radio, and for each check an antenna for that band.

- [ ] One look at a slice between 108 and 118 MHz names at least one VOR of an airport, and the angle fits the direction on a map.
- [ ] A DAB+ block with several transmitters shows their codes, and a register or list that has them names the nearest.
- [ ] Amateur beacons on 144 or 432 MHz are read with their call.
- [ ] An FM repeater with a CTCSS tone is found on its frequency while somebody talks.
- [ ] Short-wave beacons on 14.1 MHz are named, and ncdxf.org agrees about who sent at that time.
- [ ] DCF77 on 77.5 kHz is recognised, with a radio and antenna for long wave.
- [ ] After an hour on 137.5 MHz “Every band” says which Orbcomm satellites were heard above the land.
- [ ] With an antenna for 1.6 GHz, the Iridium satellites heard are those that a pass list shows above the horizon.
- [ ] The Inmarsat satellite in the south is heard.
- [x] An antenna survey with “Every source in turn” has a turn for each of the ticked ones, and the time in the result is right. *2026-12-31, RTL-SDR: 12 sources, each for the planned seconds*

#### Every band, and one radio for every source in turn

[Issue 520](https://github.com/fantuznet/sdr-revival/issues/520) · 1 of 9 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](antenna-survey.md#every-source-in-turn)

It takes a wideband antenna and a radio for a quarter of an hour; for some checks a second survey after a change.

- [x] “Every source in turn” for 15 minutes: every source gets its turn, and the radio is free at the end. *2026-12-31, RTL-SDR: 12 sources in 15 minutes, and the aircraft station came back by itself after a second survey*
- [ ] The seconds under each band agree with the plan, and a change takes a few seconds.
- [ ] Two surveys with a known change between them: the sentence about the steady senders fits.
- [ ] A side behind a wall is named for several bands, a side that one antenna misses for one.
- [ ] “Every band” after a day: hours listened and gains are the real ones.
- [ ] The share of FM transmitters and repeaters in “Every band” is believable.
- [ ] The free part of the sky for GPS and satellites is the one that is really free.
- [ ] Networks without a place count with a level, and 380 to 400 MHz shows no frequency.
- [ ] Someone takes the radio during a survey: it stays theirs, and the turns go on later.

#### WiFi on the RF map

[Issue 276](https://github.com/fantuznet/sdr-revival/issues/276) · 1 of 4 proven · [how it works](rf-map.md)

It takes a WiFi card in the box, or an account at wigle.net.

- [x] “Count with this box's WiFi card” counts the networks while the box runs as its own user. *2026-12-26, a Broadcom BCM4331: 8 networks from the card's last list, and it said that the list was old*
- [ ] The same on a box without NetworkManager.
- [ ] “Ask WiGLE for this map” with a real account.
- [ ] The export of the WiGLE phone app is read.

#### Noise beside a railway, a substation and a solar roof

[Issue 394](https://github.com/fantuznet/sdr-revival/issues/394) · 0 of 3 proven · RTL-SDR, Airspy R2 / Mini or HackRF One · [how it works](rf-map.md)

It takes a radio and an antenna for short wave, outdoors.

- [ ] 30 m from an electrified main line, on 7 and 14 MHz, with and without a train.
- [ ] Beside a substation from 76 kV, and beside a smaller one.
- [ ] Beside a solar roof, before and after dark.

#### Finding a transmitter with several boxes (TDOA)

[Issue 334](https://github.com/fantuznet/sdr-revival/issues/334) · 0 of 4 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](tdoa.md)

It takes three receivers at different places.

- [ ] “sdrbox tdoa nodes” reports every node as ready, one of them over WireGuard.
- [ ] “Locate once” finds a transmitter whose place is known, and how far off.
- [ ] An hour of hunt mode leaves no missed run unexplained, and the nodes' stations come back.
- [ ] The street map lies where the nodes are, and without it nobody is asked for tiles.

#### What an antenna for aircraft misses, and the antenna meter

[Issue 426](https://github.com/fantuznet/sdr-revival/issues/426) · 1 of 2 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](adsb.md#what-the-antenna-misses)

It takes an antenna for 1090 MHz, its position set on the box, and the internet for the comparison.

- [x] The comparison with online data names the aircraft that the antenna misses, and its advice fits what stands around the antenna. *2026-12-26, RTL-SDR: 64 of 157 aircraft in sight heard in an hour, and the advice fitted*
- [ ] The antenna meter on the Map moves by some dB when the antenna is turned or moved, and comes back with it.

#### The phone's position in the dashboard

[Issue 112](https://github.com/fantuznet/sdr-revival/issues/112) · 0 of 1 proven · [how it works](tracks.md#phone-location-for-fox-hunts-and-rf-surveys)

It takes a phone, on the box's https address.

- [ ] “My position” in the Fox hunt works on a phone, after the box's certificate was accepted.

#### Two radios side by side

[Issue 612](https://github.com/fantuznet/sdr-revival/issues/612) · 0 of 6 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](side-by-side.md)

It takes two radios that are free, two antennas, and a splitter for the first check.

- [ ] Two equal RTL-SDRs on one antenna through a splitter differ by less than 1 dB.
- [ ] With two antennas at a fixed gain on FM or DAB+, the sentence agrees with what you hear.
- [ ] After changing the antenna cables over with the panel stopped, the antennas' share changes sides and the radios' share stays.
- [ ] An Airspy R2 beside an RTL-SDR: the signals line up, and the shift agrees with Calibration.
- [ ] Starting a station on one of the two takes that radio back, and the panel names it.
- [ ] Ten minutes with both on the box's own computer: no lost samples.

### Transmit

#### First transmission, into a dummy load

[Issue 340](https://github.com/fantuznet/sdr-revival/issues/340) · 0 of 7 proven · HackRF One or bladeRF x115 · [how it works](transmit.md)

It takes a transmitting licence, a dummy load and a power meter.

- [ ] A Morse beacon every 2 minutes for half an hour: each starts within seconds of its minute, with two lines in the log.
- [ ] The receivers near the frequency pause and come back every time, OpenWebRX+ too.
- [ ] A recording near the frequency is not interrupted.
- [ ] “STOP” works between two transmissions and during one.
- [ ] Without its USB plug the beacon leaves the turn out or ends, and the health check says so.
- [ ] The output power, measured with a meter.
- [ ] A transmission with a foreign prefix, and a real GPS fix compared with the saved position.

### Dashboard, other boxes and other computers

#### The web receiver keeps its listeners

[Issue 204](https://github.com/fantuznet/sdr-revival/issues/204) · 3 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](openwebrx-devices.md#fewer-restarts)

- [x] The box has its own login for OpenWebRX+, and “Live removal” is on. *2026-12-26, Airspy R2 and HackRF One: on, after 12-openwebrx.sh had made the login*
- [x] “Free” on one radio leaves the listener on the other one connected. *2026-12-26, Airspy R2 and HackRF One: no gap in 70 seconds, both ways round*
- [x] A radio that is added waits until the listener leaves, at most ten minutes. *2026-12-26, Airspy R2 and HackRF One: one restart after 600 seconds, sound until then*

#### The Guide page on a real box and a phone

[Issue 424](https://github.com/fantuznet/sdr-revival/issues/424) · 0 of 6 proven · [how it works](guide.md)

It takes a phone.

- [ ] The ticks match what the box has really done.
- [ ] The goal with the GPS clock, from the first step to the last. Unplugged, the step says “Now: …”.
- [ ] The goal with the Yagi: the strip leaves enough of the screen for the meter.
- [ ] The goal with the networks, with one radio and with two.
- [ ] The strip on a real phone: at the bottom edge, with the keyboard open, with larger text.
- [ ] Every step says what the screen shows.

#### Night colours and the pages on a phone

[Issue 450](https://github.com/fantuznet/sdr-revival/issues/450) · 0 of 7 proven · [how it works](dashboard.md#light-dark-and-night)

It takes an iPhone or an Android phone, and a dark place outside.

- [ ] Outside in the dark with “Night” and the brightness turned down: the Point page is readable, and your eyes stay used to the dark.
- [ ] What the phone itself still draws in white or blue at night is written down (keyboard, lists, bars).
- [ ] At night with a waterfall running, the phone gets neither warm nor slow.
- [ ] In the sun “Light” is readable at full brightness.
- [ ] One hand, also with gloves: the buttons are large enough, and the meter, the rose and the large button are on one screen, upright and on its side.
- [ ] An iPhone does not zoom into the page when you touch a field.
- [ ] The tables that turn into blocks on a phone are easy to read.

#### A Raspberry Pi on the Fleet page

[Issue 349](https://github.com/fantuznet/sdr-revival/issues/349) · 0 of 10 proven · [how it works](fleet.md)

It takes a Raspberry Pi 3 or 4 with sdrbox.

Two PCs, one with Windows and one with Debian, were paired on 26 December 2026, the message log of a week came over, and one started and stopped a station of the other. No Pi yet.

- [ ] After “fleet share” on the Pi and “fleet join” on the PC the Pi appears without a restart.
- [ ] Temperature, load, memory, disk and radios are those of the Pi.
- [ ] With “share --control” the PC stops and starts a station, without it the buttons stay off.
- [ ] Without its network cable the Pi is late, then down after a minute, and comes back by itself.
- [ ] With another address the Pi is still found by its name.
- [ ] Pairing over WireGuard.
- [ ] What it costs a Pi 3 to be watched.
- [ ] After “fleet announce on” another computer finds the box, also over WiFi and from Windows.
- [ ] A box that was paired by its address is found again after the address changed.
- [ ] A box on another internet connection calls the main box through its router.

#### The Raspberry Pi images

[Issue 324](https://github.com/fantuznet/sdr-revival/issues/324) · 0 of 6 proven · [how it works](raspberry-pi.md)

It takes a Raspberry Pi 3 or 4 and a card.

- [ ] The image with Raspberry Pi OS starts on a Pi 3 and on a Pi 4.
- [ ] The image with Ubuntu starts on both.
- [ ] The login from the card works, and the Pi is found as sdrbox-pi.local.
- [ ] Aircraft and 433 MHz stations run with sticks on a powered hub.
- [ ] The touch screen page starts on a panel.
- [ ] A week of running: temperature, writes to the card, restarts.

#### The box's own aircraft decoder on a Raspberry Pi

[Issue 448](https://github.com/fantuznet/sdr-revival/issues/448) · 0 of 3 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](adsb.md)

It takes a Raspberry Pi 4 with an antenna for 1090 MHz.

- [ ] Half an hour with the own decoder and half an hour with readsb: messages, aircraft with a position, and the share of the processor.
- [ ] The station's log never says that the computer is too busy for the weakest aircraft.
- [ ] Whether two helper processes start in dense traffic is written down.

#### The index by place on a real message log

[Issue 481](https://github.com/fantuznet/sdr-revival/issues/481) · 4 of 5 proven · [how it works](dashboard.md#search-by-place)

It takes a box with some weeks of messages, best a Raspberry Pi 3 or 4.

- [ ] After the update the dashboard is there as fast as before, and the stations go on receiving.
- [x] How long the index took is written down, with the number of messages and the computer. *2026-12-27, a PC from 2012: 33 seconds for 46,637 messages, 9.5 minutes for a copy with twenty times as many*
- [x] After a restart in the middle it goes on where it was. *2026-12-27, a PC from 2012: on a copy of a real log it went on where it was, and every place was there*
- [x] How long a search around the box over the whole log takes is written down. *2026-12-27, a PC from 2012: 0.2 seconds over 46,637 messages, up to 0.4 over twenty times as many*
- [x] The Map over 7 days shows the aircraft of all of it, or says “in view” and brings those of each part when it is moved. *2026-12-27, a PC from 2012: 250 aircraft instead of the 73 of the newest 25,000 messages, in 0.2 seconds*

#### A power cut, a full card and a wrong clock

[Issue 566](https://github.com/fantuznet/sdr-revival/issues/566) · 0 of 5 proven · [how it works](maintenance.md#when-something-breaks)

It takes a Raspberry Pi 3 or 4 with a card you can write anew, and two or three stations on it.

- [ ] Ten times without power in the middle of its work: each time the stations are back by themselves.
- [ ] After that the health panel names each file that was damaged, and nothing is lost without a word.
- [ ] With a full card the stations go on, and the decodes of that time are in the message log once there is room.
- [ ] Without a network the clock is wrong after a start: no message is deleted, and the stations start.
- [ ] A radio is unplugged while the network cable is out: the alert comes when the network is back.

#### Windows with real radios

[Issue 336](https://github.com/fantuznet/sdr-revival/issues/336) · 2 of 9 proven · RTL-SDR, Airspy R2 / Mini, HackRF One or bladeRF x115 · [how it works](windows.md)

It takes a PC with Windows 11.

- [x] “sdrbox drivers install” gives an RTL-SDR its driver, and “sdrbox devices” lists it. *2026-12-26, RTL-SDR: ready eight seconds after the permission question*
- [ ] The same for a bladeRF.
- [x] The aircraft station receives for an hour. *2026-12-26, RTL-SDR: 135,744 messages from 65 aircraft without a restart, and its memory did not grow*
- [ ] The ship station receives ships from the air.
- [ ] The APRS station receives packets from the air.
- [ ] One station per radio receives for an hour, and stops and starts from the dashboard.
- [ ] A radio that is unplugged while it receives says so, and its station comes back.
- [ ] Live spectrum at the highest rate has no gaps.
- [ ] After sleeping and waking the stations come back.

#### Home Assistant and the decodes of OpenWebRX+

[Issue 589](https://github.com/fantuznet/sdr-revival/issues/589) · 0 of 5 proven · [how it works](home-assistant.md)

It takes a home with an MQTT broker, a weather sensor in reach, and OpenWebRX+ on another radio.

- [ ] A real weather sensor appears in Home Assistant with the right name, unit and value, and goes on for a day.
- [ ] A radio that is unplugged says so in Home Assistant within ten minutes, and again when it is back.
- [ ] After a restart of the broker, of Home Assistant and of the box, everything comes back by itself.
- [ ] FT8 that OpenWebRX+ decodes on a real band is in the message log and in the callsign log.
- [ ] APRS stations or ships that OpenWebRX+ decodes are on the Map at the right place.

#### The wall view, and the visits of a sender

[Issue 614](https://github.com/fantuznet/sdr-revival/issues/614) · 0 of 5 proven · [how it works](kiosk.md#wall-view)

It takes a spare screen, and a message log of some weeks.

- [ ] The wall view on a television or monitor for a day: readable from across the room, and still up to date in the evening.
- [ ] On an old tablet or a Raspberry Pi with the kiosk, the map moves without stutter.
- [ ] The computer of the box goes off and on again: the wall says so, and goes on by itself.
- [ ] An aircraft that comes every day: its visits in Tracks agree with its timetable.
- [ ] On a log of 30 days the visits of a busy sender appear within a few seconds.

<!-- field tests: end -->
