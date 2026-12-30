# What receiver operators need

A practical question for a station with several antennas and receivers is
**why did this observation produce no useful data?** A waterfall can look
busy when the only strong signals are clocks in the receiver. A good signal
can also be present in the recording even if a decoder returns no frames.

For the v0.27.0 review we read 26 public discussions across four communities,
grouped below by the main question in each. We looked for gain, noise, drift,
pass failures, antennas, direction finding and converters. This is a small,
targeted sample with a satellite bias. Counts describe this reading list.
They cannot establish how common a fault is or rank demand across the hobby.
An individual report also cannot establish a fault in a particular model.

## Recurring questions

| Topic | Reports from operators | SDR box today | Next useful test |
| --- | --- | --- | --- |
| Noise, overload and gain (7) | [Computer noise](https://ham.stackexchange.com/q/1174), [laptop power](https://ham.stackexchange.com/q/16407), [AIS overload](https://ham.stackexchange.com/q/9547), [spectrum measurements](https://ham.stackexchange.com/q/7132), [gain by satellite](https://community.libre.space/t/7107), [Soapy settings](https://community.libre.space/t/8468), [changing RTL models](https://community.libre.space/t/13762) | [Compare surveys at fixed gain](antenna-survey.md#compare-signal-counts-by-band). Automatic gain scoring excludes the RTL clock harmonics. | Repeat A/B/A with the same radio, cable, bandwidth and gain. Compare clipping, noise and decoded messages per minute alongside peak counts. |
| Frequency error (6) | [HF conversion](https://ham.stackexchange.com/q/9220), [PLL lock](https://ham.stackexchange.com/q/16488), [published frequencies](https://community.libre.space/t/4116), [observed drift](https://community.libre.space/t/615), [software offsets](https://community.libre.space/t/9910), [LNB stability](https://forum.amsat-dl.org/index.php?thread/4924-bullseye-frequenzstabilit%C3%A4t/) | [Plan the mixer and tuning interval](rf-frontend.md#plan-a-receive-frequency-offline). Check the [Doppler track](amateur-satellites.md#the-doppler-shift). | Log the known carrier, dial reading, active oscillator and residual offset before and after warm-up. A slope alone cannot distinguish receiver drift from motion. |
| Missing data (4) | [USB claim](https://community.libre.space/t/6059), [passes without products](https://community.libre.space/t/11358), [station performance](https://community.libre.space/t/14731), [one missing channel](https://forum.krakenrf.com/t/2831) | [Recover interrupted scheduled recordings](satellite-pictures.md#interrupted-recordings). Show burst intervals separately from decoded frames. | Test a busy USB interface, a missing channel, a restart and a weak signal. Each should identify a distinct stage and a next step. |
| Antennas and bearings (4) | [Multiple receivers](https://community.libre.space/t/3268), [fixed UHF](https://community.libre.space/t/5057), [rotator control](https://community.libre.space/t/8651), [inconsistent bearings](https://forum.krakenrf.com/t/2762) | [Compare a switched antenna or calibrated recordings](bearing.md). Keep ambiguous directions visible alongside [terrain](bearing-terrain.md). | Use a known beacon at several angles. Repeat after a cable swap and retune. Show angular spread and the fraction of trials rejected. |
| LNB power and cabling (2) | [Abnormal current](https://forum.amsat-dl.org/index.php?thread/4865-problem-with-power-consumption-bulseye-lnb/), [one coax run](https://forum.amsat-dl.org/index.php?thread/3929-downconverter-und-lnb-ein-kabel/) | [Supply and isolation checks](rf-frontend.md#satellite-dish-converters) stay separate from frequency planning. | Document the supply, injector and DC block in each receive chain. Verify isolation before connecting the SDR. |
| Remote operation and identification (3) | [Remote audio](https://forum.krakenrf.com/t/2830), [Morse beacon ID](https://forum.krakenrf.com/t/2779), [M17 audio](https://forum.krakenrf.com/t/2801) | OpenWebRX+ supplies a browser receiver. The [sync-id experiment](inventions.md) can identify recurring digital modes, including M17. | Test browser listening and identifying a permitted recording separately. Recognizing synchronization does not prove intelligible audio. |

## Where existing projects fit

| Project | What to use it for | Where SDR box fits |
| --- | --- | --- |
| [OpenWebRX+](https://github.com/luarvique/openwebrx) | Shared browser tuning, waterfall and audio | Generate [receiver profiles](openwebrx-devices.md) and coordinate the same radio with other jobs. |
| [SatNOGS](https://docs.satnogs.org/projects/satnogs-client/en/stable/userguide.html) | Observations across networked ground stations, pass scheduling and station control | Schedule local recordings with other receiver work, preserve a partial pass and inspect its local log. |
| [SatDump](https://github.com/SatDump/SatDump) and [gr-satellites](https://github.com/daniestevez/gr-satellites) | Image processing and satellite telemetry respectively | Hand recordings to these decoders, supply local USP descriptions for selected channels and distinguish signal activity from a decoded result. |
| [KrakenSDR direction finding](https://github.com/krakenrf/krakensdr_doa) | Live direction finding with a coherent array | Explore spacing, phase checks and alternate bearings offline with SigMF files. Mixed free-running radios can observe activity independently. |

## Equipment priorities

1. **Test the existing receivers first.** A reference antenna and switch,
   a known filter and attenuator, and a way to compare cable paths will
   help separate overload, feed loss and propagation. The [Airspy HF+
   Discovery](https://airspy.com/airspy-hf-discovery/) is attractive for HF.
   Its tuner skips 31 to 64 MHz, so the profile generator checks the actual
   centre after frequency translation. Keep the end points available.
2. **For simultaneous bearings**, evaluate a [coherent KrakenSDR](https://www.krakenrf.com/)
   alongside the switched experiment. Compare repeated error at known angles
   before adding a live driver. Several radios on the same PC or on 10 MHz
   still need verified sample alignment and relative phase.
3. **For QO-100 reception**, a PLL LNB with a characterized oscillator and a
   DC-isolated feed is a useful low-cost extension. Check [BATC reception
   guidance](https://wiki.batc.org.uk/Receiving_Oscar_100_DATV_signals) and
   the [downlink frequencies](https://amsat-uk.org/satellites/geo/eshail-2/).
   The receive planner also covers the SpyVerter and [Ham It Up](https://www.nooelec.com/store/ham-it-up.html).
   A calculated IF says nothing about the filter passband or safe DC voltage.
4. **For comparisons across bands**, evaluate the [SDRplay RSPdx-R2](https://www.sdrplay.com/rspdxr2/).
   Check its input selection and per-input limits with the installed driver.
   What SDR box does with it is in [SDRplay RSP](sdrplay.md). Nobody has tried it on a real one.

## From an observation to a diagnosis

1. Check [receiver diagnostics](monitoring.md#receiver-diagnostics) for
   availability, cached clock readings and station-level counters.
2. Read [scheduled pass diagnostics](satellite-pictures.md#scheduled-pass-diagnostics)
   for the individual capture and decoder outcome. Use the [traffic map](traffic-map.md)
   to distinguish a recheck from missing local coverage.
3. [Record the receive path](antenna-survey.md#record-the-receive-path)
   before changing filters, gain or converter. Check the full translated
   passband in the [converter planner](rf-frontend.md#satellite-dish-converters).
4. [Compare setups](bearing.md#compare-setups-before-recording) for a known
   test beacon. Hardware results belong in the [field checklist](field-checklist.md).
