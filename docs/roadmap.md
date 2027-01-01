# Project roadmap

The [milestones](https://github.com/fantuznet/SDR-revival/milestones) group
work by objective. They carry no fixed delivery dates. A field report can
change the order. Safety, data loss, privilege boundaries and release
integrity take priority over features.

## v0.31.0 priorities

[SDR box v0.31.0](releases/v0.31.0.md) repairs what the first night of tests with three real
radios showed, and adds logins, five views and the apt repository. The new views and the logins have run with
simulated radios only. Records from real ones come first.

| Area | Software check | Field follow-up |
| --- | --- | --- |
| [Logins and roles](accounts.md) | Every address of the dashboard against every role, with simulated radios and transmitters. | Share [an installed box](https://github.com/fantuznet/SDR-revival/issues/615) with a second person. |
| [Band occupancy](band-occupancy.md), [side by side](side-by-side.md), [radio history](monitoring.md#radio-history), [wall view](kiosk.md#wall-view) | Made-up signals and simulated radios. | Watch [a real band for a day](https://github.com/fantuznet/SDR-revival/issues/611), compare [two antennas](https://github.com/fantuznet/SDR-revival/issues/612), keep [a week of history](https://github.com/fantuznet/SDR-revival/issues/613) and use [a real screen](https://github.com/fantuznet/SDR-revival/issues/614). |
| [Apt repository](apt-repository.md) | Signature and checksums of the published site. | Update a real box with `apt upgrade`. |
| [Helix antenna](helix-antenna.md) and its [printed holder](helix-holder/README.md) | An antenna simulation, and the shapes on the computer. | [Print, build and measure](https://github.com/fantuznet/SDR-revival/issues/609) one. |
| [Home Assistant and OpenWebRX+ decodes](home-assistant.md) | A real broker and Home Assistant in containers, made-up decodes through OpenWebRX+'s own parsers. | Run it [for a day at home](https://github.com/fantuznet/SDR-revival/issues/589), with a real sensor and real FT8. |
| [Weather satellites at 1.7 GHz](weather-satellites.md) | Made-up signals of all six kinds, decoded by SatDump. | Aim [a helix or a dish](https://github.com/fantuznet/SDR-revival/issues/595) at Elektro-L3 and MetOp. |
| Two small boards | The [weather sensor's](../firmware/weather-868/README.md) signal, calculated and read by rtl_433; the [signal generator](signal-generator.md) against a simulated chip. | Build the [sensor](https://github.com/fantuznet/SDR-revival/issues/590) and the [generator](https://github.com/fantuznet/SDR-revival/issues/591). |
| [More receivers](more-radios.md) | Tune, rate and gain rules for each model, through stand-in drivers. | Try an [Airspy HF+](https://github.com/fantuznet/SDR-revival/issues/563), [two Airspy R2](https://github.com/fantuznet/SDR-revival/issues/564), an [SDRplay RSP](https://github.com/fantuznet/SDR-revival/issues/572), an [RTL-SDR Blog V4](https://github.com/fantuznet/SDR-revival/issues/573) and a [HackRF Pro](https://github.com/fantuznet/SDR-revival/issues/574). |
| [Faults](maintenance.md#when-something-breaks) | Damaged files, full disks, clock jumps and lost networks, provoked on a server. | Cut the power of a [real Raspberry Pi](https://github.com/fantuznet/SDR-revival/issues/566). |
| [A station that moves](gps.md#a-station-that-moves) | Made-up drives through every part that uses the place. | [Drive with it](https://github.com/fantuznet/SDR-revival/issues/576). |
| [Known senders](inventions.md#known-senders) | Made-up signals of each kind. | Hear [airport beacons, DAB+ transmitters and satellites](https://github.com/fantuznet/SDR-revival/issues/577) with a real antenna. |
| [Receiver diagnostics](monitoring.md#receiver-diagnostics) | Compare cached clocks, USB errors, station counters and progress with probes disabled. | Compare the snapshot against receiver logs during a known pass. |
| [Observation history](satellite-pictures.md#scheduled-pass-diagnostics) | Distinguish contention, recovery, queue pressure and decoder outcomes. Exclude stale aircraft feeds from scoring. | Compare the recording length and signal evidence with the planned pass. |
| [Receive path](antenna-survey.md#record-the-receive-path) | Recheck converter limits and exclude incompatible noise measurements. | Verify the physical input, filters, bandwidth and oscillator error. |
| [Direction finding](bearing.md#compare-setups-before-recording) | Compare candidate frequencies and test synthetic pairs, triangles, a five-element array and switched levels. | Repeat known headings after retuning. Record ambiguities and error by band. |

## Continuing hardware priorities

Use the [field checklist](field-checklist.md) to distinguish simulated
checks from observations on a named radio and clock. Every check on a real
radio that is still open is in [Field tests](field-tests.md).

| Priority | Acceptance evidence |
| --- | --- |
| P0 · Clock identity and lock | Refuse commands on ambiguous or placeholder serials. Display the receiver fix separately from the clock GPS and PLL flags. Investigate [firmware 1.17](https://github.com/fantuznet/SDR-revival/issues/207) with the vendor before a firmware change. |
| P1 · Clock qualification | Compare settings and flags on the [LBE-1418](https://github.com/fantuznet/SDR-revival/issues/191) and [142x family](bodnar-142x.md) with independent reads. Physical writes need a separate isolated bench decision. |
| P1 · bladeRF flashing | Update the FX3 firmware and store an FPGA on a [real x115](https://github.com/fantuznet/SDR-revival/issues/241). Writes now [finish before Ctrl-C or a closed terminal](firmware.md#bladerf-fx3-firmware-and-fpga-images) ends sdrbox. |
| P1 · Images | Start the [Raspberry Pi images](raspberry-pi.md) on a [real Pi 3 and 4](https://github.com/fantuznet/SDR-revival/issues/324). So far they have booted on an emulated Pi 3 only. |
| P1 · Windows | Receive ships and APRS, run a station for days, and try the Airspy, HackRF and bladeRF on [a real Windows PC](https://github.com/fantuznet/SDR-revival/issues/336). One RTL-SDR has been through the setup, sensors, FM and an hour of aircraft. Find out why [one run of the aircraft decoder](https://github.com/fantuznet/SDR-revival/issues/421) did not end. |
| P1 · Transmit | Run the first [beacon](transmit.md#repeat-it-a-beacon) into a [dummy load](https://github.com/fantuznet/SDR-revival/issues/340), with a second radio that listens. |
| P1 · Rules by country | Confirm the [open points in the country files](https://github.com/fantuznet/SDR-revival/issues/371), and see a real GPS fix in another country [stop the transmitter](countries.md#when-the-gps-says-something-else). Try a [receive region](https://github.com/fantuznet/SDR-revival/issues/373) on the air. |
| P1 · bladeRF reception | Keep the [DC offset off the signal](https://github.com/fantuznet/SDR-revival/issues/268) in OpenWebRX+ bands and recordings, checked on the radio. |
| P1 · Reliability | Keep the kiosk responsive during a catalogue scan. Cover both worker expiry and delayed responses within the TDOA deadline. |
| P2 · DMR | Check [the channel scan and the live monitor](dmr.md) on a [known repeater](https://github.com/fantuznet/sdr-revival/issues/235) with the box's own radios. An idle repeater passed on 2026-12-24, recorded and live, and two calls on 2026-12-26, one in each time slot. The time slot still has to be compared with a DMR radio. |
| P2 · Clear calls | Record [calls of a real network](clear-traffic.md#how-far-it-is-proven) with the box's own radios and listen to them, and read a text message from the air: [DMR](https://github.com/fantuznet/SDR-revival/issues/441), [TETRA](https://github.com/fantuznet/SDR-revival/issues/443). |
| P2 · Networks across radios | Repeat the [network watch](network-watch.md#how-far-it-is-proven) with [three or more of the box's radios](https://github.com/fantuznet/SDR-revival/issues/354) in busy hours. Compare [DMR channel numbers with a certain source, and look at the history](https://github.com/fantuznet/SDR-revival/issues/416) after some days. |
| P2 · TETRAPOL networks | Let the box's radios [watch real ones](https://github.com/fantuznet/SDR-revival/issues/461) with two radios and over days. One radio has [watched them for an hour](tetrapol.md#how-far-it-is-proven). |
| P2 · Several boxes | Pair a [real Raspberry Pi](https://github.com/fantuznet/SDR-revival/issues/349) with the PC on the [Fleet page](fleet.md). Two PCs, one with Windows and one with Debian, have done it. |
| P2 · New decoders | Receive a [weather balloon, distant FM stations and the GPS interference watch](https://github.com/fantuznet/SDR-revival/issues/294) on the box's own antennas. Compare [TETRA neighbour cells and DMR neighbour sites](https://github.com/fantuznet/SDR-revival/issues/296) with real networks. |
| P2 · Satellite pictures | Decode a [pass on 137.1 MHz](https://github.com/fantuznet/SDR-revival/issues/389) (one on 137.9 MHz became pictures by itself on 2026-12-26). |
| P2 · Amateur satellites | Decode packets and pictures of [real passes](https://github.com/fantuznet/SDR-revival/issues/422), first the [pictures from the ISS](amateur-satellites.md#which-satellites) between 2026-12-31 and 2027-01-08 (a first night of passes ran by itself on 2026-12-27, with Morse of three satellites). Check their [Doppler curves](amateur-satellites.md#the-doppler-shift) on [more passes and radios](https://github.com/fantuznet/SDR-revival/issues/454). |
| P2 · Point page | Take bearings, a pattern and a satellite pass with a [real Yagi and a phone's compass](https://github.com/fantuznet/SDR-revival/issues/414) on the [Point page](pointing.md). |
| P2 · Night and phones | See whether the [night colours](dashboard.md#light-dark-and-night) keep eyes used to the dark, and use the pages with one hand on an [iPhone and an Android phone](https://github.com/fantuznet/SDR-revival/issues/450). |
| P2 · Guide | Follow the paths of the [Guide page](guide.md) on [the real box and a phone](https://github.com/fantuznet/SDR-revival/issues/424). |
| P2 · Sharing radios | Watch radios [change hands](radio-plan.md) between a planned run, a booking and a program of your own on [the real radios](https://github.com/fantuznet/SDR-revival/issues/451). |
| P2 · 3D reception map | Compare the picture with [what the real antenna hears](https://github.com/fantuznet/SDR-revival/issues/274), its land colours with [stations on the air](https://github.com/fantuznet/SDR-revival/issues/382), and the [new chapters](https://github.com/fantuznet/SDR-revival/issues/473) with aircraft, balloons and transmitters. Try [every band and every source in turn](https://github.com/fantuznet/SDR-revival/issues/520) on a real antenna, also with the [known senders](https://github.com/fantuznet/SDR-revival/issues/577). |

## v0.19.0 hardware reliability and precision timing

[Milestone and open work](https://github.com/fantuznet/SDR-revival/milestone/5)

| Stage | Acceptance evidence |
| --- | --- |
| M1 · Protect clock settings | Refuse invalid configuration and mismatched device selections. Acknowledge drive changes and report partial updates without replay. Verify Debian and Ubuntu upgrades. |
| M2 · Inspect timing | Test passive [satellite samples](bodnar-telemetry.md), [read-only LBE-142x status](bodnar-142x.md) and the [independent reader](bodnar-comparison.md). Keep no data, no fix and unlocked distinct. |
| M3 · Qualify receivers | Export the [hardware report](support-levels.md). Record the physical clock firmware, load and signal level separately. Compare Airspy startup with [receiver timeout evidence](airspy-report.md). A PortaPack CLKIN indication alone cannot identify the source. |
| M4 · Exercise unattended operation | Compare idle and stalled receivers, verify station cleanup and listener continuity, and interrupt a staged archive update. The prior snapshot must remain verifiable. |
| M5 · Verify the release | Check upgraded configuration, browser controls, package ownership and the published inventory. Record simulation, package and physical results separately. |

For the LBE-1418, start [#191](https://github.com/fantuznet/SDR-revival/issues/191)
with the device connected by USB only. Record the firmware and compare
non-root status and settings with the vendor tool. No output or bias power
changes are needed. Reserve independent measurements of both outputs and
of bias-tee switching for a qualified bench.

The [hardware milestone](https://github.com/fantuznet/SDR-revival/milestone/1)
tracks receiver and endurance records. Mobile geolocation, bearings from
a real direction finder, conducted band-edge measurements and the voltage
checks that remain need field evidence.

## Baseline in v0.30.0

[SDR box v0.30.0](releases/v0.30.0.md) tells Home Assistant what the box hears, takes the decodes of
OpenWebRX+ into its log, reports on each week and records the weather satellites at 1.7 GHz.

## Baseline in v0.29.0

[SDR box v0.29.0](releases/v0.29.0.md) keeps a station going through damaged files, full
disks and clock jumps, and adds the Airspy HF+, SDRplay RSP, RTL-SDR Blog V4 and HackRF Pro
in software.

## Baseline in v0.28.0

[SDR box v0.28.0](releases/v0.28.0.md) compares direction finding setups before
a recording and shows what receiver, recorder and decoder each observed. The
[operator review](operator-needs.md) behind it compares 26 public discussions
and existing receiver projects.

## Baseline in v0.27.0

[SDR box v0.27.0](releases/v0.27.0.md) compares saved antenna surveys,
checks [bearings](bearing.md) from calibrated recordings, plans receiver
frequencies behind converters and recovers scheduled satellite recordings.
For field checks, record the feed path, gain and reference signal. Repeat
the same observation after a retune before trusting a bearing.

## Baseline in v0.26.0

[SDR box v0.26.0](releases/v0.26.0.md) adds receiver preflight, finite test runs,
native Airspy rate selection and measured queue pressure. The next step is a permitted
test with an independent receiver for [DMR](https://github.com/fantuznet/SDR-revival/issues/441)
and [TETRA](https://github.com/fantuznet/SDR-revival/issues/443). Compare timestamps,
burst counts and dropped time at the same rate and channel count. Keep recordings private.

## Baseline in v0.25.2

[SDR box v0.25.2](releases/v0.25.2.md) repairs what the first day with 0.25.1 showed. The
[station watch](station-watch.md#what-a-stations-state-means) and the
[Map](traffic-map.md) no longer say more than was heard, the Map over 24 hours is fast again,
the [gain search](gain.md#how-the-tuner-picks-a-step) no longer stops far too low, and
recordings of [clear calls](clear-traffic.md#when-they-are-deleted) are deleted in time. The
search by place has run on a real message log, not yet on a Raspberry Pi.

[SDR box v0.25.1](releases/v0.25.1.md) keeps strong stations beside the band out of what a
HackRF shows, checks its [receive amplifier](gain.md) and repairs its gain search. All three
were checked on a real HackRF One on 27 December 2026. It adds a
[search by place](traffic-map.md#a-busy-window) in the message log, a
[watch over chosen stations](station-watch.md) and a [test for the decoders](decoder-test.md).
Those have run on made-up data and recordings only.

[SDR box v0.25.0](releases/v0.25.0.md) records and decodes [amateur
satellites and the ISS](amateur-satellites.md), adds a [Point page](pointing.md)
for an antenna turned by hand and a [Guide](guide.md) through the tools, plans
[which radio does what](radio-plan.md), draws the
[antenna's coverage in space](reception-3d.md), follows
[DMR, TETRA and TETRAPOL networks](network-watch.md) to neighbour sites and over days,
[records clear DMR and TETRA calls](clear-traffic.md) and reads
[aircraft](adsb.md#with-the-boxs-own-decoder) from weaker signals. The gain search on FM
broadcast, the Meteor pictures, the network watch and the aircraft were checked on real
signals on 26 and 27 December 2026. Everything else new still needs the checks in the
table above.

[SDR box v0.24.0](releases/v0.24.0.md) holds transmissions to the
[rules of 14 countries](countries.md), shows several boxes on one
[Fleet page](fleet.md), divides [DMR and TETRA networks](network-watch.md)
between several radios, colours [the land to 200 km around](reception-3d.md#the-land-around)
by how signals get to the antenna, makes [pictures of satellite
passes](satellite-pictures.md) and adds a [setup program for
Windows](windows.md). An Airspy uses all its gain stages, checked on an R2 on
2026-12-26.

[SDR box v0.23.0](releases/v0.23.0.md) picks an FPGA image that keeps a
bladeRF 1 receiving, checks the 10 MHz of each radio against DAB+ and adds
weather balloons, FM stations by name, a GPS interference watch, TETRA
neighbour cells and DMR neighbour sites. TETRA cells within 0.5 ppm of a DAB+
reference were received on 2026-12-24 with a bladeRF x115
([results](tetra.md)).

[SDR box v0.22.0](releases/v0.22.0.md) adds a 3D reception map,
checks the OpenWebRX+ library before recommending bladeRF updates,
and shows both RF paths on the [XB-200](bladerf.md#full-duplex-rxtx-cabling).
The cabling guide leaves simultaneous operation on the bench to
[hardware qualification](https://github.com/fantuznet/SDR-revival/issues/11).

[SDR box v0.21.0](releases/v0.21.0.md) repairs bladeRF flashing and
reception, adds the DMR network scan and live monitor, binds clock backups
to one clock and makes the XB-200 an explicit choice. The next field checks
are bladeRF flashing on a real x115 ([#241](https://github.com/fantuznet/SDR-revival/issues/241)) and a
known DMR repeater
([#235](https://github.com/fantuznet/SDR-revival/issues/235)).

[SDR box v0.20.0](releases/v0.20.0.md) adds GPSDO identity checks,
a receiver query in the clock panel, OpenWebRX+ continuity reports,
verification of TETRA scans and a DMR recording check.

[SDR box v0.19.1](releases/v0.19.1.md) makes the DAB+ clock check hold when
two transmitters take turns, reads satellites from an LBE-1418 on request and
explains survey results that measured nothing.

[SDR box v0.19.0](releases/v0.19.0.md) adds passive clock telemetry,
read-only LBE-142x status, the hardware report and the first readings from
a physical LBE-1418 with an Airspy R2 and a HackRF One on its 10 MHz.
Still open: a physical
LBE-142x ([#193](https://github.com/fantuznet/SDR-revival/issues/193)). Live
device removal passed on a real box on 2026-12-26
([#204](https://github.com/fantuznet/SDR-revival/issues/204)).

[SDR box v0.18.2](releases/v0.18.2.md) guards clock identity and shared
drive changes, reports interrupted writes and detects missing configured
clocks. Physical qualification remains open in
[#191](https://github.com/fantuznet/SDR-revival/issues/191).

[SDR box v0.18.1](releases/v0.18.1.md) adds Linux USB
access for the Leo Bodnar LBE-1418 and Mini. The tests use simulated
devices. Physical qualification still needs a record of the clock model,
firmware, output level, wiring and receiver behavior. Follow the
[clock checks](clock-reference.md#leo-bodnar-gps-reference-clock) before
changing a reference shared by several receivers.

[Unattended operation in v0.18.0](releases/v0.18.0.md) adds station
progress checks, resource limits, private dashboard backups, shared
captures and receive-only IQ transfers. Each is opt-in. Start with
[one station](unattended-stations.md) before a multi-radio endurance run.

[Measurements and navigation in v0.17.0](releases/v0.17.0.md) includes
receiver clock checks, noise sweeps, spectrum and decoder measurements,
sender trails and keyboard controls for Lab recordings. Physical
receiver qualification remains open.

[RF Map in v0.16.2](releases/v0.16.2.md) checks local inputs before
reusing a calculation. The dashboard shows when the result was generated.
See [revisiting a map](rf-map.md#revisit-a-map) for limits and expiry.

The [v0.16.1 release notes](releases/v0.16.1.md) cover radio discovery,
antenna power, OpenWebRX+ restarts and Lab limits. The
[v0.16.0 release](releases/v0.16.0.md) introduced station recovery.
Stop acknowledges failed stations, guard expiry uses elapsed time,
and the Windows playback smoke test checks startup and shutdown separately.
RF Map exports the strongest in-band transmitter layer. Local command
readers have bounded output and shutdown tests.

See the [security review](security-review.md) for the earlier hardening work
and [SECURITY.md](../SECURITY.md) for private reporting. Before tagging a
release, review outstanding alerts, require passing checks on the candidate
commit and verify the package upgrade and release manifests. Routine
dependency updates proceed independently through the same CI gates.

## v0.16.1 reliability checks

[Milestone](https://github.com/fantuznet/SDR-revival/milestone/2)

- Run ten independent browser suites and five seeded controller orders.
  Preserve the failing command, exit status and logs. Include seed 6849
  and the backup file-descriptor regression. See [nightly tests](testing.md#nightly).
- Bound Lab catalogue scans, report listings and command options. Reuse
  waterfall data across annotations and invalidate it when samples or
  processing parameters change ([#164](https://github.com/fantuznet/SDR-revival/issues/164)).
- Make installer probes reliable with long command output, preserve local
  configuration and scope one-off radio discovery
  ([#168](https://github.com/fantuznet/SDR-revival/issues/168),
  [#169](https://github.com/fantuznet/SDR-revival/issues/169),
  [#174](https://github.com/fantuznet/SDR-revival/issues/174)).
- Verify antenna-power decisions for GPS and multi-receiver jobs. Test
  unsupported hardware, ambiguous identities and retained capture warnings
  ([#170](https://github.com/fantuznet/SDR-revival/issues/170)).
- Coalesce the initial OpenWebRX+ inventory and verify settings after a
  restart request. Exercise concurrent edits and bound corrective restarts
  ([#172](https://github.com/fantuznet/SDR-revival/issues/172)).
- Guard the planned channel and oscillator before opening the transmitter
  ([#157](https://github.com/fantuznet/SDR-revival/issues/157)). Reject
  malformed band definitions and bands outside the licence
  ([#158](https://github.com/fantuznet/SDR-revival/issues/158)).

For field verification, test an upgrade from v0.16.0 with saved settings
and with the service both running and stopped. Exercise cancellation and
recovery under simulated load, compare the
[benchmark guards](benchmarks.md#regression-guard) and complete the
[platform checks](../CONTRIBUTING.md#checks-ci).

## Hardware and browser qualification

The [hardware milestone](https://github.com/fantuznet/SDR-revival/milestone/1)
runs alongside software development. Follow the [bring-up sequence](bringup.md)
and attach a dated [qualification record](support-levels.md) to each issue.

- Record the host and USB layout ([#8](https://github.com/fantuznet/SDR-revival/issues/8)).
  Check RTL-SDR ([#9](https://github.com/fantuznet/SDR-revival/issues/9)),
  Airspy ([#10](https://github.com/fantuznet/SDR-revival/issues/10)),
  bladeRF ([#11](https://github.com/fantuznet/SDR-revival/issues/11)) and
  HackRF ([#12](https://github.com/fantuznet/SDR-revival/issues/12))
  individually for 60 seconds each. Require zero drops and a sample rate
  within 0.5% of the requested rate.
- Test all five together for ten minutes, then run the usual stations for
  24 hours. Record USB errors, overflows and temperatures
  ([#13](https://github.com/fantuznet/SDR-revival/issues/13)).
- The gaps of an Airspy in OpenWebRX+ came from changes of the sample rate.
  [`one_rate: true`](openwebrx-devices.md#an-airspy-that-stops-for-6-seconds-between-bands) ends them, as
  measured on a real one ([#115](https://github.com/fantuznet/SDR-revival/issues/115)).
  Adding a device to OpenWebRX+ still restarts it, after listeners leave
  or `hold:` runs out; removals go live with a login
  ([fewer restarts](openwebrx-devices.md#fewer-restarts)).
- Record bias-tee voltage and handover per device
  ([#124](https://github.com/fantuznet/SDR-revival/issues/124)).
- Compare the edges of a transmitted signal with a spectrum analyser. In the samples
  that go to the radio, the [images of the resamplers](transmit.md#images-of-the-resamplers)
  are more than 80 dB below the signal
  ([#159](https://github.com/fantuznet/SDR-revival/issues/159)).
- Confirm phone location on a trusted HTTPS installation in Firefox.
  Test permission denial, timeout and manual placement as well as success
  ([#112](https://github.com/fantuznet/SDR-revival/issues/112)).

## v0.17.0 measurements and navigation

[Milestone](https://github.com/fantuznet/SDR-revival/milestone/3)

- The spectrum, gain tools and antenna reports separate noise density in
  dBFS/Hz from tone power. The dashboard can run a sweep, rank antennas
  and download the report
  ([#162](https://github.com/fantuznet/SDR-revival/issues/162),
  [#163](https://github.com/fantuznet/SDR-revival/issues/163)).
- Lab uses known decoder or mode bandwidths for annotations. Indexed
  recordings open in Captures for keyboard or pointer measurements
  ([#165](https://github.com/fantuznet/SDR-revival/issues/165)).
- The dashboard distinguishes Dire Wolf audio levels, native pager bursts
  and live channel measurements and labels missing data
  ([#113](https://github.com/fantuznet/SDR-revival/issues/113)).
- Sender links open the selected trail on the traffic map
  ([#177](https://github.com/fantuznet/SDR-revival/issues/177)).
  Fox hunt plots measured levels by cell for a matching receiver,
  frequency and bandwidth. Sender-return alerts use `back_after`.

### Remaining field work

- The fox hunt takes [bearings from a direction finder](tracks.md#bearings-from-a-direction-finder)
  ([#288](https://github.com/fantuznet/SDR-revival/issues/288)). No real unit
  has been tried yet.
- Verify [clock inputs](clock-reference.md#checking-a-receiver-on-debian),
  native sample rates and [antenna power](bias-tee.md) on a physical
  [Airspy R2](https://github.com/fantuznet/SDR-revival/issues/10) and
  [HackRF One with PortaPack](https://github.com/fantuznet/SDR-revival/issues/12).
  Record firmware, USB enumeration, source indicator and independent
  power measurements. Driver feedback alone cannot qualify hardware.

## v0.18.0 unattended operation

[Milestone](https://github.com/fantuznet/SDR-revival/milestone/4)

Start with [one supervised station](unattended-stations.md) on a host
without transmission enabled. Record the baseline, then test recovery
and resource limits before adding shared channels or a remote reader.

Since [v0.17.0](releases/v0.17.0.md), live readsb and dump1090 JSON
uses the service runtime directory when available. The store records
changed observations and periodic samples. In v0.18.0
[receiver supervision](https://github.com/fantuznet/SDR-revival/issues/175)
can watch the writer without copying aircraft history.

| Priority | Milestone | Acceptance check |
| --- | --- | --- |
| P1 | [Detect stalled receivers](station-health.md) | Stop a sample source, recover with a bounded retry budget, and leave an idle channel running. |
| P1 | [Private backups](https://github.com/fantuznet/SDR-revival/issues/176) | Request, verify and preview on a packaged host. Keep archives private and restore at the console. |
| P1 | [Station resource limits](station-limits.md) | Reject unsupported limits before opening the device. Prove cleanup on failure, restart and stop. |
| P2 | [Shared captures](shared-capture.md) | Route several channels through one capture and one exclusive radio lease. Test cancellation and aggregate limits. |
| P2 | [Receive-only edge streaming](edge-iq.md) | Keep tuning under the operator’s control and bound stream size, concurrent readers and stalled transfers. |

For a package upgrade, preserve the existing station file and run the
existing stations first. Enable the [private socket](security.md#dashboard-backups)
separately. Run a backup, check the result and verify that an interrupted
write leaves the previous snapshot usable. Use a disposable installation
for any restore test.

### Parallel qualification and later work

- **Receiver reliability first.** Use the hardware milestone above for
  the six bring-up records and bias measurements. An Airspy that does not
  appear on USB while its external clock is off is a matter of its own, not one of
  gaps in the stream.
- **Navigation.** Trusted HTTPS is available. The mobile location check
  still needs a real phone, and automatic bearings a real direction finder.
- **OpenWebRX+.** Installer runs and unchanged device lists avoid
  unnecessary restarts. Removing a device goes live through an OpenWebRX+
  login; adding one still restarts, but waits for listeners to leave
  (up to 10 minutes). Revisit live additions when an upstream interface
  supports them.
- **Several boxes.** The [Fleet page](fleet.md) shows the PC and its nodes
  together, and the traffic map what the others hear. Two real PCs have used it;
  it still needs a check with [real Pis](https://github.com/fantuznet/SDR-revival/issues/349);
  a node [without a VPN](fleet.md#without-a-vpn-a-box-that-calls) can be looked
  at, which has not run across a real router yet.
- **Transmit safety.** Conducted band-edge measurements take priority over
  more automation. The [country tables](countries.md) say what is allowed;
  measured emissions are a separate requirement.

Future proposals in [Ideas from the community](ideas.md) need explicit
resource limits and a simulated or recorded test case.
