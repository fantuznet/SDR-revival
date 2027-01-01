# Changelog

<!-- Each release has its own Added / Changed / Fixed headings. -->
<!-- markdownlint-configure-file { "MD024": { "siblings_only": true } } -->

All notable changes to the SDR box are listed here, newest first. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html); a release is
the Git tag `vX.Y.Z`, matching the version in `sdrbox/pyproject.toml`. How to
cut one: [docs/releasing.md](docs/releasing.md).

## [Unreleased]

### Added

- [Airspy R2 stock baseline kit](docs/airspy-r2-stock-baseline.md) for Debian. Review saved
  bench reports with `--review-r2-stock` and rehearse both standard rates without opening a radio.
- The callsign log knows Swiss call signs for data on CB radio (`HE`, a letter and three digits). It
  lists them with their country and the tag **CB data**, where they were hidden among APRS objects.
  The CSV has a new last column `service`. Where an amateur call sign is asked for, such a sign is
  refused with the reason. [cb-radio.md](docs/cb-radio.md#where-such-a-call-sign-may-be-used) says
  where it may be used and describes a range test. Tested on made-up packets only.

### Changed

- A HackRF starts at LNA 40, VGA 28 with its amplifier off, and at VGA 16 on the FM band: in `sdrdsp`,
  OpenWebRX+, rtl_433, AIS-catcher, `sdr-record`, surveys and noise checks. On a real one it heard signals that
  are 4 dB (100 MHz) to 10 dB (433 and 868 MHz) weaker than at the 48 dB of the surveys before. A gain as one
  number goes to the LNA first and never switches the amplifier on, and 102 is the most. Near a strong transmitter
  take less, for example `--gain 48`. Noise results of a HackRF from before do not compare with new ones
  ([gain.md](docs/gain.md#a-hackrfs-gain), [#645](https://github.com/fantuznet/SDR-revival/issues/645)).

### Fixed

- Aircraft on a HackRF: readsb threw away half of the signal, because the HackRF's library hands over larger blocks
  than it expects. sdrbox now tells it the right size. On a real HackRF One no sample was dropped any more in two
  runs of 80 seconds, where half of them were before
  ([#652](https://github.com/fantuznet/SDR-revival/issues/652)).
- A HackRF's receive amplifier is off when the gain stages say `AMP=0`, also with an overall gain of
  52 dB or more, and on when they say so at a lower one. It stayed on before, and for the next
  programs too. On a HackRF with a broken amplifier that cost about 30 dB, measured on a real one
  with the old and the new code
  ([#646](https://github.com/fantuznet/SDR-revival/issues/646)).
- **People** on the System page: a press on a button while another change was on its way to the box was ignored without a
  word, so somebody could stay switched on. It now waits for its turn. Found by a browser test on a slow computer.
- Release notes: the heading of a callout, such as `[!IMPORTANT]`, stays on its own line, or GitHub shows it as text.

## [0.31.0] - 2027-01-01

[SDR box v0.31.0](docs/releases/v0.31.0.md) repairs eight faults that a night with a real RTL-SDR, Airspy R2
and HackRF One showed, among them passes of the ISS with a readable picture that were called empty. **A HackRF
with `allow_amp: true` now really sends with its amplifier, about 9 dB more than before.**
It adds logins for people who share a box, five new views and updates with `apt upgrade`. These
have run with simulated radios only.

### Added

- [bladeRF Classic receive qualification](tools/bladerf/README.md) checks USB continuity
  and compares a carrier before and after manual selection of the J71 reference.
  The report separates selected mode from measured frequency error. Tests use
  a simulated radio. Physical checks remain open in
  [#11](https://github.com/fantuznet/SDR-revival/issues/11).
- CB radio at 27 MHz in more places: quick starts for channel 9 and for packet radio on channel 24,
  a band in the noise check, and for Switzerland the OpenWebRX+ profile `cb-data` with the packet
  decoder on. [cb-radio.md](docs/cb-radio.md) says which radio and antenna it takes and what Swiss
  rules say about data on CB. Receiving only, tested on made-up packets
  ([#632](https://github.com/fantuznet/SDR-revival/issues/632),
  [#633](https://github.com/fantuznet/SDR-revival/issues/633)).
- Band occupancy: a radio can now watch a whole band for days (`sdrdsp occupancy`, panel on the
  Spectrum & RF page). A heat map shows which channels are in use at which hours, with the busiest
  in a table, and hours when nobody listened are hatched. Tested on made-up signals only
  ([band-occupancy.md](docs/band-occupancy.md)).
- Radio history on the System page: for each radio what it did, lost samples, USB errors, restarts,
  absences and clock error over the last day, 7, 30 or 90 days on one time axis. It is kept in
  `radiohistory.db` beside the messages and is part of the backup
  ([monitoring.md](docs/monitoring.md#radio-history)).
- Side by side: two free radios on one band at once, in dB over their own noise, with the signals
  that each hears better and how much of that comes from the antenna. Tried with simulated radios
  only ([side-by-side.md](docs/side-by-side.md)).
- Every visit of a sender: **Tracks** can search the whole message log, and shows on which days and
  at which hours an aircraft, ship, callsign or sensor was heard, how long it stayed and how strong
  it was. Tyre sensors are left out ([tracks.md](docs/tracks.md#every-visit-of-a-sender)).
- A wall view for a spare screen, `/kiosk?mode=wall`: map, radios, problems and newest decodes at
  once, with nothing to press. It opens no radio ([kiosk.md](docs/kiosk.md#wall-view)).
- A [signed apt repository](docs/apt-repository.md) with the packages of the last five releases, on the
  project's website: Debian and Ubuntu boxes get new versions with `apt upgrade`. The Raspberry Pi
  and live images have it on, other boxes turn it on with two files.
- Drawings for a [helix antenna in three levels](docs/helix-antenna.md), from a drain pipe with a tin
  lid to one for outdoors, with templates in real size, three wires and three cables to compare, and
  the same design at other frequencies. Simulated, not built yet.
- A [holder for that antenna from a 3D printer](docs/helix-holder/README.md): print files for 9 to 11
  turns and wire of 1.8, 2.5 and 3 mm, with a drill template and the steps. The website's front
  page and the README show it. Checked on the computer, not printed yet: what is still to be tried is on
  the list of [field tests](docs/field-tests.md).
- **Logins and roles for people who share a box** ([accounts.md](docs/accounts.md)):
  viewer, operator and admin, with a People panel on the System page and
  `sudo sdrbox user`. Viewers do not get pager texts and recorded calls.
  Transmitting is a right of one person, given on the box with their callsign,
  and the audit log names them. A box without accounts works as before. With
  the first account the shared token no longer transmits; it still opens
  everything else. Tested with simulated radios only.
- The antenna survey and the band chapters of the 3D reception map count the FT8 and WSPR spots of
  OpenWebRX+ from the message log, also without a log file. A spot in both counts once.
- *Nearby repeaters* on the Ham radio page also lists the repeaters that OpenStreetMap knows, from
  each area fetched in RF Map, and RF Map imports the CSV that you download from ukrepeater.net
  ([ham-info.md](docs/ham-info.md#nearby-repeaters)). The import was tried on made-up files only.
- An empty pass of a Meteor-M or MetOp satellite names the second frequency on which it sends at times.

### Changed

- In the [Airspy R2 firmware lab](firmware/airspy-r2/README.md),
  the M4 batches raw and packed
  ADC copies. Startup checks I²C replies and the selected clock input
  and PLLs. The 32 KiB simulation exercises pauses during capture,
  ordered draining and restart with fresh host and receiver confirmations.
  It also checks that isolated copy faults leave the next block intact.
  The [reload tests](firmware/airspy-r2/NO_FLASH.md#unloading-a-stopped-or-inconsistent-guest)
  cover interrupted loads, retained samples and conflicting recovery
  evidence. An [upstream comparison](docs/airspy-r2-upstream.md) checks
  the newer clock plans and tuner arithmetic against the published R2 release.
- The [Airspy R2 RAM tests](firmware/airspy-r2/NO_FLASH.md) now start from
  empty image banks, isolate simulated DMA descriptors from the USB bank
  and require fresh independent checks after losing the recovery observer.
  A simulated clock stall allows at most one fallback attempt. No device
  loader or physical watchdog is enabled.
- [Security and release integrity](docs/release-integrity.md): how to verify a download, what
  is signed on each platform, which checks run and which are missing. Linked from the README.
- The unlisted sample rates of the Airspy R2 were tried on a radio: 6 and 4.096 MS/s are
  exact, but the radio adds lines of its own, most of them at 4.096 MS/s
  ([docs/airspy-families.md](docs/airspy-families.md#rates-that-the-r2-does-not-list), #586).

### Fixed

- The HackRF's transmit amplifier never came on, although the TX page and `--allow-amp` said so: its
  driver ignores the setting until the radio sends. On a real HackRF One it now adds about 9 dB
  (#637).
- A live spectrum or the Point page kept its radio after the page was closed, for as long as the radio
  delivered: no station and no transmission could start on it. The box now notices within a second
  that nobody watches (#631).
- The radio self-test (`radio-check`) no longer blames a healthy HackRF or RTL-SDR for a poor image
  rejection when the carrier is too weak for an 8-bit converter. It says `unknown` and asks for more
  gain (#313).
- The pictures of the ISS go on until 8 January 2027, 16:30 UTC, as ARISS now says. The list
  of satellites ended them two days early (#604).
- `sdrdsp doppler` looks at 400 kHz of a recording instead of 150, so the two transmitters of
  the ISS get their curve. It needs less memory than before (#627).
- A pass of the ISS with readable pictures was called "empty". The recording was too narrow
  for its two transmitters, and the edge of its filter counted as a signal and moved the
  decoder 6 kHz away. The box now records 500 kHz instead of 400, and `sdrdsp downlink`
  follows the shape of the noise, so it also reads recordings made before (#626).
- `sdrdsp rx` and `sdrdsp iq` on a HackRF, a bladeRF or an SDRplay tune beside the channel when
  no `--center` is given. They tuned exactly to it, where these radios have a constant of
  their own, and a strong FM station was only hiss. The detectors of the radio menu that wait
  for a signal on 145.5, 433.5 and 121.5 MHz used the same way (#625).
- `sdrbox schedule list` shows the satellite passes that the box records. It rated them by
  height alone, and left out the passes chosen by hand. Of two passes that promise the same,
  the box takes the higher one, not the later one (#621).
- The satellite passes in the plan are the same for every number of hours one asks for. With
  12 hours, as in the radio planner, or 48, other passes were announced than the box
  records (#624).
- `02-check-devices.sh rtlsdr` and the daily health check no longer call every RTL-SDR faulty
  for the few bytes that `rtl_test` reports as lost at each start. A loss later still
  fails (#620). `00-host-report.sh` counts the USB 2 controllers of Intel computers.
- The Spectrum & RF page sometimes opened with a panel that listed no radios. Two panels ask for the
  radios and recordings together, and the second one got an error (500) while the first was looking through the
  recordings. It now gets the radios and the last list of recordings.
- Closing the dashboard ends a space weather question of the Ham page that
  still waits for its answer. Before, closing took 5 seconds longer and the
  question could run on for up to 150 seconds.
- The packages give the same installed size wherever they are built. It used to depend on the file
  system, and apt would have replaced a package built on the box with the released one of the same version.
- Dashboard, with the older web packages that Debian and Ubuntu ship: a request for very many
  parts of a file no longer keeps it busy (CVE-2025-62727), the login check reads the same path as
  the router (CVE-2026-48710), and on Windows a file name can't make it connect to another
  computer (CVE-2026-48818). [What was looked at](docs/security-review.md#code-scanning-alerts).
- Dependabot also watches the Python package of the Airspy R2 firmware tests, and proposes a new
  version only once it is a week old. Security updates don't wait.
- The Airspy R2 simulator stops on descriptor damage during capture,
  rejects contradictory recovery evidence and prevents repeated automatic
  restarts. The [offline trace report](firmware/airspy-r2/QUALIFICATION.md#read-the-clock-report)
  distinguishes startup faults and loss of the selected internal clock.
- Keep the Doppler curve and frequencies in pass details when the orbital
  elements give a satellite a different name, such as ISS (ZARYA) for ISS.
- Keep the satellite planner and network history charts within their
  columns when the Decoders page shrinks to a phone viewport.
- A press on a page tab counts when the row of tabs changes its size at that moment. It could move
  the tab away from under the finger or pointer, so that no page opened.
- A program whose radio driver does not come back on closing ends itself after a minute, says where it
  stood, and so frees the radio. One run on Windows had kept its radio until it was ended by hand.
- `pip install` brings the list of weather satellites at 1.7 GHz, which was missing in the package.
- The note about HF beacons that are off the air ends by itself half a year after it was read.
- An import of a repeater list leaves out a row without a position and says so. One such row used to
  refuse the whole file.
- Docs: the list of guides names all of them. What real radios showed for satellites and
  DMR is up to date, and Vulkan is no longer described as working on real graphics cards.

## [0.30.0] - 2026-12-31

[SDR box v0.30.0](docs/releases/v0.30.0.md) tells Home Assistant what the box hears, takes the
decodes of OpenWebRX+ into its message log, reports on each day or week, records the weather
satellites at 1.7 GHz, and has programs for a weather sensor and a signal generator of your own.
All of it has run with simulated radios and made-up signals only.

### Added

- Home Assistant and other programs that speak MQTT: with an `mqtt:` section in the stations file,
  wireless sensors, stations, radios and problems appear in Home Assistant by themselves. The box
  only tells, nothing there can start or change it ([home-assistant.md](docs/home-assistant.md)).
- What OpenWebRX+ decodes comes into the message log, the Map and the callsign log: FT8, WSPR and
  other digital modes (new kind `ham`), APRS, ships, aircraft, ACARS, balloons and sensors
  ([home-assistant.md](docs/home-assistant.md#decodes-from-openwebrx-into-the-message-log)).
- The station report: a day, a week or 30 days on one card of the Overview, as `sdrbox report`, and
  with a `report:` section as a message every day or week. It has what each station heard compared
  with the time before, new senders, the farthest one, what broke and came back, when the box did
  not run, satellite passes and the range of each sensor ([station-report.md](docs/station-report.md)).
- An own weather sensor at 868 MHz: a program for a Feather RP2040 RFM69 with a BME280, whose
  readings appear in the Sensors panel. Not tried on a real board yet
  ([weather-868](firmware/weather-868/README.md)).
- `sdrbox siggen`: a Si5351A clock generator on a USB adapter as test signal for the receivers, by
  cable and attenuator. It says whether a radio hears it and how far its clock is off, and measures
  its own crystal against a radio on the GPS clock. Not tried on a real board yet
  ([signal-generator.md](docs/signal-generator.md)).
- [Community firmware for the Airspy R2](docs/airspy-community-firmware.md): what two others
  built, what their measurements say about lost samples, and why SDR box does not install it.
  The Airspy guide names [three rates](docs/airspy-families.md#rates-that-the-r2-does-not-list)
  that the R2 has and does not list. Read in the source, not tried on a radio (#583 to #586).
- More weather satellites: the box records MetOp-B and C, Meteor-M on 1700 MHz, Elektro-L3 and the
  Arctic Weather Satellite and decodes them with SatDump. **Weather satellites** on the Decoders page and
  `sdrbox weathersats` say what each one sends today, which antenna and radio it takes and when it comes.
  NOAA-15, 18 and 19 and Meteosat are explained there too: they no longer send to home stations. Tried
  with made-up signals only (`sdrbox weathersats test`), not on a real satellite
  (#594, #595, [weather-satellites.md](docs/weather-satellites.md)).
- How to [build the antennas](docs/weather-satellites.md#build-one-for-17-ghz) for them: a V-dipole for
  137 MHz, a long helix that is held in the hand, and a helix feed for a TV dish, with
  `sdrbox weathersats dish CM` for its numbers.
- Schedules can wait for a choice (`passes: chosen`, for an antenna turned by hand), record a satellite
  that stands still by its timetable (`services:`), and delete a large recording once its frames are
  kept (`decode: {keep: frames}`).
- The Point page aims a [dish](docs/pointing.md#a-dish): the ring of its beam, how much higher it looks
  than its face, and a meter that reads along while a station records.
- `sdrbox satpictures decode` makes pictures from the sound of old NOAA passes (`.wav`).

### Changed

- A recording at 1.7 GHz goes to SatDump as it is, without cutting a channel out first. The width that
  is cut out elsewhere follows the satellite's signal instead of always being 120 kHz.
- A schedule that names a satellite that was switched off says so in the log.
- The udev rules let the group plugdev use a MCP2221A USB to I2C adapter, for `sdrbox siggen`.

### Fixed

- A link to a satellite opens on the Point page at once. It used to wait until the box had read its
  whole reception, which can take long on a slow computer.
- `THIRD-PARTY.txt` in the Windows zip and setup program also lists what the decoders bring
  along, with its licence text: OpenSSL, libusb, soxr and others beside AIS-catcher and rtl_433,
  Mongoose and the tar1090 page in dump1090. A build with a DLL that nobody has named fails (#581).
- The Windows zip says what goes online by itself, as the setup program does. [What the box asks
  online](docs/privacy.md) now also names the map pages of AIS-catcher and tar1090 (#581).

## [0.29.0] - 2026-12-30

[SDR box v0.29.0](docs/releases/v0.29.0.md) keeps an unattended station running
through damaged files, full disks and clock jumps, adds the Airspy HF+, SDRplay
RSP, RTL-SDR Blog V4 and HackRF Pro, plays clear calls on Windows and has one switch
for everything the box asks online. The new receivers and most of the rest have run on
simulated radios only.

### Added

- A station that moves (car, boat, camper) takes its place from a GPS receiver all the time:
  tick **This station moves** on the GPS panel. The map, distances, satellite passes and the
  aircraft decoder follow, the reception map and surveys pause under way, and no track is
  kept (#427, [gps.md](docs/gps.md#a-station-that-moves)).
- More free test signals for an antenna: the experiment `known-senders` finds the VOR of airports,
  DAB+ transmitters by their own code, amateur beacons and FM repeaters, the short-wave beacons of the
  NCDXF, time senders, and Orbcomm, Iridium and Inmarsat satellites. The 3D reception map says
  which of them should have been heard, and the antenna survey takes turns with them. Not
  tried on a radio yet (#521, #577, [inventions.md](docs/inventions.md#known-senders)).
- Several passes of a satellite tell more: `sdrbox satpictures orbit NAME` corrects a poor
  orbit, the Decoders page shows the frequency over the weeks in the sun and in the shadow,
  a steady signal says how fast its satellite turns, Meteor-M passes check the radio's clock,
  and unknown signals are compared with the last 30 days' launches
  (#455, [amateur-satellites.md](docs/amateur-satellites.md#the-doppler-shift)).
- Recorded clear calls can be heard on Windows: `sdrdsp calls codecs dmr` and `tetra` build
  the voice decoders there, from the same sources and after the same notes as on Linux. The
  same call has the same samples on both (#466, [clear-traffic.md](docs/clear-traffic.md#sound)).
- `alerts: heartbeat:` sends [a sign of life](docs/maintenance.md#when-the-whole-box-falls-silent)
  to healthchecks.io, Uptime Kuma or the like after every health check, so that somebody
  hears when the whole box is dead (#567).
- The health panel warns when a running station decodes [nothing for an
  hour](docs/station-health.md#stations-without-an-indicator) that used to be busy every
  day, and `sdrbox setup` watches new ADS-B stations with `stall_timeout` (#568).
- Boxes can [find each other on one network](docs/fleet.md#find-boxes-on-this-network)
  (`sdrbox fleet announce on`, off by default, and `sdrbox fleet nearby`). A paired box
  with a new address is found again by its fingerprint (#478).
- A box behind a router can
  [call the main box](docs/fleet.md#without-a-vpn-a-box-that-calls) instead of being asked,
  without a VPN and for looking only (`sdrbox fleet invite`, `sdrbox fleet call`) (#351).
- [What goes online](docs/privacy.md): one page and one panel (System) list every public
  service that the box asks by itself, and one switch stops them all (`sdrbox online off`).
  The Windows setup program shows the list and offers the switch. The weather service
  now learns the place of the box to about 1 km instead of 100 m (#562).
- The box can [ask once a day for a new version](docs/privacy.md#a-new-version), off by
  default. The Fleet page then names the boxes with an older one (#351).
- A schedule whose radio is taken can go to [another free radio or record a shorter
  time](docs/radio-plan.md#another-radio-or-a-shorter-run) (`station:` as a list,
  `at_least:`). A station that lent its radio no longer comes back for a moment between
  two runs. The Fleet page shows
  [what all boxes have planned](docs/fleet.md#planned-on-all-boxes) (#452).
- [Optional ADS-B interference suppression](docs/adsb.md) for the
  standalone decoder, with a synthetic comparison and CPU costs.
- [Optional schedule conflict alerts](docs/maintenance.md) for the next
  15 minutes and a [station offset warning](docs/gps.md) for fresh GPS fixes.
- [Airspy R2 lab 0.1.0-alpha.2](firmware/airspy-r2/README.md) separates
  USB staging from ADC capture and tests startup, delayed reads, clock
  selection and interrupted recovery on simulated hardware. The CLI
  explains why lab firmware is ineligible for stock maintenance. The
  source archive contains no installable image. Preflight tests now execute
  linked ARM routines, simulate USB scheduling and reconstruct interrupted
  maintenance sessions in memory. The [SRAM experiment](firmware/airspy-r2/NO_FLASH.md)
  compares 16, 32 and 48 KiB of staging in emulation only. The 32 KiB
  test interleaves both active cores after reset, checks a simulated receiver
  profile and follows repeated blocks through simulated DMA and USB interrupts.
  It tests swapped SRAM banks, faults while starting DMA, interruptions
  inside a USB callback and loss of the recovery observer. Recovery after
  observer loss requires the original stock baseline and fresh evidence.
  The emulator checks both processor images before startup, including
  interrupted loads that leave correct old bytes in SRAM. Linux tests
  also cover losing the process that records recovery attempts.
  The linked preview bounds startup waits for clocks, ADC, peer cores,
  USB and serial flash. It checks configuration integrity and bias latch
  ordering. The simulations reject delayed handoffs after observer loss,
  compare host buffering at 32 and 48 KiB staging and separate ADC copy
  deadline misses from USB congestion.
  The [offline trace guide](firmware/airspy-r2/QUALIFICATION.md)
  explains how to identify missing samples and stale clock evidence.
- Save the Airspy One sector and clock correction to disk with
  `sdrbox firmware backup airspy` without writing the receiver.
- [Compare saved receiver reports](docs/receiver-performance.md) offline
  with optional R2 and Leo Bodnar GPSDO checks. Document [Airspy clock
  inputs and a simulated HF+ pilot](docs/airspy-families.md).
- Plan converter paths for Airspy R2 and Mini, plus the published Ranger
  design targets, with separate checks for each antenna input.
- Two Airspys on one computer: `sdrbox board` and the periodic health check of
  a PC name radios that share one USB 2 link and stream more than it carries,
  with the ways out. `02-check-devices.sh airspy` tests every Airspy by its
  serial, a Mini at its own highest rate, and all at once with `--together`.
  Not yet tried on two real ones.
- [Airspy HF+ Dual Port and Discovery](docs/airspy-hf.md) from the USB
  permission to the decoders: live spectrum, APRS, ships, ACARS, airband,
  WSPR, satellite recordings, network watch, planner, setup, health check and
  OpenWebRX+. `sdrbox extras install airspy-hf` adds the driver where the
  distribution has none. Not yet tried on a real one.
- [SDRplay RSP](docs/sdrplay.md) in `sdrdsp` and the decoders, not only in
  OpenWebRX+: live spectrum, aircraft, sensors, APRS, ships, ACARS, pagers,
  recordings, network watch, inputs and bias tee.
  `sdrbox extras install sdrplay` builds the driver once you have installed
  SDRplay's own API service by hand. Not yet tried on a real one.
- An RTL-SDR Blog V4 reaches short wave from 500 kHz in `sdrdsp`, the spectrum
  view and the planner. A HackRF Pro reaches down to 100 kHz. Not yet tried
  on real ones.
- [More radio models](docs/more-radios.md): which receivers could come next
  and what each of them needs.

### Changed

- A new [README](README.md): it starts with what SDR box is and with real
  reception, shows charts of measurements, compares with similar programs and
  says how to take part. The badges stand in groups. The list of all guides is now
  [docs/README.md](docs/README.md), and what each package contains is in
  [Installation](docs/install.md#what-gets-installed).
- The [website](https://fantuznet.github.io/SDR-revival/) opens with the real
  coverage of an antenna, turning. **Real measurements** also shows a satellite
  picture and the box's own aircraft decoder beside dump1090x.
- The hardware report on GitHub offers more radios, Windows and the Raspberry Pi.

### Fixed

- The network watch names the parts of a band that it does not search, because
  no radio reaches them or because one radio would need more than 64 slices.
  Before, it left them out without a word (#565).
- `sdrdsp` says in a sentence that the computer of a lent radio does not answer.
  Before, it ended with a traceback.
- `options: {bitpack: true}` on an Airspy had no effect: the driver got `True`,
  and it takes `true`. It now reaches OpenWebRX+, `sdrdsp` and `airspy_adsb`.
- A second AIS-catcher, on another radio, stopped at once because the first
  had port 8100. It now runs without a ship map of its own, unless
  `map_port:` names one.
- The dashboard no longer shows an old state for a moment when one of its panels
  finishes loading just after an update came in.
- The long wave profile of OpenWebRX+ starts on 225 kHz (Polish Radio): the BBC left 198 kHz
  in June 2026. In Great Britain the 23 cm profile goes to 1325 MHz, like the licence (#373).
- The box's own aircraft decoder says how much of the signal is lost when a computer is too
  slow for it even without the weakest messages (#413).
- The Windows zip and setup program bring the licence texts of the decoders and
  libraries in them, and `THIRD-PARTY.txt` lists each with its version, licence and
  source. A build without one of the texts fails (#561).
- Read the message log of an installed box without `sudo`. `sdrbox messages`,
  `runs`, `calls`, `netwatch` and `survey analyse` ended in a traceback for a
  member of `plugdev`, because the log belongs to the user `sdr`. A file that
  cannot be read, or is no message log, now gives one sentence (#558).
- `sdrbox plan --at 08:00` stays at 8 o'clock when the clocks change before it.
  A duration or a time window that is far too long gives a sentence instead of
  a traceback, and so does a recording's name that the disk refuses.
- A clock that runs ahead no longer empties the network history, and hours it wrote in
  the future do not stop the history once it is set right (#569).
- The CSV export of 80,000 messages takes 1 s instead of 24 s. Each line went through the
  web server by itself (#570).
- The 3D map answers clicks while it plays a day on a slow computer. Between two pictures it
  now rests as long as the last one took to draw (#548).
- Keep the station running when its [message log is
  damaged](docs/troubleshooting.md#a-damaged-message-log), deleted or cannot
  be opened. A damaged database is set aside and a new one started; before,
  the service did not start at all. Decodes wait in memory while the disk is
  full. A clock that jumps ahead no longer empties the log.
- Start with [the last stations file that
  worked](docs/maintenance.md#a-damaged-stations-file) when the present one is
  damaged, empty or has a mistake. Transmitting and editing are off then.
- Go on [when one part of the box
  fails](docs/maintenance.md#when-something-breaks): a mistake in one section,
  an error in a background loop, a health check that hangs or a driver that
  crashes no longer stops the dashboard, the alerts or the other stations.
- Keep [alerts](docs/maintenance.md#alerts) that could not be sent and send
  them once the network is back. They were lost before, "resolved" for good.
- End a transmission when its checks fail, for example on a disk that cannot
  be read. The watchdog itself ended before, and only the planned length
  of the transmission was left as a limit.
- Move the waits of recovery, rules, reminders and power cycles along when
  the clock is set. Set back by a day, a station waited a day longer.
- Start a station again when its program could not start for lack of memory
  or file handles. It was given up as "not installed".
- Write settings to the disk before they replace the old ones, and say so when
  the dashboard cannot save a switch, a booking or a station.
- Make a login token anew when a power cut left only zeros in its file.
  Keep a sound TLS pair whose marker file is damaged.
- Update references for RF mapping, aircraft messages, satellite tracking
  and radio networks. Clarify local dashboard access and CodeQL coverage.
- Keep scheduled satellite recovery pending when another process briefly
  blocks access. Bound tag downloads and retain unit failures from Live and
  Pi boot tests.
- Refresh replaced scripts even when their size and modification time match.
  Defer table updates on resize, preserve a manual position after a late
  phone fix and distinguish ADS-C reports from direct reception.
- Reject stale or contradictory clock evidence, invalid amplifier readings,
  bladeRF calibration errors and incomplete multi-receiver captures.
  Use the RTL tuner gain ladder in the standalone search.
- Require the full sample window before `sdrdsp listen` reports a free channel.
  Use a shared simulated clock to test unreported losses on busy CI workers.
- Require a recent internal-clock measurement from the same receiver for
  `sdrbox firmware calibrate airspy --from-log`. Older logs remain readable.
- Distinguish an external signal from the selected clock source. Compare
  carrier error against the 0.2 ppm limit before rounding for display.
  Give recovery guidance if Airspy programming is interrupted.
- Back up and verify the entire Airspy One firmware sector. Require the
  same board and serial for restore. Check that R0/R2 programming uses
  the internal crystal without a CLKIN signal. Refuse incomplete calibration reads
  and ambiguous USB identities. Explain the shared LPC recovery ID.
- Read current and legacy Airspy HF+ reports. Identify Dual Port, Discovery
  and Ranger by part ID and show firmware guidance without writing a device.
- Require a reported serial for serial-pinned receivers. Keep older entries
  for review if only a label or device ID matches. Recognise the single-tuner
  mode of an idle RSPduo when its driver lists multiple modes.

## [0.28.0] - 2026-12-28

[SDR box v0.28.0](docs/releases/v0.28.0.md) compares direction finding
setups before a trial and helps operators trace a missing observation
from the receiver through recording and decoding.

### Added

- **Ham radio → HF listening** offers dial presets, sideband and converter
  calculations, dipole lengths, RF Map links and propagation estimates.
- **Receiver diagnostics → Guided setup** asks about reference clocks and
  converter hardware without changing the equipment.
- Full Linux setup offers manual OpenWebRX+ profiles for newly identified
  RTL-SDR Blog V4, Airspy HF+ and SDRplay RSP receivers with unique serials.
- **Spectrum & RF → Direction finding** and `sdrdsp bearing configure`
  compare up to 16 frequencies for switched, paired and array trials.
  Operators can override the suggested method, signal and antenna.
- **Overview → Receiver diagnostics** shows a snapshot of the station,
  receiver, USB monitor, cached clock readings and stream counters.
- **Decoders → Satellite pictures** explains skipped or interrupted
  observations and separates capture, signal and decoder outcomes.
- Antenna surveys retain optional receive path details. Converter planning
  checks bandwidth and oscillator error against the Airspy HF+ Discovery
  and individual SDRplay RSPdx-R2 inputs.
- The ADS-B receiver panel suggests checking gain when a 1090 MHz
  RTL-SDR reports high local noise through readsb or dump1090-fa.

### Fixed

- Turning live traffic off cancels pending map requests. The Fresnel zone
  outline meets the far antenna even at distances affected by rounding.
- A full decoder queue preserves enqueued retries. An unavailable local
  aircraft feed no longer counts as missed aircraft in online comparisons.
- Band noise advice excludes clipped readings and compares matching gain
  stages, FFT sizes and receive paths.
- TDOA nodes reject invalid clock readings and keep local command errors
  out of remote replies. Windows retries brief sharing conflicts when
  rotating the direction finding log.
- Automatic OpenStreetMap attribution matches the tile host.
- LIVE boot checks reject conflicting results. Pi checks preserve failed
  unit names and reject incomplete unit lists.

### Changed

- **Overview** shows matched receivers by default. **Show unavailable**
  reveals missing radios, ambiguous matches and unverified serials.
- The digital traffic map distinguishes repeat checks by the same receiver
  from other scans of a previously heard channel.
- Browser diagnostics identify resize callbacks from the failing frame.
  The tests use Hypothesis 6.179.0 and Playwright 1.66.1.
- CodeQL scans Actions workflows. Dependency review includes newly
  introduced low-severity vulnerabilities.

## [0.27.0] - 2026-12-28

[SDR box v0.27.0](docs/releases/v0.27.0.md) brings together antenna surveys,
offline direction finding and more reliable monitoring across the fleet.

### Added

- Compare signal counts in saved antenna surveys by receiver and band with
  `sdrbox survey bands`. Check fixed gain and clipping before interpreting
  a change in antenna performance (#472).
- Plan the receive dial frequency, inversion and oscillator error with
  [sdrdsp converter](docs/rf-frontend.md#plan-a-receive-frequency-offline).
  See [operator reports and equipment priorities](docs/operator-needs.md).
- Supply local USP profiles to gr-satellites for RS40S, RS18S and RS90S.
  Report the burst interval independently of decoded packets (#447).
- Show aircraft positions reported over ADS-C in Map and place searches.
  Backfill old messages without treating reports as direct reception (#507).
- [Bearing trials](docs/bearing.md) with `sdrdsp bearing`. Check
  antenna spacing, measure a reference before and after a test tone on two
  channels or compare readings taken with one receiver and an antenna switch.
  Repeat on a triangle at different sample rates, keep free-running receivers
  separate and compare possible directions with saved terrain data.
- **Every band in one list.** A new chapter of the 3D reception map puts together all that the
  antenna receives, each band and radio apart: aircraft, ships, APRS, ACARS, weather balloons,
  sensors, GPS and weather satellites, FM transmitters, DMR and TETRA repeaters, networks without a
  published place, WSPR and FT8. Each has a small compass with what was heard and, where that can be
  known, what was missed, with the time listened and the gain. Sentences across the bands tell a
  weak antenna from a wall beside it, and steady senders tell how many dB a change of the antenna
  brought. Also as `sdrbox reception --bands`
  ([docs](docs/reception-3d.md#every-band)).
- **Antenna survey: every source in turn.** One radio goes round aircraft, GPS, repeaters,
  networks, FM transmitters, APRS, ships, ACARS and balloons in about a quarter of an hour, and the
  result says band by band what the antenna does. Polycom and other TETRAPOL networks take part only when
  ticked, with a count and a level
  ([docs](docs/antenna-survey.md#every-source-in-turn)). Both were checked on made-up
  radios only ([#520](https://github.com/fantuznet/SDR-revival/issues/520)).

### Fixed

- Resume decoding of interrupted scheduled passes after the satellite sets.
  Verify the schedule and recording identity before recovery (#492).
- Check repeated frame patterns across pauses in `sync-id` and leave
  conflicting readings unnamed (#495).
- Skip unsupported tuning centres between 31 and 64 MHz in Airspy HF+
  OpenWebRX+ profiles, including after converter offsets.
- Check the WebGL playback frame before browser compositing clears it (#496).
- Keep keyboard focus on the same aircraft or sender during a live Map refresh.
- Revalidate dashboard files after upgrades, defer navigation layout changes
  to the next frame and explain how to enable phone location (#509, #457, #112).
- Retry brief Windows file locks. Preserve Guide progress and clock readings
  when a file stays unreadable (#436).
- Refuse TDOA recordings with declared losses or a sustained jump in delay
  (#391). Reject two-antenna position plans and flag timing limits (#334).
- Bound Git transfers during installation and checks, and report retries (#525).
- Show failed units from the same snapshot that failed a Live boot (#482) and
  report files left behind after an unsuccessful Windows uninstall (#400).
- Exclude RTL-SDR clock harmonics when scoring carriers for automatic gain.
  Check the last small gain steps against observed signal and noise growth (#522).
- Fox hunts refuse a map fix from repeated bearings at the same site or from
  different tuned channels in one hunt.
- **The GPS sky view no longer reports a wall in the north that is not there.** In Europe the
  GPS satellites in the north stand low or nearly overhead, and every antenna hears low ones worse. In a
  calculated day of satellite positions an antenna in the open was told that its view to the
  north is blocked. Now a direction is compared with what the others hear at the same height.

## [0.26.0] - 2026-12-27

[SDR box v0.26.0](docs/releases/v0.26.0.md) adds timed DMR and TETRA recordings,
a channel preview and recorder load reports. It includes the fixes listed under 0.25.2.

### Added

- Send a frequency from either monitor to **Clear calls**. Check the plan without
  taking a radio, set a sample rate or gain, limit the run and make audio later.
- See processing speed, CPU time, queue use, dropped signal and receiver overflows.
- Compare the [decoder reference tests](docs/clear-traffic.md#reference-decoder-checks)
  against DSDcc, dsd-fme, osmo-tetra and TETRAPOL-kit.
- Check the root `VERSION` and both program versions against the release tag.

### Fixed

- Stop and input errors finish the confirmed clear speech already received.
  The last overlap is drained and gaps no longer move earlier calls (#511, #512).
- Use the connected Airspy's native rate. Reject invalid settings before taking a
  receiver, including a frequency entered twice (#513, #517).
- Timed stations pass their duration and audio choice to the recorder and finish
  without restarting (#515).
- Read SigMF recordings in bounded blocks, choose a later time window and report
  the exact interval covered and the original capture clock (#516).
- Keep a scheduled satellite pass from interrupting the simulated Airspy checkup
  while building the dashboard demo and running the browser tests.

## [0.25.2] - 2026-12-27

[SDR box v0.25.2](docs/releases/v0.25.2.md) repairs what the first day with 0.25.1 showed. The
gain search no longer stops far too low, the station watch and the Map say only what was heard,
and the Map over 24 hours is fast again. Recordings of clear calls are deleted in time, and on
a slow box the Transmit page and the login no longer ignore you.

### Changed

- The guide for clear calls describes the
  [exception for skilled, licensed operators](docs/clear-traffic.md#the-exception-for-skilled-licensed-operators):
  what they can identify and save beyond the amateur bands, who opens it, and that it is an
  exception in the program and not in the law.
- **Search by place: tried on a real message log.** The [README](sdrbox/README.md#search-by-place)
  has the figures of a box with 46,637 messages, and of the same log twenty times over. It also
  says which place `--near box` means: the position set in the dashboard comes before the one
  in the stations file ([#481](https://github.com/fantuznet/SDR-revival/issues/481)).

### Fixed

- **"Live now" in the 3D reception map no longer fades the picture when nothing is heard.** A
  click on it drew every reception of the period at a quarter of its strength, also when no
  aircraft was there to see instead, for example while another job had the radio. Now the points
  step back only behind traffic, and less than before, and the line below the picture says
  whether an aircraft receiver runs and when the last aircraft was heard. Aircraft stay for 5
  minutes after their last position instead of one, as a small ring with the time since, and their ways
  come back after a pause. Aircraft and their ways have a rim now, so they stand out from the
  covered space in the same blue ([#510](https://github.com/fantuznet/SDR-revival/issues/510),
  [docs/reception-3d.md](docs/reception-3d.md)).
- **Recordings of clear calls are deleted in time, also when nothing records any more.** Those of
  test mode are kept for 3 days, but only a running recorder deleted them. After the last test
  they stayed on the disk and in the list. Now the dashboard deletes them too, without an open
  page, and so does the list. A call past its time is no longer shown or played
  ([#499](https://github.com/fantuznet/SDR-revival/issues/499),
  [when they are deleted](docs/clear-traffic.md#when-they-are-deleted)).
- **A press on Arm is no longer ignored.** On a slow box the Transmit page could offer **Arm**
  again while it still took the old request back, after the form was changed. That press did
  nothing and said nothing. Nothing was sent
  ([#497](https://github.com/fantuznet/SDR-revival/issues/497)).
- **The login form no longer comes back right after the login.** A slow box can refuse what a
  page asked before the login only after it, and every page took that for the end of the new
  login ([#497](https://github.com/fantuznet/SDR-revival/issues/497)).
- **The touch kiosk and the TDOA panel ask for the street map once.** Until the first answer
  each redraw asked again, and on a slow box the questions piled up. A refusal is no longer
  kept as the answer: the next redraw asks again.
- **A slow upload no longer stops a release.** GitHub took 16 minutes for one file of 0.25.1, and
  the job had less than 3 minutes left. A job stopped there would have left half a file that no later run
  got past. Each file now has a time limit and three tries, and what a broken upload left is
  deleted from the private draft first ([#500](https://github.com/fantuznet/SDR-revival/issues/500),
  [docs/releasing.md](docs/releasing.md#what-a-release-contains)).
- **The station watch no longer says "resolved" for a station that is still silent.** It forgot
  a station two hours after it was last heard, and also when the radio left or the box was
  restarted, and the alert resolved. A quiet station now stays a problem until it is heard
  again ([#502](https://github.com/fantuznet/SDR-revival/issues/502),
  [what the states mean](docs/station-watch.md#what-a-stations-state-means)).
- **`sdrbox stationwatch add` reaches the dashboard.** Without `sudo` it wrote a list in the user's
  home that nothing reads, and with `sudo` a file that the dashboard could not read for up to an
  hour. It now changes the dashboard's list, or says that it needs `sudo`. A list that cannot be
  read is a warning in the panel and the health check, and the demo no longer writes its stations
  to it. Stations added without `sudo` before have to be added again. `sdrbox sensors` and
  `sdrbox callsigns` show the dashboard's names and notes for every user, too
  ([#503](https://github.com/fantuznet/SDR-revival/issues/503),
  [the command](docs/station-watch.md#from-the-command-line)).
- **The Map no longer says "heard now" for a digital station last heard 21 hours ago.** The layer
  of DMR and TETRA stations reached back 24 hours, whatever time was chosen, and called all of it
  "now". It follows **Time**, draws what was heard more than 10 minutes ago paler with "heard 21 h
  ago", says whether a radio has listened there since, and says when no network watch is running
  ([#504](https://github.com/fantuznet/SDR-revival/issues/504),
  [the layer](docs/traffic-map.md)).
- **The Map over 24 hours is fast again on a box with a network watch.** The watch stores thousands
  of looks a day, none of them with a place. The map read them all every 10 seconds (2.4 s on a
  real box), and over 7 days they took the room of the aircraft. It now reads only messages that
  have a place, from the index by place, and its line for a busy window counts only those. What a
  paired box hands over for the map does the same
  ([#505](https://github.com/fantuznet/SDR-revival/issues/505),
  [a busy window](docs/traffic-map.md#a-busy-window)).
- **The gain search no longer stops at a step that is smaller than the radio's table says.** On a
  real RTL-SDR it took one such step for compression and chose 8.7 dB in one band and 33.8 dB for
  aircraft, where 49.6 dB had shown 42 aircraft instead of 18. A step now counts as compression only
  if the signals do not grow on above it. Results that the old rule may have limited are measured
  again at the next start of a station; a pinned gain stays, so tune and pin such a band again.
  On the same stick the repaired search chose 49.6 dB in the first band, twice, and 44.5 and 49.6 dB
  for aircraft ([docs/gain.md](docs/gain.md#how-the-tuner-picks-a-step),
  [#501](https://github.com/fantuznet/SDR-revival/issues/501)).
- The dashboard's system data name the commit of a Windows download too.
- **Polycom, TETRA and DMR in the band menus.** The live spectrum and the noise check of the antenna
  survey offered no band of a digital network. Both now have a group **Digital networks**, with
  TETRAPOL (Polycom, INPT), TETRA and DMR.
- **Polycom is easier to find.** The dashboard named it only beside one box in a list of bands.
  The panels **Networks across radios** and **Station watch** now say "Polycom" too, and the
  **TETRA networks** panel and the guide say where it is read
  ([docs/tetrapol.md](docs/tetrapol.md#watch-it)).
- **A HackRF that tunes 850 Hz beside every frequency is put right without unplugging it.** A
  gain that a program sets in the moment after it starts the radio can spoil one setting of the
  mixer chip, and the radio kept that until it lost power. The DAB+ clock check now sees it,
  writes the setting again, measures once more and says so. The network watch writes it before
  each start ([#508](https://github.com/fantuznet/SDR-revival/issues/508)).
- A refused DAB+ clock check names the channel and what timing and carrier gave. When the clock is
  right and only the tuning is not, it says that instead of blaming the reception.

## [0.25.1] - 2026-12-27

[SDR box v0.25.1](docs/releases/v0.25.1.md) repairs what the first night with 0.25.0
and the open issues showed, most of all on the HackRF: no stations that do not exist,
a gain search that chooses the same setting each time, and a check for a broken
amplifier. It loses fewer messages and satellite passes and starts faster on Windows.
New are a search by place in the message log, a watch over chosen DMR, TETRA and
TETRAPOL stations, a test for the decoders and a map layer of the stations near you.

### Added

- **Search the message log by place.** The Message log panel, `sdrbox messages search --near
  46.5,7.0 --km 20` and the API find what was sent from around a point, by coordinates, a
  locator or `box`, over the whole log. A sender on the Map links to the messages from around it.
  A busy Map, with more than 25,000 decodes in its time window, now reads those in view instead
  of the newest ones everywhere ([README](sdrbox/README.md#search-by-place),
  [docs/traffic-map.md](docs/traffic-map.md#a-busy-window), [#479](https://github.com/fantuznet/SDR-revival/issues/479)):
  - an index of the places is made beside the decoders, also for the messages that are there
    already. A log of 1,000,000 messages (890 MB) needs about 5 minutes on a server
    processor and grows by 9 %. Nothing is lost when the box stops in between
  - in that log, a search within 5 km takes 0.04 s and one within 300 km 0.25 s

  Tried on made-up logs only, not yet on a Raspberry Pi: [#481](https://github.com/fantuznet/SDR-revival/issues/481).
- **A check for a broken HackRF amplifier.** **Check the amplifier** in **Gain & sensitivity**,
  or `sdrbox gain amp hackrf`, compares FM stations with the receive amplifier off and on. A
  good one makes them about 11 dB stronger, a broken one weaker, and the tuner then leaves it
  off ([#428](https://github.com/fantuznet/SDR-revival/issues/428)). It found the broken one of
  a real HackRF. A good one was only made up so far.
- **Networks across radios: also what a paired box heard.** When this box keeps the messages of
  another one, the panel has a choice of box: this one, another, or all together, with each
  network and each channel once and the name of the box before its radio. At the command line
  `sdrbox netwatch show --box attic` or `--all-boxes`. The radios are still planned from what
  this box heard ([docs/network-watch.md](docs/network-watch.md#what-another-box-heard),
  [#470](https://github.com/fantuznet/SDR-revival/issues/470)).
- **Station watch.** A short list of DMR, TETRA and TETRAPOL stations to keep an eye on, on the
  Decoders page and in `sdrbox stationwatch`. For each one it shows whether it is on the air,
  on which level, with how many errors and how busy, and when it was last heard, and it raises
  a health problem (so the box's alerts go out) when one that a radio is listening to goes quiet,
  clearing when it comes back. The network view now carries an error rate (the share of
  signalling that failed its check sum). See [docs/station-watch.md](docs/station-watch.md).
- **Decoder test.** Runs every digital reader — the system identifier and the DMR, TETRA and
  TETRAPOL readers — on one recording you already have, on the Decoders page and in
  `sdrbox decodertest`. Save a result as the expected one, and a later run flags any reader that
  decodes fewer channels or carriers, sees fewer networks, or drops its read share. The saved
  result keeps counts and shares only, never names or frequencies. The `sdrdsp` panel gains
  `tetrapol-scan` and `tetrapol-demo` to match `tetra-scan`/`tetra-demo`. See
  [docs/decoder-test.md](docs/decoder-test.md).
- **`sync-id` experiment.** Names a digital-voice mode from its frame sync pattern — P25, NXDN,
  dPMR, D-STAR, System Fusion (YSF), M17 and DMR — telling apart signals of the same modulation
  that the signal identifier lumps together. It looks for each mode's public sync word and checks
  that it comes back at the distance the mode's frames have, from 40 ms (M17) to 420 ms (D-STAR).
  A TETRA channel, whose time slots resemble M17's short word, gets no name. Reads only the sync
  word, never voice or data, so it works the same on encrypted traffic. Needs 1.5 seconds or more.
  It named two real DMR control channels, and a real DMR data channel while that was busy, and
  gave two real TETRA channels no name. A DMR voice call and the other six modes were tried on
  made-up signals only. `sdrdsp invent run sync-id`.
- **Digital decoders overview.** A summary panel at the top of the Decoders page: for each network
  system, how many networks are known and channels are heard now, which radios are on them and when
  one was last heard, plus how many watched stations are on the air or gone quiet. It reads the same
  views as the panels below (receive only) and links into each.
- **Digital stations on the map.** A new layer on the traffic map: the fixed DMR and TETRA stations a
  public repeater register places near the box, each coloured by how the box hears it now — heard
  (with level, read share and load), listened for but silent, or never listened to. A channel heard
  now that no register names is listed as "place unknown" rather than drawn at a guessed spot.
  Where several stations share a frequency, each says that it may be another one that is heard.
  The 380–400 MHz band is never placed or listed. Receive only, from public registers and the
  network watch; it places and classifies, decoding no voice, message or number (`/api/map/digital`).

### Changed

- **Stored results are read three times as fast.** The networks that another box heard in a
  week take a Windows laptop 5 s at the first look, and 0.1 s after that. TETRA, DMR and TETRAPOL
  no longer read the same results one after another, and the check for numbers and depths that
  a browser cannot take no longer costs ten times as much as reading itself
  ([#470](https://github.com/fantuznet/SDR-revival/issues/470)).
- **Commands start faster.** `sdrbox netwatch show` or `sdrbox --version` loads what that
  command needs, no longer the parts of all fifty commands: 0.1 s instead of 0.3 s on a PC
  with Linux. `sdrdsp` does the same, so a decoder or recording opens its radio sooner.
- **3D reception map: how to compare two gains or antennas by "Messages received".** Tried on a real
  antenna, 16 dB less gain lost more than half of the aircraft, but the share of all messages fell from
  23 to 20 % only, because what is never heard is not in it. The chapter and
  [docs/reception-3d.md](docs/reception-3d.md#how-many-of-the-messages-arrive) say now what to
  compare instead ([#473](https://github.com/fantuznet/SDR-revival/issues/473)).

### Fixed

- **A DMR channel is no longer taken for TETRAPOL.** Two of five stretches of a real DMR control
  channel were called a TETRAPOL traffic channel by `sdrdsp tetrapol scan` and the decoder test.
  Such a channel repeats the same 60 ms, and by chance one part of it can look like TETRAPOL. The
  reader now sees the repetition: none of those five stretches is taken for TETRAPOL any more,
  and of 440 made-up DMR channels none instead of 6 ([#489](https://github.com/fantuznet/SDR-revival/issues/489)).
- **Both parts of a satellite pass are decoded when the box restarts in the middle of it.** It
  went on recording by itself, but only the longer part became a pass. The other one stayed on
  the disk, and nothing said that it was there
  ([docs/satellite-pictures.md](docs/satellite-pictures.md#what-happens-after-a-pass),
  [#488](https://github.com/fantuznet/SDR-revival/issues/488)).
- **A panel that fills up late no longer pushes away what you read.** On the Decoders page
  "Networks across radios" grew by up to 2,000 pixels when its answer came. Each panel now keeps
  the height it had on your last visit until then. On the first visit it still grows. "Clear
  calls" shows the channels of a new recording also on a box where nothing else happens
  ([#490](https://github.com/fantuznet/SDR-revival/issues/490)).
- **A HackRF that receives with its amplifier on is paused during every transmission of the
  box**, whatever the frequency. The amplifier sits in front of all filters, so the distance of
  20 MHz that protects other receivers does not protect it
  ([#431](https://github.com/fantuznet/SDR-revival/issues/431)).
- `sdrdsp autotune hackrf` no longer switches the receive amplifier on. From 52 dB on, the
  driver did that by itself, and the tuner chose it on ten of eleven bands of a radio whose
  amplifier was broken ([#428](https://github.com/fantuznet/SDR-revival/issues/428)).
- The gain search no longer takes music for overload on a HackRF. In 7 of 56 made-up FM bands it
  stopped 8 to 16 dB too low; it now measures five more times instead of two.
- **The network watch keeps folded stations out of a HackRF in the box too.** 0.25.0 brought the
  faster reading for it, but the box still told the HackRF a rate of 4 MS/s, and with a rate that is
  told the radio runs no faster. On a real one a DMR control channel was listed a second time,
  0.75 MHz below. The box now leaves the rate to the reader, 8 MS/s halved
  ([#444](https://github.com/fantuznet/SDR-revival/issues/444)).
- **The gain search measures each step by itself.** A capture still held samples from the step
  before, which a radio hands out up to 64 ms late. On a real HackRF seven searches for the same
  FM station chose anything from 24 to 92 dB. With this and the two entries beside it, fourteen
  of fourteen chose 52 or 56 dB.
- **The gain search no longer leaves a HackRF deaf.** It set the gain right after it had started
  the radio. On a real HackRF 1 of 10 to 50 such starts gave no signal at all, and so did the
  decoder that was started next. The search now waits for the first samples: none of 231 starts
  was deaf ([#491](https://github.com/fantuznet/SDR-revival/issues/491)).
- **A HackRF below 8 MS/s no longer shows strong stations that are not there.** Its own filter
  is nearly as wide as the sample rate, so what is just beside the band folds into it. After the
  network watch in 0.25.0, the receivers, the recorder, the spectrum, the gadgets, the aircraft
  decoder, the live experiments and the gain search now set the filter that fits, and read the
  radio faster where that is not enough. The first line names both ([#444](https://github.com/fantuznet/SDR-revival/issues/444)).
- **Decodes are no longer lost when another program holds the message log.** `sdrbox` waited
  5 seconds for its turn to write and then threw the message away. Now it keeps up to 20,000 of
  them in memory, in their order, stores them as soon as it can, and the health check says so.
  A replay waits up to a minute and always ends its run. Two programs that write without a pause
  get their turn sooner: the longest wait measured fell from 5 s to 1 s
  ([#474](https://github.com/fantuznet/SDR-revival/issues/474)).
- **A replayed recording no longer loses its last packet.** Dire Wolf leaves as soon as its
  input ends, also in the middle of a packet. `sdrdsp rx file:... --out fd:N` now ends with a
  second of silence. Of 120 replays on a busy computer 3 lost the packet before, none now
  ([#467](https://github.com/fantuznet/SDR-revival/issues/467)).
- The schedules and the page of one satellite pass no longer name the file with the orbits when
  it cannot be read. The log does ([#475](https://github.com/fantuznet/SDR-revival/issues/475)).
- `sdrbox fleet share --new` says that boxes paired before are shut out until they join again,
  and that `--control` and `--messages` alone keep the code
  ([#462](https://github.com/fantuznet/SDR-revival/issues/462)).
- **Odd input no longer breaks a page of the dashboard.** Nine requests out of 273 kinds ended
  in "Internal Server Error", such as one with a number that is none, or a text that was cut in
  the middle of an emoji. Now each says in a sentence what is wrong, where many pages showed
  "[object Object]" before. A test sends such input to every page.
- **Start over** in the 3D reception map no longer breaks what another page is just drawing.
- Land colours in the 3D reception map that are chosen before the terrain has arrived no longer
  stay hidden under the receptions, and a choice before the page's first answer no longer ends in
  an error. Seen on a busy computer.
- `sdrdsp bench` and position recordings no longer name a loss when the computer stood still for
  a second just as they looked for one
  ([#480](https://github.com/fantuznet/SDR-revival/issues/480)).
- `sdrdsp invent run trunk-id` needs a third of a second instead of 12 for 0.8 s recorded at
  2.5 MS/s, with the same answer ([#458](https://github.com/fantuznet/SDR-revival/issues/458)).
- A position on the British bases or in the north of Cyprus is no longer called "at sea": the
  map gives that land to no country, and the message says so. Nothing is sent there, as before.
- **Windows: the report button on the System page works**, not only `sdrbox doctor` on the
  command line. The report says which commit a download was built from, and the page no longer
  offers steps that exist on Linux only. In place of the backup button it says which folder to
  copy
  ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- **Windows: a paired box stays paired when the folder moves**, for example with a USB stick
  that gets another drive letter. `sdrbox fleet join` wrote the place of the key with its drive
  letter. Boxes paired before need their `key_file` in the stations file changed to
  `/etc/sdrbox/fleet/NAME.key`, or pairing again
  ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- **Scheduled recordings no longer miss their first seconds.** The radio needs 5 to 9 s from
  the start of a station to the first sample, and the scheduler looked every 5 s only. A
  station that records now starts 8 s before its time, and a run starts and ends on the second
  ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- **Windows: the first start takes 14 s instead of 22 s** on a laptop (the next ones 7 s). The
  package brought most of its Python code compiled, but unpacking changes the times of the
  files, so Python compiled it again. It is compiled by content now, `sdrbox` and `sdrdsp`
  included ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- **Windows: two things that read like a fault and were none.** The log has no `[ERROR]
  rtlsdr_get_device_usb_strings(0) failed` any more at each look at a stick that another program
  uses, and the dashboard ends with exit code 0 after Ctrl-Break, not with 3
  ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- `sdrbox doctor` calls a HackRF, bladeRF or RTL stick that is not connected "none found" in
  its summary, no longer "exit 1".
- **Morse of six more satellites is read.** ORIGAMISAT-2, MARINA, KOSEN-1, KOSTKA, GRBBETA and
  RS40S send Morse on the channel of their packets or pictures, and the built-in list did not
  say so. The box recorded a pass of ORIGAMISAT-2 with its name in clear Morse and took it for
  empty ([docs/amateur-satellites.md](docs/amateur-satellites.md#which-satellites),
  [#486](https://github.com/fantuznet/SDR-revival/issues/486)).
- **A recording of one channel is readable on a HackRF and a bladeRF.** `sdrdsp record --channel`
  tuned the radio to the channel itself, where these two add a constant of their own. Of a
  strong TETRA cell and a DMR control channel no reader could read anything. The radio is now
  tuned 200 kHz or more beside the channel, where its sample rate leaves room for that
  ([gnuradio/README.md](gnuradio/README.md)).

## [0.25.0] - 2026-12-27

[SDR box v0.25.0](docs/releases/v0.25.0.md) records amateur satellites and the
ISS by itself, helps to point an antenna held by hand, and leads through its
tools with a Guide. It plans which radio does what and when, draws the antenna's
coverage as a body in space, and follows DMR, TETRA and TETRAPOL networks from
site to site and over days. It can record calls that are not encrypted, and reads
aircraft from much weaker signals. Every page fits a phone and has red night
colours. Much of it has not met a real signal yet: the release notes say what.

### Added

- **Which aircraft the antenna misses.** A layer of the Map page, and `sdrbox adsb online`,
  compare what the box hears with adsb.fi for as long as asked: missed aircraft, the share
  heard by direction and distance, what that says about the antenna, and the result before.
  It asks only when started, for a place given to 0.1°, and the decoder never gets the
  answers. It needs the antenna's position ([docs/adsb.md](docs/adsb.md#what-the-antenna-misses),
  [#426](https://github.com/fantuznet/SDR-revival/issues/426)).
- **A meter for turning and moving the ADS-B antenna**, on the Map page and as `sdrbox adsb
  meter`. It reads senders that stand still, such as an airport's ground station, and says how
  many dB the antenna gained or lost since zero, also at night when nothing flies
  ([docs/adsb.md](docs/adsb.md#a-meter-for-turning-and-moving-it)).
- **Clear text messages of DMR and TETRA are kept too**, by the same job, with the same
  permissions, in the same panel
  ([docs/clear-traffic.md](docs/clear-traffic.md#which-text-messages)):
  - DMR: the text services of Motorola and Vertex Standard radios and of the standard, short
    data, and the short messages of a trunked network. TETRA: plain text messages, whole or in
    pieces
  - nothing encrypted is opened, and neither are positions, registrations or other data. A
    text has no sender and no receiver, because their numbers are not read
  - the text stays in its file. The message log only says that there was one, and texts from
    outside the amateur bands are shown only to people who logged in to the dashboard

  Tested on made-up signals, against dsd-fme and osmo-tetra. No text from the air has been
  read yet.
- **Clear TETRA calls can be recorded too** (`sdrdsp calls live RADIO --freq tetra:438.9M`,
  [docs/clear-traffic.md](docs/clear-traffic.md)), in the same job as DMR channels, with the
  same permissions and in the same panel:
  - a call is kept only when the network's own messages say that it is clear, on the air and
    from radio to radio. One sign of encryption throws it away, and so does silence about it
  - `scripts/13-voice-codecs.sh tetra` builds ETSI's speech decoder on the box, for those who
    may use it. It is not part of the box

  Tested on made-up signals, against osmo-tetra and against ETSI's own speech and channel
  coder. No call from the air has been recorded yet:
  [#443](https://github.com/fantuznet/SDR-revival/issues/443).
- **Clear DMR calls can be recorded and turned into sound** (`sdrdsp calls`,
  [docs/clear-traffic.md](docs/clear-traffic.md)). Up to 16 channels in one slice of the
  band, without a gap, with the share of wrong bits of every call:
  - calls on the amateur bands need no switch. Elsewhere the box must have been opened, in
    **test mode** for at most 24 hours, or for good with the **permanent switch**, a file that
    only its administrator can write. Both name who answers for it and why
  - an encrypted call is never kept, in any mode, and there is no decryption
  - the voice decoder is not part of the box. `scripts/13-voice-codecs.sh dmr` builds it for
    those who may use one. Without it calls are recorded and measured all the same
  - a **Clear calls** panel on the Decoders page records, plays and deletes calls, and switches
    test mode on. Test mode, and playing calls from outside the amateur bands, need a dashboard
    with a login, or one that only its own computer reaches. `command: calls` in the stations
    file does the same after every start
  - `sdrdsp calls switch on` and `test start` ask for the name, the reason and the channels, say
    which file they wrote, and whether the dashboard on this computer reads it. The panel shows
    the whole command, on Windows the one for its command prompt
  - on Windows calls are recorded and measured but not heard: there is no voice decoder for it
    yet ([#466](https://github.com/fantuznet/SDR-revival/issues/466))

  Tested on made-up signals and on one public recording of a real repeater, where dsd-fme finds
  the same frames. The check with the box's own radios is
  [#441](https://github.com/fantuznet/SDR-revival/issues/441).
- **A Guide page leads through the box's tools.** Nine goals, such as "Calibrate the radios
  with a GPS clock" or "Find a transmitter with a Yagi", each with its steps in order. A step
  opens the right panel, and a strip at the bottom of the screen goes along with what to do.
  The box sees by itself which steps are done, also from work before the update, and says what
  is missing for the others ([docs/guide.md](docs/guide.md)).
- **Point page (`/point`) for a directional antenna held by hand**, a Yagi for example, made
  for a phone outdoors ([docs/pointing.md](docs/pointing.md)):
  - a large signal meter over the noise, with a tone that follows the signal or the aim
  - the antenna's direction tapped on a compass rose, typed, or from the phone's compass, with
    the magnetic declination added and a correction against a known direction
  - **Hunt** saves bearings, and says where they cross and how far to turn
  - **Pattern** draws the level all around while the antenna turns once, and gives the
    bearing, the beam width and the front to back ratio. Sweeps are kept and compared
  - **Satellite** shows direction, height, distance and Doppler shift through a pass
  - **Check** compares your readings with directions that are known, and turns them into a
    compass correction and an honest ± for new bearings
  - `sdrbox pointing` lists the sweeps and the checks, and prints a pass

  It is built for precision outdoors:
  - the level comes from every sample of the radio, up to 3 million a second, with the time it
    was measured, and counts for the direction the antenna had at that time
  - the needle follows the phone's gyroscope, and the compass only says where north is. A whole
    turn takes out what the metal of the antenna does to the compass
  - the bearing of a sweep is the direction around which the pattern mirrors best. In simulated
    sweeps with fading and a compass 10° off that is 2° wrong, where the middle of the 3 dB
    points is 8° wrong
  - signals with pauses, signals beside the channel and an overdriven radio are recognised
  - bearings, sweeps and checks wait in the phone when the box is out of reach

  Tested on simulated radios with a made-up antenna. The check with a real one is
  [#414](https://github.com/fantuznet/SDR-revival/issues/414).
- **Amateur satellites and the ISS, by themselves.** A schedule with `satellites: amateur`
  records the most promising passes of some thirty satellites, tunes the station for each
  and decodes it afterwards: pictures (SSTV), packets at 1200 and 9600 baud, and Morse
  beacons, with the Doppler shift taken off. Recordings without a signal are deleted. It is
  off until you switch it on. Tested on made-up signals and published recordings, not on a
  real pass yet ([docs/amateur-satellites.md](docs/amateur-satellites.md),
  [issue 422](https://github.com/fantuznet/SDR-revival/issues/422)).
- **Satellites worth recording**, a panel on the Decoders page, and `sdrbox satplan`: the
  passes of the next 24 hours with stars and the reasons for them, from the reports of
  radio amateurs to AMSAT, what is sent, how high the pass climbs and what this box read
  before. Record a pass or leave it out with a click.
- **`sdrdsp downlink`** decodes any SigMF recording of a satellite pass.
- **Fox hunt bearings on the traffic map**: a line for each, as wide as it is unsure, where they
  cross, and the area around it. `/map?hunt=NAME` opens on one hunt.
- **DMR channel numbers get their frequencies.** A Tier III site names channels by number
  and often never sends the frequency behind it. The box now takes it from the site, from
  your own list (`netwatch: {plans: ...}`), from a neighbour that is heard, from the site's
  own control channels, from calls that begin right after the number was handed out, or
  from the grid the other numbers lie on, and says which one it was. On one
  real network the timing of calls gave 10 of 12 numbers a frequency. They could not be
  compared with a certain source yet
  ([docs/network-watch.md](docs/network-watch.md#dmr-channel-numbers),
  [#416](https://github.com/fantuznet/SDR-revival/issues/416)).
- **Radios follow a network to its neighbour cells and sites**, also outside the chosen bands.
  The panel lists the sites with who announces whom. `follow: false` keeps the radios
  in the bands ([docs/network-watch.md](docs/network-watch.md#following-a-network)).
- **A history of networks over days**: how full each cell or site was, which are new and
  which went silent, for up to 400 days in `networks.db` beside the message store. In the
  panel, as `GET /api/netwatch/history` and as `sdrbox netwatch history`. Backups,
  profiles and the data disk take the file along
  ([docs/network-watch.md](docs/network-watch.md#history-over-days)).
- **`sdrbox netwatch summary`** counts what a watch found, without names and frequencies, so
  that a test on a real network can be reported in an issue.
- **`sdrdsp dmr` reads frequencies sent with a grant** and the numbers of a site's own control
  channels. dsd-fme reads the same from the same made-up signal in CI
  ([docs/dmr.md](docs/dmr.md#read-a-result)).
- **Field tests: what was tried on real radios, and what was not.** A panel at the end of the
  Guide page lists every check, one test for each GitHub issue, and names the day, the radio
  and what was seen where one passed. Note your own results there: they stay on the box, go
  into its backup, and one button makes a text for the issue. A simulated box takes none. The
  dashboard never asks GitHub; a weekly job compares the list with the issues. Also as `sdrbox
  fieldtests` and as a page ([docs/field-tests.md](docs/field-tests.md)). The Guide page links
  to two more new texts:
  - [Your first evening with the box](docs/first-evening.md): seven things to do in order, with
    what came out on real radios.
  - Six faults that a radio does not report, in
    [Troubleshooting](docs/troubleshooting.md#reception-is-weak-silent-or-wrong): a broken HackRF
    amplifier, an Airspy that lost its 10 MHz, a clock's line near 1090 MHz, stations that fold
    in, satellite passes without a picture, a low gain on FM radio.
- **The box says when a radio stands still, and why** ([docs/clock-reference.md](docs/clock-reference.md#when-the-10-mhz-goes-away)).
  An Airspy R2 that started on a 10 MHz reference stops when the reference goes away:
  - its card, the health check and the alerts say since when, what to do, and which satellite pass
    is planned on it. The box asks each idle radio every 10 seconds whether it still answers
  - its stations go on by themselves after the radio was plugged in again. That holds for every
    HackRF, Airspy, bladeRF and RTL-SDR, whatever the reason was
  - **USB resets** in the Automation panel, `sdrbox usb-reset` and a button in Clock reference reset
    the USB of a radio that does not answer. By itself the box does it only when switched on,
    3 times at most
  - a radio that a station could not open shows which program has it, on the dashboard and the Fleet
    page

  Tested with a made-up USB bus. The trial on a real Airspy is
  [#449](https://github.com/fantuznet/SDR-revival/issues/449). Closes
  [#437](https://github.com/fantuznet/SDR-revival/issues/437).
- **Station check-up**: how quiet the place of the antenna is, and what disturbs it
  ([docs/checkup.md](docs/checkup.md)). A panel on the System page, `sdrbox checkup` and
  `sdrdsp steady`. In about 20 seconds with one radio it measures the noise and every carrier that
  never stops, tells those on the air from the radio's own, and finds a 10 MHz clock that leaks into
  the antenna. It compares with the check before and says in plain words what to do. Tried on
  made-up signals only: the list for real radios is
  [#453](https://github.com/fantuznet/SDR-revival/issues/453).
- **Who gets which radio.** A panel on the Overview shows, for every radio, who has it now,
  what is planned, who gets it back afterwards, and what will go wrong: a run that is left out
  and why, or a radio that is unplugged or open in another program when a run needs it
  ([docs/radio-plan.md](docs/radio-plan.md)):
  - **Book** keeps a radio for a while, for a station or for a program of your own. A booking
    wins over every planned run, and the form says first which ones it leaves out
  - `sdrbox plan with airspy --for 15m -- COMMAND` borrows a radio for a recording by hand and
    gives it back, so that the next pass finds its radio free. `sdrbox plan show`, `book` and
    `end` do the rest from a shell
  - a schedule with `preempt: false` waits until the radio is idle or runs its start-at-boot
    station

  Tested on simulated radios. The real ones are
  [#451](https://github.com/fantuznet/SDR-revival/issues/451).
- **The Doppler shift of a satellite pass, and what it tells.** Every recorded pass of an
  amateur satellite is shown as a picture with the measured curve and the one from the
  orbit. The box compares the curves with those of all satellites that were up, and says:
  - which satellites were heard, also when nobody expected them and when the signal is too
    weak to decode
  - how far off each frequency is, whether the satellite came early or late, how near it
    was, and how often it sends. After three satellites, how far off the radio is
  - **Details** in "Satellites worth recording" shows a pass before and while it runs: its way
    across the sky, where to tune now, distance, sun or shadow

  It works by itself for the passes that the schedule records. `sdrbox satpictures doppler`
  does the same for a recording from elsewhere, and `sdrdsp doppler` only measures. On the
  first three real passes it found four satellites, two of them in recordings in which the
  decoder found no signal ([docs/amateur-satellites.md](docs/amateur-satellites.md#the-doppler-shift),
  [#454](https://github.com/fantuznet/SDR-revival/issues/454)).
- **The box's own aircraft decoder on every system**, not only on Windows: `own_decoder: true` on
  an aircraft station reads weaker messages along the phase of their carrier. It serves no Beast
  data for tar1090 and feeders. Not yet measured on a Raspberry Pi
  ([docs/adsb.md](docs/adsb.md#with-the-boxs-own-decoder), [#448](https://github.com/fantuznet/SDR-revival/issues/448)).
- **A choice of colours on every page: Auto, Light, Dark and Night**, at the right of the
  header. Night is for eyes that are used to the dark, on a hunt or a satellite pass: the page
  gives off red light only, maps, pictures and waterfalls included. Auto follows the device, as
  before. Street maps are now dark when the page is dark
  ([docs/dashboard.md](docs/dashboard.md#light-dark-and-night)). Tested in browsers on a
  computer. The check with phones outside is
  [#450](https://github.com/fantuznet/SDR-revival/issues/450).
- **TETRAPOL networks (Polycom, INPT) in the network watch** ([docs/tetrapol.md](docs/tetrapol.md)).
  The box's own reader tells which cells are on the air, their channels and neighbours, how full
  they are, and whether calls are marked as encrypted. It reads only what a cell tells every
  radio: no speech, no messages, no numbers of radios or groups, no decryption, also where
  something is sent in clear.
  - The panel "Networks across radios" shows TETRAPOL beside TETRA and DMR. The band
    `tetrapol-390` is off until somebody picks it
  - Channel numbers get their frequency from the even grid of a network
  - `sdrdsp tetrapol` does the same for a recording

  TETRAPOL-kit reads the same made-up signal in CI. On real networks the reader read four of five
  carriers, and the network watch ran for an hour on one Airspy: 37 cells of two networks, no lost
  samples. Two radios together and days of listening are still to be tried
  ([#461](https://github.com/fantuznet/SDR-revival/issues/461)).
- **The antenna's coverage as a body in space, with what it misses and why**
  ([docs/reception-3d.md](docs/reception-3d.md#how-often-what-is-missed-and-why)). The 3D
  reception map counts how often aircraft are heard, without asking anyone:
  - three shells, one inside the other: the furthest ever heard, half of the aircraft, and 9 of
    10, by direction and height. A ring for each missed aircraft, and the reach of every band
  - why they were missed: terrain, a weak side of the antenna, overhead, too far, or chance. What
    3, 6 and 10 dB more signal would bring, and where the terrain ends the reach before that
  - the gain pattern from above and from the side as in a data sheet, the reach at one height, the
    lowest aircraft heard over each place, and the ways of recorded satellite passes in the sky
  - more positions: APRS through a digipeater, ACARS of an aircraft that also sends ADS-B,
    aircraft on the ground, and in the box's own decoder places from a single message
  - every scale of the 3D map, the terrain cuts and the sky pictures carries its unit
  - the same numbers in `sdrbox reception`, and the two inner spaces in the file for Google Earth

  Checked on made-up antennas and one hour of a real one. What is left to try is
  [#464](https://github.com/fantuznet/SDR-revival/issues/464).
- **Seven chapters more in the 3D reception map**
  ([docs/reception-3d.md](docs/reception-3d.md#how-many-of-the-messages-arrive)). Each opens on a click,
  and most of them draw in the 3D picture:
  - **Messages received**: aircraft and ships send at known rates, so the share that arrives is
    counted, by distance, level and direction. It tells what is lost because the signal is weak from what
    is lost at any level. For aircraft it needs the box's own decoder
  - **By hour of the day**: hours in which the antenna hears less than the places of the aircraft let
    one expect. **Play a day** lets the aircraft of the last seven days, heard and missed, fly through the
    picture. These flights stay on the box
  - **Two antennas in one picture**: which space only one of two radios covers, or the same antenna before
    and after a change, and what the second one adds
  - **Weather balloons**: the share of a balloon's frames at every height above the horizon.
    **Fixed senders**: which FM transmitters, repeaters, digipeaters and AIS base stations should be heard
    over the terrain, and which are
  - **Aircraft that are never heard**: after a comparison with adsb.fi that somebody starts, how much too high
    the box's own count is. The service's numbers go into no other count
  - the planner and the best places say how many of the aircraft that fly here would be heard from
    there, and the covered space comes as a file for a 3D printer (STL) or for Blender (glTF)

  Checked on made-up traffic, balloons and senders only. What is to be tried on a real antenna is
  [#473](https://github.com/fantuznet/SDR-revival/issues/473).
- **Networks across radios: which bands are worth a radio.** Beside each band stands how many
  channels were heard there in the period shown.

### Changed

- **The HackRF's transmit amplifier stays off below 100 MHz**, whatever the settings say: its
  chip is made for 100 MHz and up and breaks easily below. `sdrdsp tx-test` refuses it, and the
  Transmit page greys it out. New in the docs:
  [how not to break a HackRF](docs/transmit.md#do-not-break-the-hackrf), after the Mayhem wiki, and
  [how to notice a broken amplifier](docs/gain.md#is-the-hackrfs-amplifier-broken)
  ([#431](https://github.com/fantuznet/SDR-revival/issues/431)).
- **The fox hunt finds a better crossing.** A bearing is off by an angle, so the box now gives one
  taken nearby more weight than one from far away, and heeds how sure each one is (`accuracy`,
  new in readings and exports). It also gives the area that holds the fox 95 % of the time.
  From four bearings on it leaves out those that do not fit the others, a reflection for example,
  and it says where the next bearing would help most.
- **Live spectrum streams can carry the exact levels around one signal** (`near=FREQ:SPAN`,
  `sdrdsp spectrum --near`), measured from all samples. The Fox hunt panel's meter uses them too.
- **Windows: aircraft from much weaker signals.** `sdrdsp adsb` reads a message along the phase
  of its carrier, takes steady carriers near 1090 MHz out first, and repairs up to four of the
  bits it was least sure of. On made-up signals it reads 397 of 400 messages at 9 dB over the
  noise, where SDR box 0.24.0 reads 8. On nine real recordings of a minute it read
  26426 messages, dump1090x 15102. On a Ryzen 5 3500U it takes as much computing for
  a real recording as 0.24.0, 27 % of a core, and reads 381 messages in 30 s instead of 50; with
  made-up traffic on a server processor 27 % instead of 19 %. It needs 80 MB instead of 52 MB. Two
  more processes start above half a core. A repaired message must fit what is known of the aircraft
  ([docs/windows.md](docs/windows.md#aircraft),
  [#413](https://github.com/fantuznet/SDR-revival/issues/413)).
- **Closing a radio: one thread alone waits for it**, in the live tools and in every
  `sdrdsp` command that runs for some seconds. Two did before, which is a possible reason
  why one run of `sdrdsp adsb` on Windows did not end and kept the radio. The hang did not
  come back in 80 runs, with or without this change, so it is not proven
  ([#421](https://github.com/fantuznet/SDR-revival/issues/421)).
- **"In use" in the networks panel is the share of time slots over the time a radio
  listened.** Before it was the mean of the looks at a TETRA channel that found it on the air,
  and DMR channels had none.
- **A station that keeps failing is started again 10 times, then the box gives up** and says so
  with one alert (`autopilot: {tries: 10}`). Before, it tried every hour for ever. Try now, Start or
  half an hour on the air gives all tries back
  ([docs/maintenance.md](docs/maintenance.md#recovery-stations-come-back-by-themselves)).
- **A start that would cut something short asks first**, in the dashboard, on the kiosk and
  from another box's Fleet page: a planned run, a booking, or what somebody at another computer
  started. Scripts get status 409 with the header `X-Sdrbox-Kept`, and take the radio with
  `X-Sdrbox-Radio: take` ([docs/radio-plan.md](docs/radio-plan.md#a-question-before-a-start)).
- **The pages fit a phone.** Buttons and fields are large enough for a finger and an iPhone no
  longer zooms into a field, wide tables turn into blocks instead of being cut off, and the
  Point page keeps the meter, the compass rose and the large button on one screen, upright and
  on its side ([docs/dashboard.md](docs/dashboard.md#on-a-phone)).
  The tabs no longer jump under the finger right after the login.
  A station that waits for a user is called "ready" on the Overview and the kiosk too, as on
  the Fleet page.
- **Stations start sooner.** What sets the bias tee and the gain before a station starts no
  longer loads all of sdrbox: 0.13 s instead of 0.6 s on a server, more on a small computer.
  On Windows, where both wait until the station ends, that is also 45 MB less memory for each
  station ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).

### Fixed

- **Map:** an answer that broke off in the middle, on a poor line for example, left all optional
  layers as they were until the next try. Now it costs its own layer only.
- **Satellite passes:** "decode again" no longer follows a link that lies in the folder of the
  passes, and an error that nobody expected in the list of passes goes to the log instead of the
  page ([docs/security-review.md](docs/security-review.md#code-scanning-alerts)).
- **An antenna survey that ended during a satellite pass started its old station again on the
  same radio.** That station now waits for the end of the pass. A noise reading, a gain tuning
  or a survey no longer stops a pass or another planned run to have its radio
  ([docs/radio-plan.md](docs/radio-plan.md#borrow-and-give-back)).
- **Networks across radios:** after another station had taken a radio of the watch and ended, the
  page still said that the radio runs it. It now says that the radio is free again.
- **Networks across radios: a TETRA cell no longer turns into a traffic channel** when the last
  look missed the cell's own message. On a real cell that was so in 77 of 517 looks, and it then
  counted as not heard. The TETRA page keeps its main carriers too
  ([#469](https://github.com/fantuznet/SDR-revival/issues/469)).
- `sdrbox satpictures decode` with a data folder given from the current folder (`--data mine`)
  ended in "No such file or directory".
- **Networks across radios: a HackRF hears fewer channels that do not exist.** At 4 MS/s its
  own filter let strong stations beside the slice through, 4 MHz away from their real place. On
  the real box 8 of the 9 channels that the watch sent it to were such ghosts. In a watch that
  the box starts, the radio still runs at 4 MS/s, with a narrower filter: it keeps out 16 dB
  more, and the edges of a slice come in 5 dB weaker. `sdrdsp netwatch` without `--rate` runs
  the radio at 8 MS/s and halves that, for 7 to 13 % of one core of an i5-3470
  ([#444](https://github.com/fantuznet/SDR-revival/issues/444)).
- **Windows: `sdrbox doctor` writes its report** with the drivers, what each radio's own tool
  sees, the stations file and the health log. It ended in an `AttributeError`.
- **A `sdrbox doctor` report can go into a public issue:** positions, the user's name in paths,
  and the names, addresses and fingerprints of this and the paired boxes are left out too.
- **Windows: each Python program of the box takes less memory.** OpenBLAS set memory aside
  for every core, though the box's programs use one
  ([#429](https://github.com/fantuznet/SDR-revival/issues/429)).
- **Windows:** decoding a Meteor pass could break off, or the pass be missing in the list for a
  moment, when the page asked for it just while its note was written.
- **Automatic gain no longer takes music for overload.** On FM broadcast an Airspy got far too
  little gain in about half of the tries, step 4 of 21 for example. The tuner now adds up the
  power of the strong signals and measures a suspected overload two more times. It also sees an
  overload that lifts the whole noise floor ([docs/gain.md](docs/gain.md#how-the-tuner-picks-a-step)).
- `sdrbox clock` ended in a `TypeError` when it was started without `--config`, also inside
  `sdrbox doctor`. It now also takes the file of `sdrbox --config FILE clock`.
- The log of a program that was started from a radio's menu, or by the network watch, could not
  be opened: "unknown station". It is there now, also after the program ended.
- **Fleet and Benchmarks pages on Windows.** The Fleet page shows its commands without `sudo` for a
  Windows PC, and no longer counts the start and end of a recording as decodes (on Linux too).
  Benchmarks shows the PC's memory
  ([#430](https://github.com/fantuznet/SDR-revival/issues/430)).
- **Fleet page, after the first test with two real boxes.** A block of the network watch is a
  short line such as "DMR at 461.675 MHz: 2 channels" instead of raw data, and an answer that
  takes long no longer looks like a clock that is off. A start names the jobs it ended on the
  other box, and a station that waits for a user is "ready", not "held"
  ([#349](https://github.com/fantuznet/SDR-revival/issues/349)).
- **Pictures of a satellite on its way north are no longer upside down** on the Decoders
  page. The files stay as SatDump wrote them
  ([issue 406](https://github.com/fantuznet/SDR-revival/issues/406)).
- **A link to a panel lower on a page now ends there.** Panels above it filled in later and
  pushed it away: `/spectrum#p-clock-reference` ended at another panel.
- **Meteor pictures no longer lose parts of a strong pass.** Meteor-M2-4 sends some
  3.5 kHz too low, and SatDump often did not find it again after a fade. The box now
  follows the satellite's signal, moves it to the middle and holds SatDump there. One real
  pass gave 1880 to 1892 frames at five channel widths instead of 0 to 1680, another 2622
  instead of 2483 (`sdrdsp reduce --follow 72k`,
  [docs/satellite-pictures.md](docs/satellite-pictures.md#why-the-signal-is-moved-to-the-middle),
  [issue 407](https://github.com/fantuznet/SDR-revival/issues/407)).
- **A recording that was cut down before is not filtered a second time** when its pass is
  decoded again. That cost 9 % of the frames.
- **A stopped DMR, TETRA or experiment job leaves no samples behind.** Its last block, 20 to
  150 MB, stayed in the temporary folder at every stop. On Debian 13 that folder is memory,
  and old files leave it after 10 days or at a restart. The job now removes the block and
  closes the radio before it ends ([#403](https://github.com/fantuznet/SDR-revival/issues/403)).
- **The bladeRF transmit flowgraph sends with the gain it shows.** GNU Radio's own bladeRF
  block raises every gain below 17 dB to 17 dB, so the preset −20 dB went out as +17 dB.
  `tx_bladerf_cw_test.grc` now sets the gain itself. `sdrdsp tx-test` and the Transmit page
  never used that block ([#418](https://github.com/fantuznet/SDR-revival/issues/418)).
- **Checks before and during a transmission are stricter**
  ([#390](https://github.com/fantuznet/SDR-revival/issues/390)):
  - A band's edges stay clear by the error of the radio's clock: 20 ppm for a HackRF (3 kHz
    on 2 m, 9 kHz on 70 cm), 2 ppm for a bladeRF. `--clock-ppm` says so when yours is better
    ([docs/transmit.md](docs/transmit.md#how-close-to-the-edge-of-a-band)).
  - The two transmit flowgraphs look at the position, the GPS and the limits all the time,
    not only at the start, and send a carrier of 300 s at most.
  - `sudo sdrbox tx off` stops what is on the air, and ends a beacon.
  - A recording that is replaced after its check is not sent.
  - Limits that change on a date are looked at again at each full hour of a transmission.
  - `sdrdsp tx-test` warns of an emergency frequency, as the Transmit page does.
  - Signals wider than 150 kHz on 23 cm show the lower power that Belgium, Spain and (from
    2028) France allow them. Data signals in the USA have the widths of their bands.
- **The stations file survives a power cut while the dashboard writes it.** The change is
  completed at the next start. A file that does not load is answered with the newest backup
  that does, and the edit dialog says when comments went or the station did not come back
  ([#393](https://github.com/fantuznet/SDR-revival/issues/393)).
- **Runs without messages leave the message database after a year.** They stayed for good
  before (issue 393).
- **Jobs use the stations file that sdrbox was started with.** With `sdrbox --config FILE`,
  sdrdsp still took the position and the licence from `/etc/sdrbox/stations.yaml`
  ([#401](https://github.com/fantuznet/SDR-revival/issues/401)).
- **A busy computer is no longer reported as a wrong clock** when a TDOA node is checked
  ([#387](https://github.com/fantuznet/SDR-revival/issues/387)).
- **Lost samples too few to notice one by one add up**, and are reported from 0.1 % of the
  signal on. `sdrdsp calibrate dab` measures again when a quiet gap spoiled its result, and
  says how much was missing ([#391](https://github.com/fantuznet/SDR-revival/issues/391)).
- **A noise reading beside a power line no longer makes its surroundings loud on the RF map.**
  It is compared with the level at its place, not with the average of its map cell
  ([#392](https://github.com/fantuznet/SDR-revival/issues/392)).
- **The nightly mutation tests test something again.** Since 15 December they had ended
  without trying one change of the code, and stayed green
  ([#402](https://github.com/fantuznet/SDR-revival/issues/402)).
- **Windows: recorder stations work.** `run: recorder` called a Linux script that the
  Windows version could not run. It is `sdrdsp record` there now, with the same kind of
  file, in `srv\sdr\recordings\<station>`
  ([docs/windows.md](docs/windows.md#what-works),
  [#391](https://github.com/fantuznet/SDR-revival/issues/391)).
- **Windows: aircraft that were none.** `sdrdsp adsb` took noise for the answer of an
  unknown aircraft to a radar now and then, which gave an aircraft heard once. Such answers
  count for known aircraft only, and an aircraft is shown from its second message on, as
  readsb does it. Found with a real antenna
  ([docs/windows.md](docs/windows.md#aircraft)).
- **Windows: the kiosk page and the Fleet page.** The kiosk's data ended in an error, and
  the Fleet page did not show the PC itself. Both show its memory and how long it is on.
- **`sdrdsp listen` on a busy computer.** When the computer stood still for a moment, the
  samples that waited in the driver were thrown away and the answer was "the radio gave
  622592 of 960000 samples". They count now, and both messages about missing samples say
  that the radio may be in use. `bench`, `noisemap` and `calibrate dab` keep them too
  ([#405](https://github.com/fantuznet/SDR-revival/issues/405)).
- **Pictures from a satellite pass that `sdrdsp record` recorded.** A schedule on a
  `run: sdrdsp`, `command: record` station recorded the pass, but the box looked for the
  recording in another folder and made no pictures
  ([docs/satellite-pictures.md](docs/satellite-pictures.md)).
- **Lab page: the list of recordings.** The page asked for it twice at once, and the box
  refuses the second look while it is still busy with the first. It asks once at a time now.
  When another browser is first, it asks again after a second, where the list stayed empty
  for ten.
- The panel Clock reference stayed empty when it was opened through a link to it.
- **A planned run whose program broke off counted as done**, and nobody recorded the rest. It
  is now started again every 30 seconds while its window is open, at most 20 times. A run that
  somebody ended says "cut short", by whom and after how long. A radio goes back to the station
  that had it, also when two runs follow each other, or a rule and a run.
- **A station that made room comes back also when its radio was unplugged meanwhile**, after a
  planned run, a rule, a transmission or a check-up. Before, it stayed off until somebody
  started it.
- **A radio that you use yourself during a transmission.** The TX guard pauses the receive
  radios near a transmission and starts their stations again afterwards. It also took a
  radio back from a program that you had started on it in the meantime. That program stays
  now, the paused station stays stopped, and the record of the transmission, the audit log
  and `sdrdsp tx-test` name both. All other stations come back as before
  ([docs/transmit.md](docs/transmit.md#the-tx-guard-and-the-radio),
  [#442](https://github.com/fantuznet/SDR-revival/issues/442)).
- **`sdrbox backup` says what went wrong.** With a full disk, or a file that got shorter
  while it was read, the message was about an "unsafe restore parent". It names the file and
  the reason now ([#442](https://github.com/fantuznet/SDR-revival/issues/442)).
- **Network watch and band sweeps with an RTL-SDR: the frequency correction stays.** Its driver
  sets `ppm:` back to 0 whenever it is tuned, so a real stick that is 67 ppm off heard every
  slice 28 kHz beside its place. The watch also learns such a large error by itself now, from
  two TETRA cells that are off by the same ppm, and the dashboard shows where a carrier really
  is. All of it was tried on that stick, the dashboard's frequencies with `ppm:` set
  ([#460](https://github.com/fantuznet/SDR-revival/issues/460)).
- **`sdrdsp` in a Python environment of one's own no longer keeps all cores busy.** The math
  library of the NumPy that pip installs has a thread waiting on every core, each with its core
  at work: 321 % of a core for `sdrdsp adsb` where 23 % are enough. The box's own installations
  did not have this ([#456](https://github.com/fantuznet/SDR-revival/issues/456)).
- **Your own entries no longer get lost when their file cannot be read for a moment.** Sensor
  names, call sign notes, measured gains, the checks of the pointing page, chosen satellite
  passes and the measurements of the RF map took such a file for an empty one, and wrote it
  back with the newest entry alone. Now the change is refused, or tried again for a second on
  Windows, where a file cannot be replaced while a program reads it. A damaged file is kept as
  `<name>.broken` ([#436](https://github.com/fantuznet/SDR-revival/issues/436)).
- **Network watch: a slice full of TETRA cells no longer ends it.** Sixteen cells with their
  neighbours came to more than the 32 kB that the dashboard accepted as one line, so it would
  have stopped the watch at the same slice each time. With five cells the line passed 8 kB, and
  another box got it without its details. Such lines are shorter now, and both limits higher. A
  new watch also no longer shows the last look of the one before
  ([#463](https://github.com/fantuznet/SDR-revival/issues/463)).
- **Network watch: DMR and TETRAPOL channels stand at their real frequency without TETRA near.** A
  stick with its `ppm` set still drifts by a few ppm as it warms up, and the watch could correct
  that only with a TETRA cell. Now two trunked DMR sites in one slice are enough, or two TETRAPOL
  carriers
  ([#460](https://github.com/fantuznet/SDR-revival/issues/460)).
- **No warning about dropped samples while the network watch changes the frequency.** What the
  radio loses there is thrown away anyway
  ([#463](https://github.com/fantuznet/SDR-revival/issues/463)).
- **`trunk-id` no longer calls noise "TETRA".** It named every weak channel so, with the
  confidence "high", and idle TETRAPOL channels "analogue FM with CTCSS 100 Hz". Each system is
  now known by its own clock, also in noise, and what fits nothing is called `unclear`
  ([#468](https://github.com/fantuznet/SDR-revival/issues/468)).

## [0.24.0] - 2026-12-26

[SDR box v0.24.0](docs/releases/v0.24.0.md) holds transmissions to the rules of
the country the box stands in, shows the land to 200 km around the antenna and
several boxes on one page, turns satellite passes into pictures, divides DMR and
TETRA networks between radios, and adds a setup program for Windows. An Airspy
hears weak signals now.

### Added

- **Lost samples are shown.** The live spectrum says when the radio's samples do not
  all arrive: how often, since when, about how many seconds are missing and what helps
  (the next lower rate, another USB port). The waterfall marks each gap, and the kiosk
  says it in one line. `/api/status` carries `overflows` and `lost_s` for each view.
  Tested with made-up losses
  ([docs/monitoring.md](docs/monitoring.md#lost-samples)).
- **Every `sdrdsp` tool that reads a radio reports lost samples** under the same names,
  `overflows` and `lost_s`: `spectrum`, `netwatch`, `invent live`, `record` (also in the
  recording's metadata) and `autotune`; the others say it on stderr. The docs tell what
  one overflow means for each SoapySDR driver, and what it cannot tell
  ([docs/monitoring.md](docs/monitoring.md#lost-samples)).
- **`sdr-record` says when samples are missing.** The recording's metadata carries
  `sdrbox:lost_s`, measured with the clock, and `sdrbox:overflows` where the program tells
  it. A warning comes from 0.1 s on. Tested with stand-ins for the four recorder programs
  ([docs/monitoring.md](docs/monitoring.md#recordings-by-sdr-record)).
- **Live experiments say what they did not analyse.** Each update of `sdrdsp invent live`
  carries `blocks_left_out`, and the Invent, TETRA, DMR and FM stations panels show it
  together with lost samples. `invent run` warns when a recording's metadata names a loss
  ([docs/inventions.md](docs/inventions.md)).
- **The box's own messages have a size limit**, `store: {max_mb: ...}`: by default a tenth of
  the disk, at most 4 GB. At the limit the oldest go first, in small steps, so decoders go on
  storing. The System page and the health check warn before it is reached and say how many
  days are left. A database that is over the default limit when it is updated is left alone
  for a week. Runs and recordings stay when their messages go, and say what is missing.
  Tested with made-up messages, up to a file of 570 MB
  ([sdrbox/README.md](sdrbox/README.md#how-large-it-may-get)).
- **`sdrbox check` says which names in a hand-written stations file cost something**, and
  what: a slash, more than 80 characters, a vertical bar, or a name that YAML does not read
  as text. The health table warns too. Files that worked go on working
  ([sdrbox/README.md](sdrbox/README.md#names)).
- **Map: FT8 and FT4 spots from the log of JTDX.** Its files (`202612_ALL.TXT`) may be in the
  same folder as those of WSJT-X. The format is taken from the source of JTDX 2.2.159 and
  tested on made-up lines; JTDX itself was not run
  ([docs/traffic-map.md](docs/traffic-map.md#ft8-and-ft4-spots)).
- **Fleet: one message log.** The main box can keep a copy of what its paired boxes decode.
  Off until both sides want it: `sudo sdrbox fleet share --messages` on the other box, and
  **Keep its messages** on its card of the Fleet page here (or `messages: true` in its line of
  `remotes:`). The Message log on the Decoders page, its CSV and `sdrbox messages search`
  then show and filter by box (`--box attic`, `--all-boxes`). Other boxes' messages keep their
  time, take at most 500 MB (`store: {boxes_max_mb: ...}`), and count nowhere as this
  box's own reception: not in the 3D map, the antenna survey, tracks, statistics or rules.
  Tested with simulated boxes and made-up decodes
  ([docs/fleet.md](docs/fleet.md#one-message-log),
  [#351](https://github.com/fantuznet/SDR-revival/issues/351)).
- **`sdrbox setup` suggests regions from the saved position**, with the neighbours when a
  border is within 50 km. It shows them and asks; with `--yes` it says what it chose and why.
  An existing `regions:` list is only added to after a yes in the terminal
  ([docs/regions.md](docs/regions.md#suggested-by-setup),
  [#375](https://github.com/fantuznet/SDR-revival/issues/375)).
- **`sdrbox setup --new-stations`** proposes the stations anew, as every run of setup did before.
- **Sensors below 1 GHz in Asia and the Pacific.** Quick starts and an OpenWebRX+ profile
  on the band of Australia, China, Hong Kong, India, Japan, New Zealand, Singapore, South
  Korea and Vietnam, from the rules of each country. The others get none: no official text
  could be read ([docs/regions.md](docs/regions.md#sensors-in-asia-and-the-pacific),
  [#374](https://github.com/fantuznet/SDR-revival/issues/374)).
- **Weather for aircraft on HF outside Europe**: New York in the Americas, Hong Kong in Asia
  and the Pacific, with their minutes and the day the list was checked
  ([docs/regions.md](docs/regions.md#weather-for-aircraft-on-hf)).
- **OpenWebRX+ reads RDS programme types by the American list** in the United States, Canada,
  Mexico, Puerto Rico and the US Virgin Islands. It called a rock station "Education". Read in
  the source of OpenWebRX+ 1.2.134, not tried with a station
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#programme-types-in-north-america)).
- **A region file can change one country of its region**: `without:` and `profiles:` under
  `countries:`, beside the quick starts
  ([docs/regions.md](docs/regions.md#one-country-of-a-region)).
- **`licence: {class: HB3}`** names your licence class for the band advice, where the call
  sign does not show it ([docs/propagation.md](docs/propagation.md#which-bands-it-looks-at)).
- **`sdrdsp rx --deemphasis 50|75`**, `deemphasis` in the `multi` file and on a station.
- **Australia's radio and TV transmitters on the RF map** (`rfmap register au-broadcast`, or
  `rfmap import acma` for the file from a browser): FM, DAB+ and TV with channel, power and
  call sign, from ACMA (CC BY). Read as a made-up file only: the names of the real columns
  could not be seen ([docs/rf-map.md](docs/rf-map.md#australia),
  [#378](https://github.com/fantuznet/SDR-revival/issues/378)).
- **FM station finder: your own transmitter list names stations.** Lines imported with
  `rfmap import transmitters` can say the station and its RDS code, for countries without a
  register such as Germany and Spain ([docs/rf-map.md](docs/rf-map.md#your-own-list),
  [#378](https://github.com/fantuznet/SDR-revival/issues/378)).
- **FM station finder: codes of Canadian and of three-letter American calls**, so the
  registers of Canada and the USA name those stations by their code. Compared with eleven
  Canadian codes that listeners noted
  ([docs/inventions.md](docs/inventions.md#fm-stations)).
- **RF map: what the noise of power lines, railways and plants rests on.** A table on the
  panel lists each kind on the map with its level at 30 m, the range around it, an upper
  bound where one is known, and whether it comes from a formula, a measurement, a limit or
  a guess. A new layer and the tooltip show the upper end, also in `sdrdsp rfmap map`
  ([docs/rf-map.md](docs/rf-map.md#power-lines-railways-and-plants)).
- **CI compares the Map with the real WSJT-X.** WSJT-X 2.7 and 3.0 decode recordings of their
  own simulators in a virtual screen, and the box must show the same FT8, FT4 and WSPR
  stations. It is not part of the gate
  ([docs/traffic-map.md](docs/traffic-map.md#ft8-and-ft4-spots),
  [#337](https://github.com/fantuznet/SDR-revival/issues/337)).
- **The WiFi count names the bands the card cannot hear**, when `iw` or NetworkManager tells
  them: a 2.4 GHz card misses the networks that only use 5 or 6 GHz
  ([docs/rf-map.md](docs/rf-map.md#wifi-networks),
  [#276](https://github.com/fantuznet/SDR-revival/issues/276)).
- **Limits that change on a date.** A country file can say from when and until when a
  limit holds, and the box follows by itself: in France the lower 23 cm limits of ECC
  Decision (25)01 start on 27 June 2028. A clock that no time source has set gets the
  narrower of the limits before and after
  ([docs/countries.md](docs/countries.md#limits-that-change-on-a-date)).
- **No transmitting while the GPS says another country.** When the last GPS fix puts the box
  in another country than its saved position, or a visitor in a part of the country with
  another prefix, nothing is sent: not from the Transmit page, not by a beacon,
  `sdrdsp tx-test`, a gadget or a flowgraph. A fix that says so while something is on the air stops it, and so
  does another saved position. Save the right position, or dismiss the fix on the Transmit page or with
  `sudo sdrbox tx dismiss-gps`. Tested with made-up fixes and simulated radios
  ([docs/countries.md](docs/countries.md#when-the-gps-says-something-else),
  [#372](https://github.com/fantuznet/SDR-revival/issues/372)).
- **The call district in the USA comes from the position.** In California the call becomes
  `W6/HB9XYZ` by itself, in New York `W2/HB9XYZ`. A digit left over from an earlier stay is
  refused, with the right call in the message. Within 5 km of a border between two districts
  both fit, and the box says so. Outlines of the US states from the US Census Bureau
  ([docs/countries.md](docs/countries.md#at-home-and-abroad),
  [#372](https://github.com/fantuznet/SDR-revival/issues/372)).
- **Pictures from weather satellites by themselves.** After a recorded pass of
  Meteor-M2-3 or M2-4 the box cuts the recording down to the satellite's channel, runs
  SatDump on it at the lowest priority and shows the pictures and the number of frames
  on the Decoders page. The full recording stays unless you ask for the small one
  (`decode: {keep: reduced}`). By hand: `sdrbox satpictures decode`
  ([docs/satellite-pictures.md](docs/satellite-pictures.md),
  [#367](https://github.com/fantuznet/SDR-revival/issues/367)).
- **`sdrdsp reduce`** cuts one channel out of a SigMF recording into a smaller one
  ([docs/satellite-pictures.md](docs/satellite-pictures.md#by-hand)).
- **Calling and emergency frequencies** for eight countries and the three ITU regions,
  each with its source, in the panel **Rules where you stand** and in `sdrdsp country`.
  Your own country file can name them too. The Transmit page warns before a single
  transmission on an emergency frequency
  ([docs/countries.md](docs/countries.md)).
- **Miles and feet.** Distances and heights follow the country of the licence (miles in
  the USA and Great Britain), `units: miles` or `units: km` in the stations file, or a
  switch in the header for one browser. `sdrdsp country` and `sdrdsp beacons` take
  `--units` ([docs/dashboard.md](docs/dashboard.md#kilometres-or-miles)).
- **Maidenhead locator** in the GPS, GNSS-SDR and rules panels, in the location form and in
  `sdrdsp country`. Commands that take a position from the stations file also take
  `--locator`.
- **ERP next to EIRP.** Where one country counts ERP and the other EIRP, the rules show
  both: `1 W ERP (1.64 W EIRP)`.
- **`one_rate: true` on an OpenWebRX+ station** gives all its bands the same sample rate.
  An Airspy then does not stop for 6 seconds at a change between a narrow and a wide
  band. Not yet run on a real Airspy
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#an-airspy-that-stops-for-6-seconds-between-bands),
  [#115](https://github.com/fantuznet/SDR-revival/issues/115)).
- **3D reception map: terrain to 200 km, and how a signal gets here from every
  place on it.** The land can be coloured by the way a signal takes on a band
  (direct, bent over ridges, reflected off a slope, scattered), by the bands that
  should be open, and by the echoes of the slopes around, for a home station, a car, a
  hand-held, a sensor or a mast. A click on the land shows the terrain cut and what
  FM, SSB and FT8 have left there on 6 m to 23 cm. A new view looks out from the
  antenna, and the picture can be moved over the land. Hills beyond 50 km now
  count for the sight lines too. One button downloads the terrain, about 150 MB in
  the Alps. Estimates from the shape of the land, not yet compared with stations
  on the air ([docs/reception-3d.md](docs/reception-3d.md#the-land-around),
  [#382](https://github.com/fantuznet/SDR-revival/issues/382)).
- **Transmitting abroad.** Limits now depend on the licence and on the country the
  box stands in, for Australia, Austria, Belgium, Canada, France, Germany, Great
  Britain, Italy, Liechtenstein, Luxembourg, the Netherlands, Spain, Switzerland and
  the USA. Where a regulator's text left a question open, the narrower limit stands. Abroad only what the home licence and the visited country
  both allow goes out, with the visitor's call (`F/HB9XYZ`, `VE3/HB9XYZ` in Toronto); nothing goes
  out where the licence is not accepted, at sea or in a country without rules. Other
  countries can be added as a file. Tested on simulated radios
  ([docs/countries.md](docs/countries.md)).
- **Rules where you stand**, a panel on the Ham radio page, and `sdrdsp country`: the
  bands and power of your licence here, what changes across the next border, and
  whether the GPS agrees with the saved position. Borders
  from OpenStreetMap, looked up in the box ([docs/countries.md](docs/countries.md)).
- **Regions for Italy, Germany, Austria, Spain, the United Kingdom and the USA.** Each
  one brings OpenWebRX+ profiles, suggested stations, notes on what may be received and
  passed on, and what a visiting amateur puts in front of the call
  ([docs/regions.md](docs/regions.md#built-in-regions)).
- **Receiving in the Americas, Asia and the Pacific.** With a region or licence country
  outside ITU Region 1 the ham, AM, airband and time-signal profiles, the quick starts,
  the APRS frequency and the band survey follow that region. Checked with made-up
  radios only ([docs/regions.md](docs/regions.md#the-band-plan-itu-regions-1-2-and-3)).
- **TX windows for your country.** `sdrdsp prop windows`, `sdrdsp spacewx` and the Ham
  info panel use the amateur bands of the licence country, abroad what both countries
  allow, or those of another one with `--country US`. For a country without a file they
  take the ITU region's bands and say so
  ([docs/propagation.md](docs/propagation.md#which-bands-it-looks-at)).
- **`sdrbox setup --callsign` and `--country`** write `licence:` and `regions:` and pick
  the APRS and ACARS frequencies of that country
  ([docs/regions.md](docs/regions.md#licence-country)).
- **Transmitter registers of the USA, Canada and Italy on the RF map.** The FCC's and
  ISED's lists are downloaded, AGCOM's FM, DAB+ and TV export and Ofcom's TV spreadsheet
  are imported by hand (`rfmap import agcom`, `ofcom`, `fcc`). A table says what is open
  in each country ([docs/rf-map.md](docs/rf-map.md#what-there-is-per-country)).
- **RF map: frequencies mapped on a broadcast mast in OpenStreetMap** are used instead
  of the whole band.
- **FM station finder in North America** reads station codes and programme types by the
  rules there and finds American stations by the code of their call sign.
- **Shift, tone and colour code of nearby repeaters**, where the directory says so:
  HearHam (download it once more), OpenStreetMap and new optional columns of the repeater
  CSV. **Austria's repeaters and beacons** come from the ÖVSV on a click or daily; for
  the other countries the page links to the owner's list, because none states a licence
  that allows a copy ([docs/ham-info.md](docs/ham-info.md#where-the-lists-come-from-by-country)).
- **Beacons on the Ham radio page**, and `sdrdsp beacons`: which of the 18 NCDXF/IARU HF
  beacons sends now on each band, with distance and bearing, and listed VHF to microwave
  beacons within 500 km ([docs/ham-info.md](docs/ham-info.md#beacons)).
- **Scan list**: the nearby repeaters as a CSV for CHIRP. Opened with the real CHIRP and run
  through its import for 515 radio models, not yet written into a radio. A repeater without a
  known input says so in its comment, because CHIRP can let a radio without an `off` setting
  transmit there ([docs/ham-info.md](docs/ham-info.md#scan-list-for-chirp)).
- **TDOA nodes from the Fleet pairing.** `sudo sdrbox fleet share --record` on a node lets
  the main box take short IQ recordings for a TDOA fix; in the nodes file `box = "attic"`
  replaces the address, the token file and the certificate. The key opens nothing else on
  the node, and `--record-only` pairs a node for TDOA alone. Files with `token_file` keep
  working, but that is the node's dashboard login: pair again to stop using it
  ([docs/wireguard.md](docs/wireguard.md),
  [#350](https://github.com/fantuznet/SDR-revival/issues/350)).
- **Fleet: what the other boxes hear, on the traffic map.** The layer *Heard by the other
  boxes (Fleet)* shows up to 300 positions of the last hour per box, asked for only while a
  map is open. The Fleet page and `sdrbox fleet status` also say which box runs an older
  version than this one; nothing is asked on the internet
  ([docs/fleet.md](docs/fleet.md),
  [#351](https://github.com/fantuznet/SDR-revival/issues/351)).
- **winget: each release prepares its three manifests**, on the summary page of the release
  run. `winget install` works only after a maintainer has submitted them
  ([docs/windows.md](docs/windows.md#winget),
  [#353](https://github.com/fantuznet/SDR-revival/issues/353)).
- **Setup program for Windows.** `sdrbox-windows-x64-<version>-setup.exe` installs SDR
  box without administrator rights, with Start menu entries, and can start the
  dashboard when you sign in. A newer one updates it, also while the dashboard
  runs, and leaves stations and recordings alone; the uninstaller asks before it
  deletes them. The zip stays for running it without installing. Not signed
  yet, so Windows warns at the first start
  ([docs/windows.md](docs/windows.md#install),
  [#352](https://github.com/fantuznet/SDR-revival/issues/352)).
- **Radio drivers on Windows without Zadig.** `sdrbox drivers install`, or
  **Radio drivers** in the Start menu, gives an RTL-SDR or a bladeRF the WinUSB
  driver that Windows brings along. The dashboard names a radio that still
  needs it. Checked with a made-up RTL-SDR in Windows' device list and one real
  one on Windows 11 ([docs/windows.md](docs/windows.md#radio-drivers),
  [#336](https://github.com/fantuznet/SDR-revival/issues/336)).
- **Aircraft on Windows.** An ADS-B station works there on all four radios. readsb has
  no Windows version, so sdrdsp decodes the signals (`sdrdsp adsb`) and the map page,
  the feed and the receiver comparison show them. Tested on made-up signals against
  dump1090, not yet on real aircraft ([docs/windows.md](docs/windows.md#aircraft)).
- **Find radios on Windows.** The dashboard no longer starts with the example's radios.
  Its button writes first stations for the radios that are plugged in, with the
  decoders that run on Windows.
- **APRS packets for other programs.** `kiss_port: 8001` or `agw_port: 8000` on an APRS
  station lets YAAC, APRSIS32 or Xastir read its packets from Dire Wolf over the
  network. Off by default
  ([sdrbox/README.md](sdrbox/README.md#aprs-packets-for-other-programs)).
- **`sdrbox serve --open`** shows the dashboard in the browser once it answers, or the
  one that runs already.
- **Fleet page: several boxes on one dashboard.** The main PC shows itself and
  every paired sdrbox (Raspberry Pi nodes, another PC): whether it answers,
  health, radios, temperature and load, what each station does and the newest
  decodes of all of them. A box that goes down raises the main box's alert.
  `sudo sdrbox fleet share` on a node prints a pairing code, `sudo sdrbox fleet
  join` on the main box takes it. The node decides whether the main box may only
  look or also start and stop its stations, and never hands over its login
  ([docs/fleet.md](docs/fleet.md)). Tried with simulated radios, not yet on
  real Pis.
- **DMR and TETRA networks across several radios.** A new **Networks across
  radios** panel on the Decoders page, and `sdrbox netwatch`, divide a network
  between the radios you pick. Some stay on the control channels, the others visit
  the channels those hand out and the neighbour cells and sites, and search the
  rest of the bands. The plan follows what the radios find, and there is one view
  per network that says who hears each channel. A `netwatch:` section starts it with
  the box. Tested on made-up networks,
  and with two real radios on TETRA
  ([docs/network-watch.md](docs/network-watch.md)).
- **The TETRA and DMR monitors count the channels a control channel hands out.** Only
  the channel is read, never who is called. CI jobs compare them with osmo-tetra and
  dsd-fme ([docs/tetra.md](docs/tetra.md), [docs/dmr.md](docs/dmr.md),
  [#355](https://github.com/fantuznet/SDR-revival/issues/355)).
- **`sdrdsp netwatch`** reads both systems with one radio and moves between band
  slices ([docs/network-watch.md](docs/network-watch.md#the-job-on-one-radio)).
- **The Airspy's ADS-B decoder installs also while GitHub's file server is down**: the
  installer then takes the same file, with the same checksum, from the repository.
- **Updates of the decoders built from source.** An update of SDR box builds readsb,
  AIS-catcher and acarsdec again when their version changed; before, a box
  kept the one from its first install. `sdrbox extras` and the **Host** panel
  name a decoder that is behind. A Raspberry Pi only says so, because building
  takes long there
  ([docs/platforms.md](docs/platforms.md#decoders-built-from-source),
  [#332](https://github.com/fantuznet/SDR-revival/issues/332)).
- **OpenWebRX+ bands start at the tuned gain.** The gain pinned or tuned for a
  radio and band now also reaches that band in OpenWebRX+. A new gain never cuts
  off a listener, and a gain changed in OpenWebRX+'s own settings stays
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#gain),
  [#330](https://github.com/fantuznet/SDR-revival/issues/330)).
- **`sdrdsp adsb-sync echoes`** finds aircraft that one of two receivers heard by a
  longer way than the straight line, from the arrival times, and says how much
  longer. This proves a reflection, which one receiver cannot. Tested on made-up
  flights ([docs/tdoa.md](docs/tdoa.md#prove-a-reflection),
  [#275](https://github.com/fantuznet/SDR-revival/issues/275)).
- **A weekly check for newer base images** of Raspberry Pi OS, Ubuntu and Debian
  opens an issue with the new file name and checksum
  ([image/README.md](image/README.md#updating-the-pins),
  [#322](https://github.com/fantuznet/SDR-revival/issues/322)).
- **The dashboard starts without radios.** On a new box it used to stay off until
  the first-boot setup found a radio. It now says **No radios found yet** and
  has a **Find radios** button that runs that setup, so nobody has to restart
  the box or log in over SSH ([docs/dashboard.md](docs/dashboard.md#no-radios-found-yet),
  [#326](https://github.com/fantuznet/SDR-revival/issues/326)).
- **Security updates install by themselves** on the Raspberry Pi OS image and on
  systems installed from the live stick, as they did on the Ubuntu image for
  the Pi: from the distribution's security archive only, and never with a
  restart of the box ([docs/security.md](docs/security.md#updates),
  [#325](https://github.com/fantuznet/SDR-revival/issues/325)).
- **`sdrbox firmware install --if-needed`** replaces this PC's bladeRF FPGA
  image only when it is missing or one that stops a bladeRF 1 receiving. It
  needs no radio plugged in, so the installers and images use it
  ([docs/firmware.md](docs/firmware.md#which-fpga-image-the-pc-loads)).
- **Demo website: measurements from real radios.** A new page shows where real
  antennas heard aircraft, on a map and in the dashboard's 3D view, the noise
  at every gain step of three kinds of radio, clock errors against DAB+, and
  the first TETRA, DMR, ACARS, APRS, sensor and FM receptions. Each figure is
  quoted from the docs, and a test compares them
  ([docs/demo-site.md](docs/demo-site.md#real-captures)).
- **`tools/site_capture.py`** makes a box's receptions and gain sweeps fit to
  publish: read-only, without position, times or identities, with the antenna
  drawn at a random spot. It refuses files that hold anything else.
- **`tools/site_capture.py waterfall`** exports a small picture of a real signal for
  the website: DAB+, FM broadcast and amateur beacons only, without frequency,
  day or time. The website shows such pictures once a box has recorded some
  ([docs/demo-site.md](docs/demo-site.md#a-picture-of-a-real-signal),
  [#315](https://github.com/fantuznet/SDR-revival/issues/315)).
- **Demo website: list of decoders** and how far each one is proven: on
  made-up signals, published recordings or a real radio.
- **Demo website: a tuner to try** on the Waterfall page, with a steady, a
  pulsed and a drifting signal.
- **Demo website: link previews** with a picture and a text for every page, an
  icon, and a page of its own for addresses that do not exist.
- **CI boots the Raspberry Pi images**, on an emulated Pi 3: file system
  growth, login from `sdrbox-credentials.txt` over SSH, services, setup wizard
  and dashboard. A real Pi is still untested.
- **CI boots the arm64 live images** in emulation: boot menu (also with Secure
  Boot) and live session. Before, it only looked inside them.
- **Fox hunt: bearings from a direction finder.** Name a KrakenSDR or a Doppler
  unit with the Agrelo serial format in the stations file, and the panel takes
  its bearings with one click or keeps taking them while you drive. Tested
  against stand-ins, not with a real unit
  ([docs/tracks.md](docs/tracks.md#bearings-from-a-direction-finder),
  [#288](https://github.com/fantuznet/SDR-revival/issues/288)).
- **Clock reference: read by itself.** A free HackRF or Airspy is read shortly
  after it is plugged in and when the panel opens, so the state is no longer
  unknown until someone presses **Probe** ([#292](https://github.com/fantuznet/SDR-revival/issues/292)).
- **Weather balloons: more makes and measurements.** The `radiosonde`
  experiment now also reads Graw DFM and Meteomodem M10 and M20 sondes, tested
  on published recordings of real balloons. The Vaisala RS41 gains humidity
  and pressure ([docs/inventions.md](docs/inventions.md#radiosonde),
  [#295](https://github.com/fantuznet/SDR-revival/issues/295)).
- **Weather balloons: where they land.** The map draws the expected landing of
  a balloon with its uncertainty, from the winds the balloon measured itself.
  Tested on made-up flights only
  ([docs/traffic-map.md](docs/traffic-map.md#weather-balloons),
  [#295](https://github.com/fantuznet/SDR-revival/issues/295)).
- **Transmit: look at the signal before it is sent.** The armed card shows the
  spectrum, a waterfall, the occupied width, the level and the relative power
  of the samples that would go to the radio, without opening it
  (`sdrdsp tx-test --preview`,
  [docs/transmit.md](docs/transmit.md#preview-the-signal),
  [#161](https://github.com/fantuznet/SDR-revival/issues/161)). A test keeps the
  images of the resamplers 80 dB below the signal
  ([#159](https://github.com/fantuznet/SDR-revival/issues/159)).
- **RF map: French and British transmitters.** `rfmap register
  fr-transmitters` reads every radio, TV and mobile site in France (the
  register has no power). `rfmap import ofcom` reads the FM and DAB+
  transmitters of the United Kingdom from the two files that Ofcom offers in
  the browser, with power, station names and RDS codes. The FM station finder
  uses those names and codes too
  ([docs/rf-map.md](docs/rf-map.md#official-registers),
  [#277](https://github.com/fantuznet/SDR-revival/issues/277)).
- **Aircraft map watch.** The ADS-B receivers panel and the health check warn
  when the map runs without the aircraft the box receives, or when its list
  stands still ([docs/adsb.md](docs/adsb.md)).
- **CI opens every OpenWebRX+ band of 15 radio setups in the pinned image** and
  fails when OpenWebRX+ ignores or refuses a setting.
- **CI decodes real aircraft messages (ACARS)**: the seven messages of
  acarsdec's own recording, as the IQ slice sdrbox gives it. Before, it only
  read silence.
- **Map: FT8 and FT4 stations heard by WSJT-X.** The map reads WSJT-X's
  `ALL.TXT`, also one file per month, from `/var/lib/sdrbox/wsjtx` (`--ft8-log`) and draws the stations that sent their locator, one square per
  locator, next to the WSPR spots
  ([docs/traffic-map.md](docs/traffic-map.md#ft8-and-ft4-spots)). Pointing
  anywhere in a square now names the stations in it.
- **TDOA panel: the street map under the nodes and fixes**, from the box's own
  tile cache, with a switch to turn it off ([docs/tdoa.md](docs/tdoa.md#hunt-mode-and-the-live-map)).
- **Kiosk: a real map.** Everything placed in the last hour with its course and
  trail on a dark street map, buttons for how far it reaches, and a tap on a
  marker for its details. Before, only plain APRS and slow aircraft positions
  were shown ([docs/kiosk.md](docs/kiosk.md)).
- **Transmit: beacons.** The Transmit page can send a CW text or an APRS packet
  again every few minutes, for up to 4 hours after each confirmation with the
  callsign. Off until the stations file allows it. Every transmission is checked
  again, recordings and scheduled runs go first, and **STOP** ends it. It runs
  unattended, for up to 30 days, only when the stations file names your
  notification to the regulator. A radio of the box can listen first
  (`sdrdsp listen`), so that the beacon waits while somebody uses the channel.
  Not yet tried on the air
  ([docs/transmit.md](docs/transmit.md#repeat-it-a-beacon),
  [#161](https://github.com/fantuznet/SDR-revival/issues/161),
  [#340](https://github.com/fantuznet/SDR-revival/issues/340)).
- **`scripts/airspy-report.py`** reads from OpenWebRX+'s detailed log whether a stalled
  Airspy stream followed a start, a change of band or a change of sample rate, and
  counts the stalls that nothing explains. Before, those times had to be written down
  by hand ([docs/airspy-report.md](docs/airspy-report.md#reading-the-result),
  [#115](https://github.com/fantuznet/SDR-revival/issues/115)).
- **GitHub links on the demo site.** Open the repository directly from a
  dashboard replay or the 3D coverage viewer. The kiosk keeps both links
  and the playback controls visible on a phone.

### Changed

- **The country whose frequencies count is found in one way everywhere**: the first of
  `regions:`, else the country of the saved position (at sea the nearest one within 300 km),
  else that of `licence:`. A Swiss box in Tokyo without `regions:` listened on European
  frequencies there. A new position changes nothing on a running box: the new country counts
  from the next start, and the dashboard says so. `sdrbox regions` and the Ham info panel say
  which country it is and why ([docs/regions.md](docs/regions.md#whose-frequencies-count)).
- **FM broadcast has the band of the country everywhere**: 76-99 MHz in Japan, 76-108 MHz in
  Brazil, from 87 MHz in the rest of Asia and the Pacific, in the OpenWebRX+ profiles, the
  antenna survey, the Ham info panel and the gain kept for the band. A gain measured in Japan
  below 87.5 MHz is measured once more.
- **No PMR446 in Japan, Australia, New Zealand and China**: the OpenWebRX+ profile and the noise
  band are gone there. A station that names it (`profiles: [pmr446]`) keeps it, with a warning.
- `sdrdsp bench` measures signal that is missing without a report (`lost_s`), and
  `sdrbox bench` fails on it.
- **Callsign log: the place of an APRS object is no longer that of the station that sent it**,
  nor is that of a packet passed on for another station. The Map and Tracks did so already
  ([docs/dashboard.md](docs/dashboard.md#callsign-log)).
- **RF map: a cell stands for its whole area.** Lines, railways and plants count by their
  average over the cell and no longer by the level at its middle, so a line does not fall
  between the cells. The upper end is the loudest spot of the cell. The map centre and the
  strip of bands keep the distance from that very spot, and quiet places count the louder of
  the two ([docs/rf-map.md](docs/rf-map.md#what-a-cell-stands-for)).
- **RF map: large substations and solar plants count from their outline**, not from a point in
  the middle. Sites with several parts need a new download once: the panel says how many
  there are on the map
  ([docs/rf-map.md](docs/rf-map.md#power-lines-railways-and-plants)).
- `sdrbox_stream_overflows_total` counts overflows, no longer output lines. The live
  spectrum counts there too, as `station="spectrum view"`.
- `/api/messages` and its CSV export take `box=`. Without it they answer as before, with this
  box's own messages.
- **`sudo sdrbox setup` over an existing stations file keeps it.** It adds new radios and
  stations and leaves the rest as it is: `licence:`, `regions:` and every other section, radio
  settings (gain, ppm, bias tee, clock, converter), your own and edited stations, comments. The
  diff comes with a list of what is new, changed or goes. A radio that is not plugged in stays
  with its stations and a warning, and goes only after an answer in the terminal, never with
  `--yes`. A file with a mistake is not written over
  ([sdrbox/README.md](sdrbox/README.md#running-setup-again),
  [#375](https://github.com/fantuznet/SDR-revival/issues/375)).
  When the dashboard or an editor changes the file while setup asks, setup writes nothing and
  says so. A link stays a link, and a file from Windows keeps its line ends.
- **Edits from the dashboard keep the comments of the stations file.** Only a file with shared
  parts (`&name`, `<<:`) is still written anew when an edit touches them
  ([docs/dashboard.md](docs/dashboard.md)).
- **Experiments listen on the frequencies of your country**: APRS, handhelds, the ISM
  census, DMR, TETRA, VLF and FM. One that makes no sense there, such as PMR446 in the USA,
  says why and does not start. `--country JP` sets it, `--freq` still wins. Checked without a
  radio ([docs/inventions.md](docs/inventions.md#in-another-country)).
- **TX windows show the bands of your licence class** and name it; without one every class
  counts, and that is said. 4 m is planned where the country opens it. The transmit check is
  unchanged ([docs/propagation.md](docs/propagation.md#which-bands-it-looks-at)).
- In ITU Region 3 the quick starts for 868 MHz and the 915-928 MHz profile are gone where no
  source says that sensors are there.
- **FM station finder: the band follows the country.** From 76 MHz in Japan (to 99 MHz) and
  Brazil, from 87 MHz in the rest of Asia and the Pacific, taken from the box's position,
  `regions:` or `--set country=JP`. Codes are read for the part of the world the box is in.
  Tested on made-up bands ([docs/inventions.md](docs/inventions.md#fm-stations),
  [#374](https://github.com/fantuznet/SDR-revival/issues/374)).
- **RF map: mapped masts outside Europe and North America** count on the TV and mobile bands
  of their country, or on those that their ITU region shares. Where nobody knows the bands a
  mast has none. Earlier imports are put right when the map is made
  ([docs/rf-map.md](docs/rf-map.md#which-bands-a-mapped-mast-is-on),
  [#374](https://github.com/fantuznet/SDR-revival/issues/374)).
- **AGCOM's export** is read with the columns that AGCOM's guide shows as well, and as .xlsx.
- The FM stations panel names the registers that its transmitters come from.
- **RF map: noise of railways, substations, wind turbines, solar plants and lines below
  200 kV** follows published levels in place of a guess: measurements for lines and
  railways, emission limits less 15 dB for substations from 76 kV, wind turbines and solar
  plants. All of these now count for much more on short wave: at 7 MHz and 30 m some 20 to
  50 dB. Smaller substations are still a guess. Checked against the published points, not
  beside a known source ([docs/rf-map.md](docs/rf-map.md#power-lines-railways-and-plants),
  [#347](https://github.com/fantuznet/SDR-revival/issues/347)).
- **RF map docs** say what one solar roof measured before and after its repair, and why
  roofs have no layer ([docs/rf-map.md](docs/rf-map.md#rooftop-solar),
  [#279](https://github.com/fantuznet/SDR-revival/issues/279)).
- The Transmit page asks again for the open bands once an hour, so that a page left open
  shows a limit that has changed.
- **Beacons stay off calling and emergency frequencies** of the country the box is in.
  This is checked when a beacon is armed and before each transmission. It needs an sdrdsp
  of the same version: with an older one every beacon is refused
  ([docs/transmit.md](docs/transmit.md#repeat-it-a-beacon)).
- **Transmit checks are stricter.** The callsign must fit the licence whose limits are
  used (HB3XYZ needs `licence = "CH-HB3"` in the TX band file), the Transmit page asks to
  arm again after the position changed, and a position that is saved but cannot be read
  stops transmitting ([docs/transmit.md](docs/transmit.md#limits)).
- **An edited `location:` counts as soon as the stations file is loaded again**, not only
  after a restart of sdrbox.
- **Callsigns are matched to a country worldwide**, from the ITU prefix table. A visitor's
  call names both sides: F/HB9XYZ is France with a Swiss licence.
- **RF map: mapped TV and mobile masts in the United States and Canada** use the bands of
  these countries.
- **Speed check: software Vulkan is held to earlier runs on the same processor.** The limits
  stay as they were. Unchanged code no longer fails on a slower runner, and code at half the
  speed still does, now also on the fast ones
  ([docs/benchmarks.md](docs/benchmarks.md),
  [#345](https://github.com/fantuznet/SDR-revival/issues/345)).
- **Windows zip: half the size**, 344 MB instead of 713 MB, and about 1 GB unpacked
  instead of 2.3 GB. Parts of GNU Radio's packages that nothing here uses stay out.
- **Raspberry Pi image** built on Raspberry Pi OS of 24 December 2026, and the
  USB installer on Debian 13.8.
- **Live images** find other machines by their `.local` name (`libnss-mdns`).
- **Image test builds** also run when the component table, the package lists or
  the packaging change, and a release starts the USB installer's test build
  again (it had stopped with 0.22.0).
- **Scans for FM stations and DMR and TETRA networks are faster**, with the
  same results: 3 s of the FM band at 10 MS/s takes 2.1 s to read instead of
  4.3 s, 2.5 s with 32 DMR channels 1.4 s instead of 4.8 s
  ([docs/benchmarks.md](docs/benchmarks.md#scans-of-a-whole-band)).
- **Message log: a search no longer holds up anything else.** Searches and
  panels read the database beside the decoders that write to it, instead of
  taking turns with them, and the live status keeps the message count instead
  of counting every second. A search for a common word in a million messages
  takes 0.08 s instead of 1.8 s, a callsign prefix 0.04 s instead of 0.27 s.
- **RF map: registers** no longer load a whole country into memory for one
  map: transmitters are picked while the file is read.
- **Demo website: new front page** with pictures of the maps, calibration,
  decoders, experiments and tools, taken from the site itself at every build.
- **Docs: what the radios really received** is now on record: ACARS, APRS,
  433 MHz sensors and FM station names came in on real radios, some
  experiments ran and found nothing yet
  ([docs/support-levels.md](docs/support-levels.md#decoders-on-real-signals)).
- **Demo website: every panel of the dashboard replay has something to show.**
  The recording now starts from a made-up day of traffic and an owner's first
  evening (antenna surveys, calibrations, a GPS fix, a fox hunt). The replay
  gains the Map, Transmit and touch-screen pages, a running live spectrum and
  working self-tests, and its clock stays at the moment of the recording.
- **OpenWebRX+ 1.2.134.** It stops received sensor and Meshtastic messages from
  putting their own code into the web page.
- **OpenWebRX+ bands fit each radio.** `gain:` and `gain_stages:` mean the same
  as in every other station, `ppm:` works on every radio, an Airspy Mini gets
  its own sample rates, `rate:` caps the bandwidth, and radios on another
  computer get only the bands they can tune. APRS, ACARS, DAB+ and ADS-B bands
  open with their decoder on
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md)).
- **Gain on an Airspy** is a step from 0 to 21 in sdrdsp's receivers, spectrum
  and experiments too, as it was in the stations
  ([docs/gain.md](docs/gain.md#an-airspy-has-no-gain-in-db)). The same now holds
  for the noise checks, the antenna survey, the DAB+ calibration, TDOA captures
  and `sdrdsp bench`: at 15 they left the last stage at 0 and measured the
  radio's own converter. Results name the stages they were taken with, and older
  Airspy results are no longer compared with new ones
  ([#331](https://github.com/fantuznet/SDR-revival/issues/331)).
- `sudo ./scripts/01-install.sh` also updates the aircraft map where it runs.

### Fixed

- The live spectrum read past every overflow without a word and put the samples on both
  sides of a gap into one FFT ([#363](https://github.com/fantuznet/SDR-revival/issues/363)).
- A radio's overflow marks (`O`) hid what a station printed next: a decode was lost, a
  working receiver was stopped as stalled because its heartbeat was not seen, and a long
  run of marks stopped the station.
- A power sweep for `sdrdsp invent live` measured across a gap. It now starts that step again.
- `sdrdsp tdoa` waited for ever for a radio that sends nothing. It now ends after 5 seconds.
- **A beacon could transmit after a check that missed part of the signal.** `sdrdsp listen`
  accepted a capture with a fifth of its samples missing. Any loss now counts as "could not
  listen", and the turn is left out ([docs/transmit.md](docs/transmit.md#repeat-it-a-beacon)).
- `sdrdsp tdoa` took a recording with a gap that the driver kept quiet about: a wrong position
  without a warning. It now checks each recording against the clock and the driver's time
  stamps, and refuses it ([docs/tdoa.md](docs/tdoa.md#when-samples-are-missing)).
- `sdr-record` with `rtl_sdr` and more than 2^31 samples recorded a wrong length: refused now.
- Setting the position on a new box before its first radio was found made the packaged example
  count as your own file (with `--allow-edit`, so always on Windows), and "Find radios" then
  kept the example's radios. Without `--allow-edit` the example's radios showed up on the page.
- `sdrbox setup` without `sudo` ended in a traceback after the last question.
- `sudo sdrbox setup` dropped `licence:`, `regions:` and other sections, and without `licence:`
  the box refuses to transmit ([#375](https://github.com/fantuznet/SDR-revival/issues/375)).
- Calls with a slash (`F/HB9XYZ`, `HB9XYZ/P`) open in the callsign log, also behind a proxy that
  decodes `%2F`. The same for stations, radios, schedules and boxes with a slash in their name
  ([#375](https://github.com/fantuznet/SDR-revival/issues/375)).
- The dashboard refused every edit of a station when the file has a satellite schedule and only
  the dashboard knows the position.
- **Broadcast FM sounded dull in Europe**: `sdrdsp rx` took the treble down with the American
  75 µs everywhere. It is 50 µs now, and 75 µs in the USA, Canada, Mexico, South Korea and
  others. On a made-up station the level at 10 kHz went from -4.5 dB to -1.2 dB
  ([docs/regions.md](docs/regions.md#broadcast-fm-treble)).
- **OpenWebRX+ in 75 µs countries** gets `wfm_deemphasis_tau` for sdrbox's own radios.
- **RF map: a transmitter list with several programmes on one mast** kept only the last one.
- **FM station finder: islands far out** (the Canary Islands, the Azores, Madeira, Hawaii, the
  French overseas parts) no longer count as hundreds of kilometres from their own country.
- **APRS stations at 9 degrees east stood at 132 degrees east.** Dire Wolf prints control
  characters as text (`<0x1c>`), and Mic-E positions are full of them. Position, speed, course
  and symbol of such stations were wrong: at 9 degrees east, at a speed of 0 or a multiple of
  10 knots, and in some other cases. The map and the callsign log also correct packets
  they already have. Found with
  made-up stations through the real Dire Wolf 1.7.
- **Tyre sensors of other people's cars were shown on the Sensors panel.** rtl_433 names them
  after the car (`Toyota`, `Schrader`) and says TPMS only in the type, which the panel did not
  read: 19 of 21 kinds got through the filter. The panel also reads more of rtl_433's names
  for gusts, energy, light, UV, fine dust and battery level
  ([docs/dashboard.md](docs/dashboard.md#sensors-panel)).
- **WSPR: calls in angle brackets** in WSJT-X's log were left out. They are on the map now and
  reach WSPRnet. A log that another program was writing to could read as empty for one refresh.
- **WiGLE exports lost networks** whose name holds a character that Python takes for a line
  end, and a damaged file ended in a traceback. Checked against the app's own CSV code
  ([#276](https://github.com/fantuznet/SDR-revival/issues/276)).
- **The WiFi count with `iw` gave up among many WiFi 6 and 7 networks**: their description is
  longer than the 1 MiB that was read. It is 16 MiB now.
- The note on listening in Spain names the right article: 106 (15) of Ley 11/2022.
- **One decode with a value that is no number made the message log fail** (HTTP 500), until it was
  deleted by age. Such a value is empty now, also in messages that are stored already.
  The same for a decode with lists thousands deep or a number with hundreds of digits.
- A clean-up of `messages.db` that met another process writing could leave the store refusing
  every message until sdrbox started again.
- **Annotations and comparisons of a run whose messages were deleted** were made from the rest
  as if it were whole. They say so now.
- The editor took a name with a line break at its end.
- **A station with a slash in its name could not record**: `sdr-record` and `sdrdsp record` looked
  for a folder of that name. The file's name has a `-` there now, as with a schedule.
- **Decodes per minute** in the comparison of two live runs that overlap only in part were too
  low: they count the shared time now, as the decodes do.
- The antenna survey reads older Mic-E packets again, as the map does.
- **RF map: quiet places with the same score** come in a useful order: least noise from a line
  nearby first, then the nearest.
- An OpenWebRX+ station that names a band which its country does not have lost the whole radio
  ("unknown profile").
- **RF map: the noise floor on VHF and UHF was up to 4.8 dB too high**, because "no line" and
  noise below thermal noise counted as strong as thermal noise. Thermal noise is now in the
  sum once. Galactic noise follows ITU-R P.372 also between 7 and 30 MHz, which makes the
  quietest places on 20 m some 3 dB noisier ([docs/rf-map.md](docs/rf-map.md#the-noise-floor)).
- **RF map: a line mapped in pieces or with several tracks** counts once and not once per piece,
  and maps with many lines are calculated faster: a dense made-up region took 1.7 s in place
  of 7.9.
- **Windows: long output of other programs was read far too slowly**: in a test 7 MB took more
  than 20 seconds.
- The tests could load an installed `sdrdsp` or `sdrbox` instead of the one of their checkout
  ([#385](https://github.com/fantuznet/SDR-revival/issues/385)).
- **The aurora advice** of the TX windows says "to the south" in the southern hemisphere.
- **A recording that was stopped early lost its description file** (`.sigmf-meta`), and
  other programs could then not open it. A satellite pass that the scheduler ended a
  second too soon was enough. `record-iq.sh` now writes it first.
- **`sdrdsp country` without a saved position** stopped with a Python error.
- **`sdrdsp prop profile` counted the Earth's curve twice for troposcatter**, so paths
  far over the horizon looked worse than they are: about 13 dB too much loss at
  200 km. The terrain cuts of the 3D reception map used the same sum
  ([docs/propagation.md](docs/propagation.md#what-the-loss-model-does)).
- **Networks across radios keeps to the bands you choose.** A DMR watch after a TETRA one
  left a radio on the TETRA channels heard before, for up to a day. The bands limited only
  the search. Now they decide every visit; a traffic channel outside them is still
  visited when a control channel inside them hands it out
  ([docs/network-watch.md](docs/network-watch.md#what-each-radio-does),
  [#379](https://github.com/fantuznet/SDR-revival/issues/379)).
- **A running radio takes a new plan, frequency or trial gain.** The panel showed the new
  settings, but the program kept running with those it was started with. So the network
  watch never moved a radio after its start, **Listen** on another frequency (DMR, TETRA,
  pagers) stayed on the old one, and `refine: explore` never tried its gain. The program is
  now started again when something changed. A recording is not cut for a gain trial
  ([#396](https://github.com/fantuznet/SDR-revival/issues/396)).
- **Networks across radios counts a radio again after a satellite pass** or another
  scheduled run. Before, it listened on with its old part, and the others took that part
  over as well. A watch that you stop during the pass now stays stopped
  ([docs/network-watch.md](docs/network-watch.md#start-it),
  [#397](https://github.com/fantuznet/SDR-revival/issues/397)).
- **The search of Networks across radios has no gaps between its slices.** With an RTL-SDR
  strips of 2.5 or 5 kHz between two slices belonged to neither. They lie where the radio's
  filter falls off, so a channel there was heard less well rather than missed
  ([#399](https://github.com/fantuznet/SDR-revival/issues/399)).
- **TETRA traffic is the share of all looks in the period**, no longer of the last 2.5
  seconds: a channel that was busy in three looks out of four read 0 % between two calls
  ([#380](https://github.com/fantuznet/SDR-revival/issues/380)).
- **The GNU Radio transmit flowgraphs and gadgets** identify as a visitor abroad too.
- **APRS on an Airspy, HackRF, bladeRF or edge node was far too loud for Dire Wolf.** A
  normal packet read 150 to 200 on its scale (about 50 is ideal), louder ones were clipped,
  and its warning between level and packet cost most packets their audio level. They read 38
  to 63 now, so levels of older messages are not comparable. The level also survives the
  longer warning of Dire Wolf 1.8. Measured with made-up signals
  ([docs/tracks.md](docs/tracks.md#aprs-and-pager-levels),
  [#313](https://github.com/fantuznet/SDR-revival/issues/313)).
- **TDOA node check: a slow secure connection looked like a wrong clock.** It timed the
  connection and TLS too, so a PC with Windows could report a node as "clock +40 ms from
  this PC" and not ready. It times only the question itself now, and the node says how long
  it took to read its clock.
- A call with `M/` or `MM/` in front stands in England or Scotland; D2 calls are Angolan.
- The notes for Switzerland no longer say that OFCOM calls broadcasts free to receive. It
  names CB, amateur radio and, as an exception, aeronautical radio.
- `licence: {country: NO}` is Norway, although YAML reads a bare `NO` as "false".
- **CI leaves a package mirror that is only slow.** Downloads have a time limit, unpacking has
  none, and the fallback mirror now also works on GitHub's own runners, where it never did
  ([docs/testing.md](docs/testing.md),
  [#357](https://github.com/fantuznet/SDR-revival/issues/357)).
- **CI: the GPS check uses the whole recording** and shows GNSS-SDR's own words when it finds no
  position; then it runs once more and says so
  ([#362](https://github.com/fantuznet/SDR-revival/issues/362)).
- **CI: the emulated Pi gives udev more time**, so Ubuntu's `netplan-configure.service` no longer
  ends as failed there. The image is unchanged
  ([docs/raspberry-pi.md](docs/raspberry-pi.md#not-tested-yet),
  [#343](https://github.com/fantuznet/SDR-revival/issues/343)).
- **Recordings from an Airspy never started** when sdrbox gave the radio's serial number:
  `airspy_rx` wants `0x` in front of it. Satellite passes on an Airspy recorded nothing.
  The schedule called such a run "done"; it now says "failed", with the exit code
  ([#365](https://github.com/fantuznet/SDR-revival/issues/365)).
- **3D reception map, from the first look at a real box.** `sdrbox reception --height`,
  `--at` and `--spots` without `sudo` said that the terrain tiles were missing, although
  the box had them; they ask for `sudo` now. A direction with weak signals from far enough
  no longer reads "reaches 85 km where 72 km is possible"
  ([#274](https://github.com/fantuznet/SDR-revival/issues/274)).
- **The Airspy's automatic gain stopped far too low.** It took the noise of the
  Airspy's own VGA for the antenna's and stopped at linearity step 6, where an R2
  heard no APRS in eight minutes. At step 17 it heard as much as a HackRF beside it. The
  tuner now measures the radio's own noise and goes on until that is a tenth of the
  floor. Airspy results of the older tuner are measured again, and no longer reach
  OpenWebRX+'s bands ([docs/gain.md](docs/gain.md#an-airspys-own-noise),
  [#358](https://github.com/fantuznet/SDR-revival/issues/358)).
- **Windows: Ctrl-C ends the dashboard also after an APRS station has run.** The
  station's shell had the dashboard's window as its input, switched Ctrl-C off there
  and was ended before it could switch it on again. Stations no longer get that
  input. Found with a real RTL-SDR.
- **Windows: closing the live spectrum frees the radio.** Only a helper program was
  ended, sdrdsp behind it kept receiving, and every station then said that the
  radio was held. sdrdsp is now started without that helper, also for the transmit
  page, replays and `sdrbox bench`. Found with a real RTL-SDR.
- **Windows: APRS packets show up at once.** Dire Wolf kept its text until 4 KB had
  come together, so on a quiet channel a packet came hours late, or never when the
  station was stopped before
  ([docs/windows.md](docs/windows.md#samples-for-the-decoders)).
- **USB errors are not reported as 0 where nobody counts them.** Without a kernel log,
  as on Windows, `/api/status` says `null` and `/metrics` leaves the counter out.
- **APRS stations no longer open network ports.** Dire Wolf offers its frames on
  ports 8000 and 8001 to everyone who reaches the computer unless told not to.
  sdrbox does not use them, so they are off now, on Linux too. A station opens them
  again for other programs with `kiss_port` or `agw_port` (see Added).
- **Windows Firewall no longer asks about AIS-catcher and Dire Wolf.** The ship map
  is only for the PC itself there, like the dashboard.
- **Windows: APRS works in a long folder.** Dire Wolf cut the path of its settings
  file after 99 letters and did not start.
- **Windows: a station can be stopped again.** rtl_433 takes the Ctrl-Break that
  stops a station as "next frequency". It kept the radio, so the station stayed
  in "stopping" and no other could start, and it went on after Ctrl-C in the dashboard's
  window. All programs of a station now sit in a Windows job object and end
  with it. Found with a real RTL-SDR.
- **Windows: all files are in one folder.** The message and reception databases
  were in `C:\var\lib\sdrbox`. They move to the data folder at the next start. Space
  weather, terrain, orbital elements and Linux paths written in the stations file
  are there too.
- **Windows: stations can be edited** on the dashboard from the first start. The folder
  for the backups was missing.
- **Windows: a radio in use is no longer "not plugged in".** Only one program can open
  a radio there, so SoapySDR leaves it out. sdrbox now finds it in Windows' device
  list and says that another program has it. The status page has the free disk space, and
  no longer complains about a kernel log.
- **Prometheus example** in [docs/monitoring.md](docs/monitoring.md#prometheus-and-grafana)
  asked the packaged dashboard over plain HTTP, which it does not speak. It now
  uses HTTPS with the box's certificate.
- **`apt purge sdrbox`** left the dashboard's login token in `/etc/sdrbox`. It now
  goes too, with the keys of paired boxes.
- **Boot test of the arm64 live images:** installing Ubuntu in emulation no longer
  stops after 15 minutes without a word. The test sets the limit and the image
  says on the console when it is over
  ([#341](https://github.com/fantuznet/SDR-revival/issues/341)).
- **bladeRF x115 on the live and Raspberry Pi images, and after
  `01-install.sh`:** they carried the distribution's FPGA image v0.14.0, which
  stops a bladeRF 1 receiving within a second (issue 256). They now install a
  checked one that keeps receiving, and the installer no longer calls the bad
  one OK. On a box or image from 0.23.0 or earlier, run
  `sudo sdrbox firmware install bladerf-hosted --size x115` once.
- **Ubuntu image for the Raspberry Pi** has its network on the first boot. The
  image left the network service off, so the box stayed unreachable until a
  restart ([#338](https://github.com/fantuznet/SDR-revival/issues/338)). With
  the 0.23.0 image, switch the Pi off and on once after about ten minutes.
- **Raspberry Pi OS image:** SSH no longer greets with "SSH may not work until a
  valid user has been set up".
- **SD-card mode** says that security updates install by themselves only where
  `unattended-upgrades` is there.
- **Fox hunt** no longer fails with a server error once the box has logged a
  TDOA fix; the fixes near the fox's frequency are listed as intended.
- **Ham info** shows how many APRS packets the log holds instead of
  `[object Object]`.
- **DAB+ clock check: a steady tone no longer passes for an ensemble** or pulls
  the result of a real one. If the strongest channel gives no usable result,
  the scan tries the next two, and a message names the tone's frequency ([#301](https://github.com/fantuznet/SDR-revival/issues/301)).
- **Failed calibrations** leave one line with the reason in the service log
  ([#306](https://github.com/fantuznet/SDR-revival/issues/306)).
- **Radio self-test** (`radio-check`) can pass on a healthy radio. It refuses a
  station with sound instead of measuring it, no longer counts the normal DC
  spike of a HackRF or bladeRF as a fault, says `unknown` when the carrier is too
  weak to tell, and in a live run tunes beside the 100 MHz reference instead of
  onto it. Tested on made-up signals
  ([docs/inventions.md](docs/inventions.md#radio-check),
  [#313](https://github.com/fantuznet/SDR-revival/issues/313)).
- **RF map: Austrian stations** listed under two names no longer show both,
  which kept the FM station finder from matching them by name.
- **RF map: noise of high-voltage lines** follows the published corona formula of
  CISPR TR 18-3 instead of a guess that was about 40 dB too low at 1 MHz. A 380 kV
  line now shows beside the pylons on medium wave, 160 m and 80 m, and falls off
  within a few hundred metres
  ([docs/rf-map.md](docs/rf-map.md#power-lines-railways-and-plants),
  [#333](https://github.com/fantuznet/SDR-revival/issues/333)).
- **RF map docs** no longer say that power lines dominate on short wave, and say
  that towns are noisier there than the model's curves
  ([docs/rf-map.md](docs/rf-map.md#layers),
  [#279](https://github.com/fantuznet/SDR-revival/issues/279)).
- **Architecture drawing** no longer says that the box never transmits:
  transmitting is off by default and has a guard, but it exists.
- **Demo website:** the front page opens with a real antenna in 3D, its
  pictures show one chart or a few values large enough to read, and on a phone
  they stand in rows to swipe
  ([#316](https://github.com/fantuznet/SDR-revival/issues/316)). The GNSS-SDR
  panel of the dashboard replay shows the recorded fix instead of empty fields
  ([#317](https://github.com/fantuznet/SDR-revival/issues/317)).
- **Demo website:** the overview no longer calls all its places made up, and
  the fuzzer experiment says that the two bugs it finds are planted.
- **Weak signals on an Airspy.** With the default gain in sdrdsp, OpenWebRX+
  and rtl_433 its last amplifier stage stayed at zero, so weak signals were
  lost. All three stages are set now. On an Airspy R2 weak DAB+ signals came in
  clearly better ([#329](https://github.com/fantuznet/SDR-revival/issues/329)).
- **Weak sensors on 433 and 868 MHz.** rtl_433 ignored every sensor below 6 % of
  full scale; it now follows the noise level on every radio, not only on a
  bladeRF. On an Airspy or a HackRF it also gets a 250 kHz slice instead of the
  whole band, and decodes signals about 12 dB weaker (measured on made-up
  sensors). On real radios it heard twice as many messages on an Airspy R2 and
  four times as many on a HackRF One. `rate:` on the station brings the whole band back
  ([docs/architecture.md](docs/architecture.md#which-radio-runs-which-decoder)).
- **Sensors and ships on Windows, on every radio.** rtl_433 and AIS-catcher read samples
  from another program as text there and stopped at once. They now get them
  through a named pipe, so sensors work on a bladeRF, weak sensors on an Airspy
  or a HackRF, ships on a bladeRF, and the live sensor census. Checked by decoding
  made-up signals ([docs/windows.md](docs/windows.md#samples-for-the-decoders)).
- **The Windows launcher** takes `--simulate demo`, as its guide said, and opens the
  browser when the dashboard is ready instead of before.
- **WiFi count of the RF map** no longer takes the card's old list for a new one.
  `nmcli` shows the old list without a word when a service asks for a scan. The
  panel now says so, and refuses a list with only the box's own network
  ([docs/rf-map.md](docs/rf-map.md#let-the-card-look-again),
  [#276](https://github.com/fantuznet/SDR-revival/issues/276)).
- **Kiosk map**: 50 aircraft are drawn about three times faster, because trail points
  that fall on the same pixel are left out
  ([#337](https://github.com/fantuznet/SDR-revival/issues/337)).
- **ADS-B in OpenWebRX+ on a bladeRF or HackRF** no longer has the radio's own DC
  offset in its channel: the band samples faster, with the centre beside it. A
  bladeRF 1 also removes the offset before a recording with `sdr-record`. Both
  tested without a radio
  ([docs/bladerf.md](docs/bladerf.md#why-decoders-tune-beside-the-signal),
  [#268](https://github.com/fantuznet/SDR-revival/issues/268)).
- **OpenWebRX+ on a HackRF** tunes beside the signal, away from the radio's own
  spike in the middle.
- **Merged ADS-B** recovers faster after a crash that follows a long good run.
- **Docs:** OpenWebRX+ does have a TETRA mode, its digital voice modes need a
  voice chip, and ADS-B runs in readsb, not in OpenWebRX+.

## [0.23.0] - 2026-12-25

[SDR box v0.23.0](docs/releases/v0.23.0.md) keeps a bladeRF 1 receiving,
checks the 10 MHz of a GPS clock against DAB+ transmitters, and adds weather
balloons, FM stations by name and a GPS interference watch.

### Added

- **GPS clock check against DAB+.** The Clock reference panel and `sdrbox
  clock` now show what each radio measured against a DAB+ transmitter, and
  whether that fits the 10 MHz reference: follows it, fits but proves nothing,
  or does not follow it. **Measure** takes a new reading on a free radio, with
  the elapsed time and a way to cancel. A result from before the radio was
  plugged in again no longer counts. `sdrbox calibrate ppm` takes `--gain`
  ([docs/clock-reference.md](docs/clock-reference.md#is-the-10-mhz-right-measure-it-against-dab)).
- **TETRA networks: neighbour cells and security class.** The monitor reads
  the list of neighbour cells that a network broadcasts to every radio (main
  carrier, location area, load), so one receiver sees the layout of the whole
  network. It also names the security class a cell offers (1, 2 or 3) and
  whether radios must authenticate. Still no addresses, messages or voice
  ([docs/tetra.md](docs/tetra.md#neighbour-cells),
  [#201](https://github.com/fantuznet/SDR-revival/issues/201),
  [#202](https://github.com/fantuznet/SDR-revival/issues/202)).
- **DMR networks: neighbour sites and vendor systems by name.** A Tier III
  control channel tells its radios about other sites and sometimes sends the
  channel plan. The scan and the live monitor now list those sites, with
  their frequency where the plan was heard. Capacity Plus, Connect Plus and
  XPT are named instead of only "vendor signalling". Still no addresses,
  messages or voice ([docs/dmr.md](docs/dmr.md),
  [#238](https://github.com/fantuznet/SDR-revival/issues/238),
  [#237](https://github.com/fantuznet/SDR-revival/issues/237)).
- **RF map: find a place by name.** Type a name under **Go to** in the spot
  picker, press Enter and then **Search for this name**. The box asks
  OpenStreetMap's Nominatim, which gets the name and not the box's position
  ([docs/dashboard.md](docs/dashboard.md#surveying-another-spot),
  [#278](https://github.com/fantuznet/SDR-revival/issues/278)).
- **RF map: Austrian radio and TV transmitters** from the regulator's open
  data, with real frequencies and powers, next to the Swiss registers
  ([docs/rf-map.md](docs/rf-map.md#official-registers),
  [#277](https://github.com/fantuznet/SDR-revival/issues/277)).
- **Weather balloons.** `sdrdsp invent live radiosonde` finds every Vaisala
  RS41 radiosonde in a slice of 400-406 MHz and reads its position, height,
  climb, wind and temperature. The balloon moves on the Map and stands in
  Tracks. Tested on published recordings of real balloons. Encrypted military
  sondes are named as such and not opened
  ([docs/inventions.md](docs/inventions.md#radiosonde)).
- **FM stations by name, and distant reception.** The new **FM stations** panel
  (Spectrum & RF page) lists each station with its country and distance, from
  its RDS signal and the transmitter registers. Stations from far away come
  first, so a radio left on shows when the band opens
  ([docs/dashboard.md](docs/dashboard.md#fm-stations-panel)).
- **GPS interference watch.** Aircraft report how good their own GPS is. The
  new **GPS interference** panel (Tracking page) shows where and when that
  accuracy collapses, from the aircraft the box already stores, without another
  radio ([docs/dashboard.md](docs/dashboard.md#gps-interference-panel)).
- 3D reception map: **Try another height or place** works out from the terrain
  what a longer mast or another roof would bring for airliners, low aircraft
  and stations on the ground, before anyone climbs
  ([docs/reception-3d.md](docs/reception-3d.md#try-another-height-or-place)).
- 3D reception map: **Find the best places** searches the hills up to 20 km
  around the box for the widest view and marks them in the picture
  ([docs/reception-3d.md](docs/reception-3d.md#find-the-best-places-nearby)).
- 3D reception map: the received points and the covered space as a file for
  Google Earth ([docs/reception-3d.md](docs/reception-3d.md#file-for-google-earth)).
- `sdrbox reception --height`, `--at`, `--spots` and `--kml` do the same on the
  command line.
- 3D reception map: live traffic with trails, a cut through the land in any
  direction, the ground in direct sight, colours by level, full screen, and
  the picture as a file.
- 3D reception map: level and area heard over time. The panel and the health
  checks warn when the antenna hears less than before, so alerts with
  `level: WARN` report a wet connector or a damaged cable
  ([docs/reception-3d.md](docs/reception-3d.md#over-time)).
- Map: the **Received points** layer shows how far the terrain lets aircraft
  at 1500, 3000 and 10,000 m be seen.

### Changed

- 3D reception map: aircraft heights are corrected for the air pressure of the
  day, learned from aircraft that also send a GPS height, so "bent over a
  ridge" is judged with the true height.

### Fixed

- **bladeRF 1: reception no longer stops after a moment.** The hosted FPGA
  images v0.14.0 to v0.15.3 miscount samples on an x40 or x115, and Debian
  installs v0.14.0. `sdrbox firmware` now picks v0.11.1 for these boards
  (v0.16.0 with libbladeRF 2.6.0). `sudo sdrbox firmware install
  bladerf-hosted` puts it in place without writing to the radio
  ([docs/firmware.md](docs/firmware.md#which-fpga-image-the-pc-loads),
  [#256](https://github.com/fantuznet/SDR-revival/issues/256)).
- Ctrl-C, `kill` and a closed terminal no longer stop a firmware write
  halfway. sdrbox lets the vendor tool finish first. Long writes have no
  fixed time limit any more, only a limit on silence
  ([#242](https://github.com/fantuznet/SDR-revival/issues/242)).
- The quick gain tune no longer stops too early. It asked only for a 4 dB
  higher noise floor, where 40 % of the noise is still the radio's own. On a
  bladeRF 1 that gave a third to a half of the possible ADS-B messages. RTL-SDR,
  HackRF and bladeRF now get more gain where the band allows it. Tune again
  with `sdrbox gain tune` to renew stored settings
  ([docs/gain.md](docs/gain.md#how-the-tuner-picks-a-step),
  [#266](https://github.com/fantuznet/SDR-revival/issues/266)).
- Health check: a bladeRF no longer raises "USB kernel errors" each time a
  program opens it. libbladeRF resets the board then, which is normal.
- **Clock calibration:** an Airspy now tries 45, 30 and 15 dB on DAB+ and keeps
  the best. At its fixed 15 dB it could receive only noise, and the page then
  said "Implausible clock offset". A result from noise or a tone now says that
  there is no reliable signal, and old results of that kind no longer show in
  the history ([docs/calibration.md](docs/calibration.md),
  [#300](https://github.com/fantuznet/SDR-revival/issues/300)).
- **Clock reference:** a radio that was plugged in again no longer shows the
  reading from before as its present clock. The panel, `sdrbox clock --cached`,
  the health check and the System snapshot treat it as unknown until the next
  probe. A comparison based on an older reading carries its time
  ([docs/clock-reference.md](docs/clock-reference.md),
  [#291](https://github.com/fantuznet/SDR-revival/issues/291)).
- **GPS clock:** Leo Bodnar's factory setting with a 6.1 GHz oscillator is no
  longer called a fault, and its backup can be restored. A clock with the
  serial `0000000000` can be asked for its fix and backed up when it is the
  only one of its model. Changing it needs `--only-clock`, or a confirmation
  in the panel ([docs/clock-reference.md](docs/clock-reference.md),
  [#299](https://github.com/fantuznet/SDR-revival/issues/299)).
- A clock measurement that misses an external reference is now kept as a miss,
  so an older good result cannot hide it. It is still never a correction.
- `sdrbox profile packages` without root said nothing useful and ended in an
  error trace when packages were waiting. It now says to use `sudo`.
- **TETRA networks: "last day" shows the whole day.** The panel read only the
  newest 2,000 scans, about 80 minutes of one radio. It now reads hour by
  hour like the DMR panel, and says which slice each radio really received.
  A carrier in the middle of the slice is no longer hidden by the spike of a
  zero-IF radio ([docs/tetra.md](docs/tetra.md#dashboard),
  [#245](https://github.com/fantuznet/SDR-revival/issues/245)).
- The RF map no longer stays on "checking…" for ever now and then. The
  dashboard could miss the moment to stop watching a finished request
  ([#285](https://github.com/fantuznet/SDR-revival/issues/285)).
- **RF map: two pages no longer stop each other.** A phone and a PC that ask
  for the same map share one calculation. Another map waits for its turn, up
  to a minute, instead of ending the first one. **Cancel** stops only your own
  request ([docs/dashboard.md](docs/dashboard.md),
  [#280](https://github.com/fantuznet/SDR-revival/issues/280)).
- Installing: a short outage of the server that holds Airspy's ADS-B decoder no
  longer ends the installation. The download is tried again, and if that does
  not help, the other decoders are installed and a message says how to add this
  one later ([#290](https://github.com/fantuznet/SDR-revival/issues/290)).
- 3D reception map: south of the equator the path of APRS stations and sensors
  stayed "height unknown", because the terrain there was never read.
- 3D reception map: the shortest period was almost empty in the first hours
  after midnight UTC. It now starts with the day before.
- 3D reception map: the range the terrain allows counted low aircraft in front
  of a far ridge as hidden, so an antenna could look better than it is.
- Releasing: the job that attaches the Windows and Vulkan packages could
  cancel the waiting upload of the live images, which stopped the v0.22.0
  release until its failed jobs ran again. It now comes after both image
  uploads.
- For developers: the tests that failed on a real Debian 13 box pass there
  ([#261](https://github.com/fantuznet/SDR-revival/issues/261)).
- The weekly long test of the experiments (300 random scenes each) uses all
  cores of the runner. One scene at a time no longer fitted into its 60 minutes
  ([#307](https://github.com/fantuznet/SDR-revival/issues/307)).

## [0.22.0] - 2026-12-25

[SDR box v0.22.0](docs/releases/v0.22.0.md) shows where an antenna hears
signals in 3D, improves bladeRF reception and checks the OpenWebRX+ library
before suggesting firmware changes.

### Added

- The [full-duplex diagram](docs/bladerf.md#full-duplex-rxtx-cabling) shows
  both bladeRF Classic and XB-200 jumpers, the TX load and RX antenna,
  and when to connect external filters. Transmit controls are unchanged.

- The gain launcher can calibrate RX DC offset for a verified local bladeRF
  Classic at station startup. The panel shows the last calibration per band.
  **Calibrate now** and `sdrbox gain calibrate` repeat the measurement.
  Tests used simulated devices. Live reception outside ADS-B remains unverified
  ([docs/gain.md](docs/gain.md#remove-the-bladerfs-dc-offset)).
- 17 more OpenWebRX+ bands: long wave, 2200 m, 630 m, 4 m, 9 cm, the missing
  short-wave broadcast bands, and windows for the ends of FM and the upper
  airband. Stations with `all` or the matching group get them on their own
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#profiles)).
- `sudo sdrbox firmware install bladerf-hosted` puts a verified Nuand hosted
  FPGA image in `<prefix>/etc/Nuand/bladeRF/`, where libbladeRF looks before
  the distribution's copy and which package updates leave alone. `--remove`
  goes back to the distribution's file. Use `--dry-run` to preview either
  operation ([#251](https://github.com/fantuznet/SDR-revival/issues/251)).
  On an x115, timestamped reception stalled with v0.14.0 and v0.15.3.
  Installing either over an existing override requires an explicit tag
  ([#256](https://github.com/fantuznet/SDR-revival/issues/256)).
- `sdrbox firmware status` names the hosted image the PC loads (the first
  file in libbladeRF's search order) and identifies known versions by
  SHA-256. The PC image and the FPGA's reported version appear separately.
- **RF map: zoom and move** with buttons, drag, Ctrl + wheel, two fingers or
  the keyboard. **Map this view** calculates the area on screen. **Pick a
  spot** also takes coordinates, Maidenhead locators and links from map sites
  ([docs/rf-map.md](docs/rf-map.md#zoom-move-and-pick-a-spot)).
- **RF map: official Swiss transmitters.** One click gets OFCOM's registers of
  radio and TV transmitters (channels and power) and mobile base stations. On
  the command line: `sdrdsp rfmap register ch-broadcast`
  ([docs/rf-map.md](docs/rf-map.md#official-registers)). OpenStreetMap areas
  now also bring trams, trolleybus wires, wind turbines and solar plants:
  press **Refresh this area** for areas you already have.
- **RF map: count WiFi networks** with the box's own WiFi card or your WiGLE
  account, from the panel. Only numbers are kept
  ([docs/rf-map.md](docs/rf-map.md#wifi-networks)).
- **Live spectrum: zoom** on a strip that shows the whole span, a band menu,
  FFTs of up to 16,384 bins and fixed colour levels
  ([docs/dashboard.md](docs/dashboard.md#zoom)).
- 3D reception map on **Spectrum & RF**: the space the antenna covers as a
  shaded shape over the terrain, a point for every place a signal came from
  on any band, the antenna's pattern over the sky, and advice for placing the
  antenna. Click a point to see the terrain on its way and whether it came
  directly, bent over a ridge or reflected. The history outlives the message
  store and compares the antenna before and after a change. Also as a layer
  on the Map page, from each antenna survey (**3D**) and as `sdrbox reception`
  ([docs/reception-3d.md](docs/reception-3d.md)).

### Changed

- The RF map's settings sit beside the map in sections that fold away. On a
  phone the map comes first, and the antenna survey and clock reference show
  one block per radio.
- The Spectrum & RF panels appear in the documented order: live spectrum, RF
  map, antenna survey, 3D reception map, gain, calibration, clock reference.
- RF map: base stations weaken faster with distance, and their bands no longer
  cover 2.4 GHz WiFi or phone uplinks. Church towers and other masts without
  antennas no longer count as transmitters.
- If overpass-api.de does not answer, the RF map asks a second public server.
- The dashboard's status message is about a third smaller. `GET /api/status`
  sends each feature's `label`, `group` and `run` once in `feature_names`
  instead of once per radio. `GET /api/features` is unchanged.

### Fixed

- `sdrbox firmware status` warns when the local OpenWebRX+ libbladeRF
  package is too old or unknown and withholds risky upgrade commands
  ([#258](https://github.com/fantuznet/SDR-revival/issues/258)).
- OpenWebRX+ and tar1090 rotate Docker logs at 10 MB and keep at most three
  files each after container recreation
  ([#259](https://github.com/fantuznet/SDR-revival/issues/259)).
- Live traffic includes messages stamped exactly at the current time.
  Explicit history ranges still exclude the end time
  ([#267](https://github.com/fantuznet/SDR-revival/issues/267)).
- Software Vulkan benchmarks on matching profiles compare throughput and
  CPU cost directly. A faster single-core FFT no longer creates an apparent
  slowdown in these results
  ([#250](https://github.com/fantuznet/SDR-revival/issues/250)).
- The live data check warns about temporary outages by source. It still
  fails on malformed responses and missing required data
  ([#281](https://github.com/fantuznet/SDR-revival/issues/281)).

- OpenWebRX+ can open a bladeRF that was just plugged in. Its container now
  reads the box's FPGA images; before, it had none and failed until another
  program had opened the radio
  ([#257](https://github.com/fantuznet/SDR-revival/issues/257)).
- An update no longer replaces your own OpenWebRX+ image with the stock one.
  Put your changes in `/etc/sdrbox/openwebrx.yml`
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md),
  [#258](https://github.com/fantuznet/SDR-revival/issues/258)).
- Sensors (rtl_433) on a bladeRF: the radio's DC offset sat right on the
  sensors and hid them. The radio now tunes 250 kHz beside them, as for pagers,
  APRS, AIS and ACARS, and rtl_433 sets its detection level itself. Checked
  with artificial signals, not yet on the air
  ([docs/bladerf.md](docs/bladerf.md#why-decoders-tune-beside-the-signal)).
- OpenWebRX+ on a bladeRF: 42 bands, among them APRS, ISM 433 and most ham
  bands, are tuned beside the frequency they open on, because the radio's DC
  offset hides weak signals at its centre. ISM 433 now samples at 4 MS/s. Not
  yet checked on the air
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#profiles)).
- The gain panel could keep showing an old setting when two changes were saved
  within a few milliseconds.
- RF map WiFi: a network seen many times in a WiGLE export counts once,
  packed exports (`.csv.gz`) import, and places nobody counted show a number
  typical of the land use instead of 0. WiGLE totals no longer land on one
  cell in the middle of their square.
- RF map: an Overpass answer cut short by the server's limits is refused
  instead of leaving quiet-looking holes. The heatmap no longer sits half a
  cell off the street map.
- The RF map documentation named `wifi-census` as a map source. It counts
  devices, not networks, and never fed the map.
- The antenna survey no longer counts positions the antenna did not hear from
  their sender: aircraft from TIS-B, ADS-R, ADS-C or MLAT and repeated AIS
  messages. They could make an antenna look better than it is
  ([docs/antenna-survey.md](docs/antenna-survey.md)).
- ADS-B on a bladeRF 1 receives far more aircraft: about 20 times the messages
  in a test. The station now removes the receiver's constant offset before it
  starts ([docs/adsb.md](docs/adsb.md#with-a-bladerf)).
- ADS-B on a bladeRF no longer restarts in a loop with FX3 firmware 2.5.0 or
  later, which refuses Nuand's 2021 ADS-B FPGA image. The station then keeps
  the normal FPGA image and decodes on the PC. If the old image is still
  loaded, it says to replug the bladeRF
  ([#262](https://github.com/fantuznet/SDR-revival/issues/262),
  [docs/adsb.md](docs/adsb.md#with-a-bladerf)).
- On a bladeRF 1 (x40, x115), `sdrbox firmware status` kept asking for
  `load bladerf-hosted`, even right after a load. Nuand's bladeRF 1 builds of
  v0.15.0 and v0.15.3 report FPGA 0.14.0, so the number cannot change. Status
  now compares the PC's file with the catalogue, and `load` says how to keep
  the image after a replug
  ([#252](https://github.com/fantuznet/SDR-revival/issues/252)).

## [0.21.0] - 2026-12-24

[SDR box v0.21.0](docs/releases/v0.21.0.md) repairs bladeRF flashing and
reception, lists the DMR networks around you live or from a recording, and
asks before it assumes an XB-200 is fitted.

### Added

- `sdrdsp dmr networks` and **Decoders → DMR networks → Find channels** list
  every DMR channel in a wideband recording: colour code, Tier III network
  and site, equipment maker, use of both time slots and whether calls are
  flagged as encrypted. No voice, messages, radio or talkgroup numbers, and
  no decryption. CI compares the decoder with DSDcc, also on a public
  off-air sample ([docs/dmr.md](docs/dmr.md)).
- **Decoders → DMR networks → Monitor** runs the same scan live on a radio
  (`sdrdsp invent live dmr`) and lists the channels heard over hours or
  days, with the time calls were on the air in each slot. On a bladeRF it
  listed an idle amateur repeater; a call has not been checked yet
  ([#235](https://github.com/fantuznet/sdr-revival/issues/235)).
- `sdrdsp dmr bands`, `dmr synth` and `dmr demo --networks` help plan
  captures and test without a radio.
- [Offline field report](docs/field-checklist.md#review-saved-reports-offline)
  summarizes saved Airspy, HackRF and GPSDO observations and checks the
  OpenWebRX+ event sequence between two listener reports.

### Changed

- `sdrdsp dmr scan` and `POST /api/dmr/scan` describe the channel in a new
  `channel` field. `dmr` is now also true for radios without a repeater.
  The panel **DMR signal check** is now **DMR networks**.

### Fixed

- `sdrbox firmware flash` and `erase-autoload` on a bladeRF no longer stop with
  "child stderr exceeded 524288 bytes". `bladeRF-cli` logs every flash page,
  about 1.2 MB for an x115 FPGA. Flash steps on every radio now show progress
  while they run and are judged by their result, not by how much they log
  ([#240](https://github.com/fantuznet/SDR-revival/issues/240)).
- A flash backup that fails now always stops the write. `bladeRF-cli` exits 0
  when `flash_backup`, `flash_restore` or `recover` fails, so sdrbox could
  write without a backup or report a failed restore as done. Failed backups
  are renamed to `.incomplete` and are not offered for restore.
- `sdrbox firmware flash bladerf-hosted` refuses an FPGA image that needs newer
  FX3 firmware than the bladeRF has, and names the update to run first.
- [Classic and Mini backups](docs/clock-reference.md) carry the USB model
  and serial. Restore validates lbgpsdo CLI and desktop backups against
  the selected device and refuses unsafe plans and restore warnings.
- The SDR box udev rule preserves the service's `plugdev` access and
  read-only LBE-142x group mode alongside the companion utility.
- [bladeRF setup](docs/bladerf.md) requires an explicit XB-200 selection
  on a new installation. The smoke and daily checks preserve J62 and
  skip capture if board identity or clock mode is uncertain
  ([#231](https://github.com/fantuznet/SDR-revival/issues/231)).
- The dashboard, planner and DSP agree on XB-200 filter values, reject
  typos and keep native limits for disabled and bypass modes
  ([#232](https://github.com/fantuznet/SDR-revival/issues/232)).
- [GPSDO comparison](docs/bodnar-comparison.md) now explains how to select
  a packaged or installed helper when source scripts cannot load the shared
  HID module. The child process retains its isolated environment.
- A bladeRF 1 with an old FPGA image (before 0.7.0) starts in OpenWebRX+.
  It has no automatic gain, so the device failed at once. Without `gain:`
  the station now starts at 30 dB ([#246](https://github.com/fantuznet/SDR-revival/issues/246)).
- After reception through the XB-200 below 300 MHz, `sdrdsp` hears 300 MHz
  and up again without `--setting xb200=auto`
  ([#247](https://github.com/fantuznet/SDR-revival/issues/247), [docs/bladerf.md](docs/bladerf.md)).
- `build-debs.sh --install` says when OpenWebRX+ has no login for sdrbox,
  which live removal needs ([#248](https://github.com/fantuznet/SDR-revival/issues/248)).
- `sdrdsp tetra scan` counts a cell once, not once per carrier.
- The TETRA and DMR guides describe the first results on real signals.
- The [bladeRF Classic cabling guide](docs/bladerf.md) shows the XB-200 receive
  jumpers and the separate 0–1.8 V J71 clock input. Ground is J71 pin 2.
  Leave J62 disconnected with the XB-200 fitted
  ([#228](https://github.com/fantuznet/SDR-revival/issues/228)).
- On x40 and x115, the clock probe now detects J62 input even when the
  J71 tamer is off. Incomplete SMB reads no longer imply an onboard clock.
  The dashboard distinguishes reference selection from verified lock
  ([#229](https://github.com/fantuznet/SDR-revival/issues/229)).

## [0.20.0] - 2026-12-21

[SDR box v0.20.0](docs/releases/v0.20.0.md) separates the GPS receiver
fix from the clock's lock indicators, helps diagnose listener interruptions
and adds signal checks for saved TETRA scans and DMR recordings.

### Added

- The clock panel can ask a compatible receiver once. Receiver fix,
  clock GPS and PLL flags remain separate. The Linux comparison tool now
  accepts the companion `lbe142x` reader for numbered reports.
- The OpenWebRX+ bridge exports the latest 32 listener and restart events.
- `sdrdsp tetra verify` checks a saved scan against an independent
  reference. The DMR panel and CLI check recorded channel sync, relative
  slots and colour codes. Live DMR remains deferred.
- The [field checklist](docs/field-checklist.md) records what was verified
  in simulation and what still needs physical equipment.

### Changed

- The ADS-B map uses an updated, pinned tar1090 container image.
- CI updates Ruff, PyYAML, Hypothesis and the GitHub Pages upload action.

### Fixed

- The system report now subtracts elapsed time from its probe budget,
  avoiding a rounding error seen on Windows.
- Clock commands reject missing, all-zero and duplicate serials and
  incomplete inventories. Status remains available.
- An existing OpenWebRX+ listener hold survives a missed metrics poll.
  The bridge rechecks the assignment after login and before each removal.
- The kiosk waits for the initial recording count before loading the saved
  waterfall and retries briefly when another scan is using the catalogue.
  A stalled request no longer prevents future updates
  ([#218](https://github.com/fantuznet/SDR-revival/issues/218)).

## [0.19.1] - 2026-12-20

[SDR box v0.19.1](docs/releases/v0.19.1.md) makes the DAB+ clock check hold
when two transmitters take turns, reads satellites from an LBE-1418 and
explains survey results that measured nothing.

### Added

- `sdrbox gpsdo telemetry --ask` asks the receiver in a Leo Bodnar clock once
  for its fix and satellites. An LBE-1418 sends none by itself, so the passive
  sample always came back empty. Asking changes no setting. It also reads the
  shorter messages of the u-blox 7 in that clock
  ([#206](https://github.com/fantuznet/SDR-revival/issues/206)).

### Changed

- `sdrbox calibrate ppm --dab` reports the timing value once it is precise
  (20 frames, 0.02 ppm). The carrier value depends on the channel, by 0.12 ppm
  on one Airspy R2. The console shows both
  ([#210](https://github.com/fantuznet/SDR-revival/issues/210)).
- The survey's noise check and the RF map measure a HackRF at 48 dB, the
  highest round gain with its amplifier off, instead of 30 dB. Earlier HackRF
  noise floors do not compare with new ones.

### Fixed

- DAB+ clock check: when two transmitters of a network take turns being the
  strongest, the reading could be several ppm wrong. The frames from the less
  heard one are now left out. Without a clear main one there is no value and
  a hint to try another channel
  ([#213](https://github.com/fantuznet/SDR-revival/issues/213)).
- The timing and carrier values no longer count as agreeing just because the
  timing is uncertain.
- Surveys say that a radio was not plugged in. They said that nothing was
  running on it, and advised picking a job.
- Surveys say why a radio set to only a noise check measured nothing: no band
  chosen, or the noise check switched off.
- Noise checks mark a floor that comes from the radio's own 8-bit steps and
  not from the antenna, and do not compare it between antennas.
- The firmware of a Leo Bodnar clock is shown as the vendor and `lsusb` number
  it. Firmware 1.17 was shown as 1.23.
- A satellite sample from a Leo Bodnar clock lasts up to two seconds. It ended
  after 32 reports, about 0.13 s on an LBE-1418.
- **Probe** under Clock reference works on a HackRF right after you free it.
  If a station was using the radio during the 5-minute check, the dashboard
  kept it as "open in another program" until the next check, which also
  blocked calibration, GPS captures and a survey's noise check. Probe now also looks again for a
  radio that was busy or unplugged
  ([#216](https://github.com/fantuznet/SDR-revival/issues/216)).
- Two parts of the dashboard no longer list the radios at the same moment,
  which could hide a HackRF or mark it as in use.
- The reason beside such a radio now says what is known: it is on USB but
  not answering, perhaps because another program has it open.

## [0.19.0] - 2026-12-20

[SDR box v0.19.0](docs/releases/v0.19.0.md) adds a TETRA network monitor,
keeps OpenWebRX+ listeners connected through most station changes, and
checks a HackRF's clock against DAB+.

### Added

- See which TETRA networks and cells are on the air with the new TETRA
  monitor (`sdrdsp tetra scan capture.sigmf-meta`, `sdrdsp invent live tetra`, and the TETRA
  networks panel on the Decoders page). For each carrier it shows the
  country and network code, colour code, main carrier and uplink, location
  area, services offered, share of traffic slots and share of encrypted
  signalling. It also measures the radio's frequency error against the
  cell's announced carrier. It reads only the broadcast system information:
  no voice, messages or addresses, and no decryption. Tested on synthetic
  signals and checked against osmo-tetra; not yet tried on a real TETRA
  signal. See [docs/tetra.md](docs/tetra.md).
- Sample passive satellite reports and per-satellite signal strengths on
  an LBE-1418 or Mini with `sdrbox gpsdo telemetry` or **Read satellites**.
  No configuration, location or stream activation data is sent.
- Inspect read-only LBE-1420/1421 status and the LBE-1423 lock and antenna
  indicators. Compare classic clock readings with the optional external
  lbgpsdo utility using `sdrbox gpsdo compare`.
- Download a bounded hardware report from System using cached measurements
  and counters. No receivers are opened for the report.
- Compare Airspy stream interruptions with USB and profile events offline
  using `scripts/airspy-report.py` in a source checkout.
- Review filtered transmit audit summaries and download matching JSON.
  A browser-only frequency diagram estimates the signal and oscillator
  placement from existing band metadata without arming the transmitter.

### Changed

- OpenWebRX+ restarts far less often when stations change
  ([#116](https://github.com/fantuznet/SDR-revival/issues/116)). A restart
  cuts off every listener for about 10 s. When a station stops, **Free** is
  pressed or another station takes the radio, sdrbox now removes that device
  from the running OpenWebRX+ through its own settings page, and listeners
  on the other devices stay connected. This needs an OpenWebRX+ login for
  sdrbox. The local bridge installer preserves existing accounts and files
  and stores a new password in `/etc/sdrbox/openwebrx-login`. A change
  that only adds a device or bands waits while listeners are connected, at
  most `openwebrx: hold:` (10 minutes by default), then restarts once;
  **Sync now** applies it at once. The dashboard's bridge panel shows a held
  change and the last live removal. Without the login, or if live removal
  fails, sdrbox restarts as before. A CI job removes a device live from
  the pinned OpenWebRX+ container and checks that nothing else changed; not
  yet tried on a box with real radios. See
  [fewer restarts](docs/openwebrx-devices.md#fewer-restarts).
- The clock documentation now has readings from real hardware: LBE-1418
  output levels, an Airspy R2 and a HackRF One locked to it together, a
  clock that reports no GPS lock while its 10 MHz follows GPS, and the
  10 MHz reference input of the SpyVerter R2. See
  [docs/clock-reference.md](docs/clock-reference.md#leo-bodnar-gps-reference-clock).
- The web audit history now requires dashboard authentication and returns
  redacted event summaries. Full local audit records remain unchanged.
- Package smoke tests now exercise private backup creation, verification,
  restore preview and recovery after an interrupted update.

### Fixed

- Autopilot counts matching events from concurrent decoder threads when a
  rule has no cooldown, even if the readers finish out of order
  ([#205](https://github.com/fantuznet/SDR-revival/issues/205)).
- `sdrbox calibrate ppm --dab` now works on a HackRF. Its DC spike was taken
  for a steady tone, and its default gain left weak ensembles below the 8-bit
  steps. The check removes the spike and tries three gains with the amplifier
  off. A real tone on the channel now gets its own message
  ([#212](https://github.com/fantuznet/SDR-revival/issues/212)).
- Cancelling a location pick restores the previous RF map, legend and
  terrain controls. Phone-sized tests also cover location access, refusal,
  timeout and manual coordinates.

## [0.18.2] - 2026-12-20

[SDR box v0.18.2](docs/releases/v0.18.2.md) protects receivers on a shared
10 MHz reference and makes interrupted clock changes visible.

### Fixed

- A TX band file can no longer widen what the box may transmit on
  ([#158](https://github.com/fantuznet/sdr-revival/issues/158)). sdrdsp has
  the Swiss amateur allocations built in (OFCOM table of 27.10.2025, full
  `CH-HB9` and novice `CH-HB3` licences); the band file names its licence
  with `licence = "CH-HB9"` (the default) and every band must sit inside one
  allocation, or the whole file is refused. Every transmission is checked
  against the allocations again, `sdrdsp tx-bands` reports the licence and
  its ceiling, and the Transmit page refuses to arm when the band file's
  licence country differs from `licence: country` in the stations file.
- The Transmit page checks the current licence and allocation data before
  arming hardware and stays disabled if the data is missing or invalid.
- GPS clock commands honor the selected stations file and reject settings
  changes when the file or clock identity cannot be validated. The open
  USB device must match the detected model and serial even if Linux
  reuses its path. Read-only diagnostics remain available.
- Changing drive strength on a configured feed needs acknowledgement.
  Power estimates apply only to the LBE-1418 at 10 MHz.
- The Clock reference panel renders detected devices, refreshes stale
  settings after a write error and preserves partial lock readings.
  Failed transfers report progress without repeating commands.
- Health checks flag missing configured clocks. Debian upgrades refresh
  access rules for already attached HID devices.

## [0.18.1] - 2026-12-20

SDR box 0.18.1 adds Linux USB support for the Leo Bodnar LBE-1418 and
Mini GPS reference clocks. The [release notes](docs/releases/v0.18.1.md)
include an offline frequency plan and a read-only first check.

### Added

- Inspect GPS and PLL lock, signal losses, output frequencies and drive
  level with `sdrbox gpsdo status` or the dashboard’s Clock reference panel.
  Health checks report loss of lock and missing configured 10 MHz feeds.
- Plan exact output frequencies, preview settings and verify writes by
  reading them back. The CLI can back up and restore settings in lbgpsdo
  JSON format. Map radios to outputs under `gpsdo.feeds` to guard their
  10 MHz reference. See the [clock guide](docs/clock-reference.md#leo-bodnar-gps-reference-clock)
  for permissions, supported devices and hardware testing limits.

### Fixed

- The unattended station browser test waits for the first station row
  before reading dashboard state. This prevents an intermittent test
  failure when the live indicator appears before the table renders.

## [0.18.0] - 2026-12-19

SDR box 0.18.0 can supervise unattended receivers and decode several
channels from one tuner. See the [release notes](docs/releases/v0.18.0.md)
for upgrade instructions and a receive-only test without hardware.

### Added

- Optional [stall recovery](docs/station-health.md) watches sample progress
  or ADS-B writer updates. Quiet channels stay running. The dashboard
  shows stalls and exhausted retry budgets.
- [Per-station limits](docs/station-limits.md) use delegated Linux cgroups
  to bound CPU, memory and task counts and set relative I/O weight.
- One [shared capture](docs/shared-capture.md) can feed up to eight
  named signal, Morse or APRS channels on one leased receiver.
- A fixed [receive-only IQ stream](docs/edge-iq.md) supports a restricted
  reader over SSH on Linux. The operator sets the frequency and duration.
- An optional [local backup service](docs/security.md#dashboard-backups)
  lets the authenticated System page request a private snapshot, verify
  an archive and preview the file count. Restore stays on the host.

### Changed

- The System page keeps the newest 200 backup entries from a bounded
  directory scan and identifies partial results.

### Fixed

- Keep each channel’s event decoder alive until GNU Radio finishes
  processing. A multi-channel recording could otherwise stop before
  reporting its decoded messages.
- Preserve Windows drive letters in station output paths and pass inline
  channel settings directly to the bundled Python interpreter.

## [0.17.0] - 2026-12-19

SDR box 0.17.0 brings antenna comparisons, receiver clock checks and
sender trails into the dashboard. See the [release notes](docs/releases/v0.17.0.md)
for upgrade instructions and a first test without a radio.

### Added

- Check a single receiver in **Clock reference** and save its expected
  reference with station editing enabled. Physical selection stays with
  the receiver. See [Debian checks](docs/clock-reference.md#checking-a-receiver-on-debian).
- Run bounded noise sweeps, compare antennas and download a calibration
  report in the dashboard. Compare floors in dBFS/Hz separately from tone
  peaks, choose FFT averaging and inspect levels in the kiosk.
- Open sender trails from the feed, Callsigns and Tracks. Plot sampled
  Fox hunt levels by radio, frequency and bandwidth. Dire Wolf audio
  levels, pager bursts and live channel measurements show distinct units.
- Open indexed recordings in Captures and place Lab measurement boxes
  from the keyboard. Annotations use the available decoder or mode width.

### Fixed

- Reject ambiguous HackRF CLKIN replies, unstable Airspy PLL readings and
  unsupported sample rates. Failed dashboard probes keep previous readings
  labelled as historical. Antenna power checks distinguish driver feedback
  from measured voltage. Autotune errors now reach shell callers.
- Map APRS objects under their owners. ACARS keys use the `acars:` prefix
  to avoid collisions with other senders.

## [0.16.2] - 2026-12-19

SDR box 0.16.2 speeds up repeat visits to RF Map.
[Upgrade and test the cache](docs/releases/v0.16.2.md).

### Changed

- RF Map reuses recent calculations across dashboard visits and shows the
  calculation time. The controller checks local survey, open data, repeater
  and terrain inputs before reuse. It retains up to 16 responses for one
  hour, with a combined limit of 32 MiB.

### Fixed

- A disconnected map request releases its calculation without stopping
  another viewer's work. Quick responses no longer flash a terrain
  calculation message.

## [0.16.1] - 2026-12-19

SDR box 0.16.1 reduces restarts during station setup and reuses Lab
waterfalls across edits. Review antenna power and custom transmit bands
[before upgrading](docs/releases/v0.16.1.md).

### Fixed

- Test alerts report at most 60 seconds in `Retry-After` even when both
  requests arrive on the same clock tick.
- Gadget transmissions use the same frequency planner as the main tools.
  The receiver guard covers the occupied channel and oscillator before a
  device opens. Invalid or missing explicitly selected band files now block
  transmission. Operators still need to verify their local allocations.
- The Lab reuses capture lookups and waterfall tiles across annotation edits.
  Report listings and experiment options have explicit limits.
- OpenWebRX+ waits for the initial station inventory and checks the device
  list after requesting a restart. Settings saved concurrently are retained
  when the bridge reconciles its own entries.
- GPS and multi-receiver jobs check antenna-power settings against the
  selected receiver. Automatic captures retain power warnings. Standalone
  RTL GPS assumes external power unless explicitly configured.
- Setup and `sdrdsp devices` accept `--extra-driver` for additional local
  radios. Smoke checks query the selected drivers and recognize bladeRF 2.
- Installer checks consume full command output, avoiding intermittent
  failures on long replies. Workstation setup installs only missing helpers.
  `sdrbox doctor` identifies local overrides without replacing them.
- Recording discovery on Windows uses complete file identities when
  checking links and indexing captures.
- Nightly browser runs and seeded controller tests run in isolation.
  Logging preserves failures and applies timeouts to the log reader.

## [0.16.0] - 2026-12-19

### Added

- Download HearHam once or enable daily updates on the box. RF Map and
  Ham radio find nearby repeater outputs locally, including offline.
  Manual CSV listings take priority for matching entries.
- Show explicitly tagged OpenStreetMap repeater outputs in RF Map. Keep
  amateur sites with unknown frequencies visible as landmarks.
- The bladeRF 2.0 micro (2cf0:5250) and RTL2832U sticks with ID 0bda:2832
  get group access through the udev rule, appear in `sdrbox doctor`'s USB
  check and are tested by `02-check-devices.sh`.
- Measure recordings on the Lab page's capture waterfall. Hover reads
  frequency, time and level; a dragged box gives Δt, bandwidth and a symbol
  rate. Zoom recomputes any time slice at full resolution.
- Stop a running replay from the Runs panel. Write a finished replay's
  decodes into its recording as SigMF annotations, or remove them again
  (`POST /api/captures/{id}/annotate`).
- Measure in the Live spectrum. The panel adds trace averaging in power,
  max and min hold, and two markers with a delta. It shows the noise floor
  in dBFS per bin and per Hz, and channel power with S/N around marker 1.
  You can download the trace as CSV and set a fixed gain.
- Transmit page: the line under the frequency checks the mode's signal
  width and the LO against the band edges before Arm, and names the LO.
  The on-air card counts down to the watchdog stop, and a STOP that does not
  reach sdrbox is shown under the button.
- Add a **System** page to the dashboard (`/system`) for jobs that needed a
  shell: storage and free space, backup archives (back up now, verify,
  preview what a restore would write), the `sdrbox doctor` report with Copy
  and Download, each radio's bias tee, alert status with a test send, and
  host checks (`sdrbox tune`, board, GPU).
- Add `sdrbox serve --archive-dir` to choose the backup folder the System
  page uses (default `/var/backups/sdrbox`).
- Filter Lab runs by station. Clear a message-log sender filter with one
  click. Follow an APRS call from the Callsign log to its track.
- Show a live indicator and Log out on the Map page.
- Fold each radio in Gain & sensitivity, with a one-line summary.
- Start failed stations again by themselves: after 1 minute, 5, 15, then
  every hour, until they run. A radio missing at boot gets its start-at-boot
  station once it is plugged in. Stop and Free are respected
  (`autopilot:`, docs/maintenance.md).
- React to decodes with `rules:`: an alert when a sender comes back or an
  aircraft squawks 7700, or a station started for a while, with cooldowns
  and hourly limits. ADS-B aircraft from readsb count too.
- Automation panel on the Overview: switches for recovery, rules and each
  rule, stations waiting with Try now, rule counts and results, recent
  events, alert targets and a Test alert button. Both dashboard test buttons
  require edit mode and share one cooldown.

### Changed

- `sdrbox extras` counts OpenWebRX+ as installed only when its container
  exists; `sudo sdrbox extras install openwebrx` runs the new
  `scripts/12-openwebrx.sh` instead of the whole base install.
- `sudo sdrdsp` hands its `/var/lib/sdrbox` caches back to the service user
  the same safe way `sdrbox clean` does, and leaves links alone.
- The OpenWebRX+ docs explain why device changes still restart the
  container: OpenWebRX+ reads `settings.json` only at start and has no
  reload API (#116).
- Use one date format across the dashboard panels.
- Lay out the Stations table as one block per station on phones, stack the
  Transmit form, and fade the tab row's edge when more tabs follow.
- Ask once more on the button before deleting a station.
- Disable Pagers **Decode** until there is a recording.
- Show empty states for the Transmit audit log, Lab runs and run decodes,
  and a hint on the live spectrum before **Start**.
- Show the Antenna survey's Direction column only for directional antennas.
- Make message-log senders and callsigns keyboard buttons, and label the
  search fields.

### Fixed

- RF Map now accepts `--layer inband_dbm` for SVG and GeoTIFF exports.
  The HackRF gain estimate and controls distinguish the amplifier's
  nominal 11 dB gain from the SoapySDR switch setting of 14.
- Build the CI comparison from all four primary benchmark reports and
  keep optional reruns separate. A missing or duplicate primary report
  now fails the comparison. CI job containers use a second mirror on
  the first manual rerun unless the repository specifies a registry.
- Cancel dashboard experiments and waterfall workers as a process group.
  Retain bounded diagnostics, retry busy pager capability checks and keep
  the last VOLK error even after long progress output.
- GPS capture and clock correction now release only their own hold on the
  radio. GPS help and simulated recordings use the configured data folder.
  The controller and setup scripts both require whole, non-negative GB
  for `MIN_FREE_GB`.
- Use elapsed time for TX guard expiry so clock adjustments cannot shorten
  or extend a pause. Editing the transmit frequency cancels confirmation
  on the first keystroke.
- Stop a failed station from the dashboard or kiosk to clear the job
  failure and cancel recovery. A pending retry now respects a manual
  stop, a freed radio or a different station started on that radio.
- Restore a paused receiver when an overlapping TX guard request selects
  its radio. A refused Listen request preserves the previous settings.
- Limit dashboard clock probes to configured idle local radios. A station
  taking over a radio stops its clock helper before reusing the device.
- Correct stale and false claims in the README, docs, CLI help and
  dashboard hints: panels now name the page they are on, the experiment
  count is 35, the HackRF amp is about 11 dB (not 14), the TX band list
  is found in `/etc/sdrdsp/tx-bands.toml` (or built in), CUDA through CuPy
  is optional rather than unused, and removing the token file no longer
  claims to turn the login off.
- Fetch the pinned SDR++ package on the CI runner to avoid anonymous API
  rate limits during live image builds. The image installer verifies it
  again without receiving GitHub credentials.
- `01-install.sh` recreates the OpenWebRX+ container only when its compose
  definition or image changed, and says so; otherwise listeners stay
  connected (#116).
- The daily health check asks SoapySDR only for the tested drivers instead
  of a bare find that filled the journal with audio and SSDP probe errors;
  `sdrbox openwebrx render`, `gain` and `bench` also find radios with a
  custom `match.driver` (#117).
- `sdrdsp multi` stations switch the bias tee off on receivers whose radio
  has no `bias_tee:`, unless receivers.toml sets it, as single-radio jobs
  do (#125).
- sdrdsp's driver, GPU and VOLK probes, decoder benchmarks, GNSS recording
  and fixes, wsprd and the pager-mode probe run with bounded output and
  process-group cleanup (#135). On Linux with pidfd support, short decoder
  jobs wake on child exit to avoid polling delays in measurements.
- The Windows headless playback test gives each stage its own time limit
  and names the stage that stalled (#121).
- `/etc/sdr-box.conf` is read with the same rules by the setup scripts and
  `sdrbox` (inline comments, spaces around `=`, repeated settings).
- Stations, the disk health check, TDOA, workbench captures, fox hunt and
  the panels use the data folder from `SDR_DATA` instead of always
  `/srv/sdr`; `sdr-record` without it writes to `/srv/sdr`, not `$HOME`.
- The disk health check uses the free-space target `sdrbox clean` works
  towards, so small SD cards no longer WARN or FAIL forever.
- A station restarted right after it failed, or a retuned spectrum view,
  keeps its radio's lease when the previous job finishes late.
- Stop all stations on shared deadlines. A decoder stuck in a USB call
  keeps its radio until it exits. The TX guard rejects new sessions while
  a receiver is stopping and rolls back a failed pause.
- Reloading the stations file reports the quick stations it stops, so the
  OpenWebRX+ bridge sees them stop.
- Dashboard restart requests (OpenWebRX+, the whole suite) work right after
  the package is installed or upgraded, not only after a reboot.
- Package installs from `01-install.sh --with-debs`, `build-debs.sh
  --install` and `11-sdrdsp.sh` keep an edited `/etc/sdrbox/stations.yaml`
  without stopping at dpkg's conffile prompt.
- With the packages installed, the install scripts stop writing `/etc` and
  `/usr/local` copies that hid the packaged blacklist, udev rule, units,
  `sdr-record` and `sdr-check`; identical leftovers are removed.
- The daily health check no longer FAILs RTL sticks that stations use,
  still tests the free ones, and stops hung radio tools; the health-check
  and first-boot units have start timeouts.
- `sdrbox clean` exits 3 when the disk is still low, so a crash now fails
  `sdrbox-clean.service`.
- `apt purge sdrbox` removes the firewall and backup-timer links an admin
  enabled; `uninstall.sh` removes every script it installed and no longer
  stops halfway; `01-install.sh --skip-extras` without a list is an error.
- Protect a dashboard transmission from launch through process exit. Slow
  receiver shutdown leaves the full guard interval available.
- Keep older benchmark reports with Unicode labels visible. The recorded
  Lab demo now includes waterfalls for its synthetic captures.
- Read the Live spectrum's cursor at the right FFT bin. The trace was
  stretched by one bin across the span, so the cursor could read the level
  of the neighbouring bin. The capture browser's waterfall now reads dBFS
  like the live view; at 512 bins it read about 21 dB high.
- Keep an Antenna survey's coverage result when the noise check returns a
  partial or malformed reading. Such a line used to fail the whole survey
  after the listening time; it is now skipped.
- Refuse a Live spectrum gain that is not finite or not between -20 and
  130 dB. Such a gain used to reach the radio driver unchecked.
- `sdrdsp tx-test` refuses an `--lo-offset` and `--rate` pair that would
  wrap the signal past half the sample rate, outside the checked band. It
  also refuses a `--rate` the radio cannot send. Near a band's lower edge
  the LO goes above the signal, so 2 m CW at 144.050 MHz can be sent.
- TX guard: receivers are paused by distance from the edges of what goes on
  air, LO included, so wide playbacks pause their neighbours. While the
  Transmit page is on air, `/api/tx/begin` and `/api/tx/end` answer 409.
  The page keeps each transmission 20 s inside `tx_guard: max_seconds`, so
  receivers never resume during a transmission. Unticking the dummy-load box
  drops an armed request.
- The Transmit page's watchdog also counts on the monotonic clock, so a
  wall clock stepped back (NTP, a boot without RTC) cannot hold it off.
- `sdrdsp tx-test` refuses `--wpm` outside 5 to 60 and a negative
  `--carrier-seconds` with a message instead of a traceback.
- The Inventions panel clamps catalogue ratings to whole stars from 0 to 5
  and escapes the run time, so a bad catalogue value can neither break the
  list nor reach the page as markup.
- Accept the id printed by `sdrbox captures list` in `captures show`,
  `captures annotate` and `replay`. Ids were never found before; only paths
  worked.
- Stop re-reading every saved benchmark report and walking every capture
  folder for each dashboard status update. Both are now cached. The
  Benchmarks panel reads the newest 200 reports, at most 4 MiB each, and
  compares at most eight. A report removed after it was ticked no longer
  breaks Compare. A report opens only if the folder listing returned it,
  and saved names keep an ASCII label of at most 64 characters.
- Write annotations from a run even when a decode carries a malformed
  duration, time or frequency. Such fields are left out instead of failing
  the whole write. Show an error when the Keep button is refused.
- Keep the live runs of stations that start with sdrbox: Lab showed them as
  "interrupted, 0 s", and Compare counted no decodes.
- Refuse an empty fox hunt reading instead of saving a blank row.
- Say "counting again" after resetting the ADS-B comparison instead of "No
  ADS-B station is running".
- Stop the Ham radio page scrolling sideways when the weather service is
  unreachable, and say "no data yet" when a source never answered.
- Show a plain offline message when the RF map's open data cannot be
  fetched.
- Show schedule errors instead of failing silently, and report the result of
  Rescan USB, Run now, Save note and Pagers Stop.
- Keep phone controls on screen in the Sensors and Message log panels.
- Make the message log's heading and info line agree on the total.
- Respect `--no-autostart` during recovery. Keep automated retries, rule
  starts and USB power cycles from interfering with an active TX guard.
- Fetch satellite orbital elements again every 12 hours while sdrbox runs.
  They were kept from startup, so passes drifted on a box left running for
  weeks. A failed fetch keeps the old elements and shows a health warning.
- Retry a scheduled run whose radio was off the bus every 30 seconds until
  its window ends, instead of giving it up at the first try.

## [0.15.0] - 2026-12-19

### Added

- Read FLEX 1600 pages from a recording with the built-in decoder
  (`sdrdsp gadget flex decode`), and write test frames that multimon-ng
  reads. Each word is repaired up to two bits; a bad word costs only its page.
- Read 5-tone calls (ZVEI1, ZVEI2, ZVEI3, PZVEI, DZVEI, CCIR, EEA, EIA)
  from a recording, and write test calls (`sdrdsp gadget selcall`).
- Read APRS and packet frames from a SigMF or WAV recording without Dire
  Wolf (`sdrdsp gadget aprs decode`). The built-in AFSK 1200 receiver
  follows the transmitter's clock, copes with tilted tones and repairs one
  weak bit or symbol. The chat gadget listens through it.
- Decode recordings with FLEX and 5-tone, as well as POCSAG, in the
  dashboard's **Pagers** panel (`decoders` in `POST /api/pagers/decode`).
- Listen live for every multimon-ng FLEX line (with or without a time,
  FLEX_NEXT, numeric, tone and group pages) and for 5-tone calls. The
  Pagers panel offers only the modes the installed multimon-ng has.
- Keep Dire Wolf's audio level with each APRS frame (`audio_level`, mark and
  space). Signal tracks show it, and the level of pages from sdrdsp's own
  pager decoders, as the signal level.
- See which clock each HackRF, Airspy R2 and bladeRF runs from (the external
  10 MHz reference or its own crystal) with `sdrbox clock`, the
  **Clock reference** panel and `GET /api/clock`. A busy radio shows its last
  reading with its time. Each reading is compared with `clock:` in both
  directions.
- Show the GPSDO's state: fix, satellites and PPS from gpsd (a bounded
  `?WATCH` exchange, `gpsd:` in the stations file), kernel PPS sources, and
  Leo Bodnar and u-blox USB devices (presence only).
- Read the bladeRF 1 VCTCXO tamer mode and the bladeRF 2.0 micro REFIN lock
  in `sdrbox firmware status`. Add the clock reference to `sdrbox doctor`
  and the periodic health check.

### Changed

- POCSAG repairs up to two wrong bits per codeword, finds a damaged sync
  word, keeps the batch timing through a lost sync, removes a carrier offset
  of up to 4 kHz, follows a fast or slow clock and keeps the readable part
  of a message. `--charset DE` shows German umlauts.
- **FLEX pages are stored as `FLEX1600`, `FLEX3200` (by speed) instead of
  `FLEX`.** POCSAG messages from multimon-ng lose the padding spaces.
- One APRS parser for the traffic map, the store and the APRS invention:
  position ambiguity as the middle of the box, compressed range, Mic-E
  messages, altitude and ambiguity, items, killed objects (they leave the
  map), raw GPS sentences, Maidenhead squares, every weather field,
  telemetry, PHG/RNG, `!DAO!` precision and third-party packets.

### Fixed

- APRS-IS hops (`TCPIP*`, `qAR` and the like) no longer count as
  digipeaters. Mic-E and compressed positions are stored with lat/lon.
- A receive job started from a dashboard panel or a radio's feature menu
  (Pagers' Listen, for example) on the radio that transmits now starts
  again after a transmission from the Transmit page. Freeing the HackRF or
  bladeRF for TX forgot such a job: it stayed stopped, the radio sat idle,
  and a HackRF's
  PortaPack kept showing the last transmit frequency. A station that cannot
  be resumed is now named in the live feed and in the TX audit log
  (`resume_errors`).
- Report a radio marked `clock: internal` that runs on the 10 MHz reference.
  Say when a PortaPack's own oscillator can explain a HackRF's CLKIN signal.

## [0.14.0] - 2026-12-18

### Added

- Match the nearest repeater outputs with local APRS and WSPR callsigns
  and noise surveys. Open the selected frequency in RF Map.
- Look up receive frequencies and modes from SatNOGS DB for a predicted
  satellite pass. The lookup sends the NORAD number only on request.
- Find regional repeaters in DARC's directory and check HF beacon slots
  with the NCDXF and IARU schedule from the Ham radio references.
- Plot regional HAM repeaters from a CSV and tagged OpenStreetMap sites.
  Review the survey profile by frequency, receiver, gain, antenna and power.
- Check available receivers and recent GPS fixes in RF Map. Override bias
  power for a single calibration and force power off for a survey reading.

### Changed

- Check a pasted token with **Show token** on all four dashboard login
  forms. Login ignores surrounding whitespace and explains how to recover
  from a mismatch, a busy server or a connection failure.
- Selectively probe local Soapy receiver drivers and configured remote
  nodes. Limit memory, concurrent commands and waits for control helpers.
- GPS now inherits explicit radio power. **Before connecting a different
  antenna**, set `gps: {bias_tee: false}` to disable it. An explicit off
  wins. Multi-receiver jobs match power settings by receiver identity.
- RF Map asks before pausing a station. Walking surveys use free radios.

### Fixed

- Keep the TDOA node's recording ID and disk reservation until cleanup
  finishes. Reject overlapping captures on the same receiver.
- Detect Airspy R2 and Mini carrier sample rates. Explain unavailable
  receivers, missing location permission and unusable calibration readings.
- Keep dense maps usable without shadows when the combined terrain work
  exceeds its budget. Check playback progress and report stalls in the
  Windows bundle smoke test.

## [0.13.0] - 2026-12-18

### Added

- Run a GPS L1 position fix with GNSS-SDR or check satellites and clock
  error from Overview. Inspect the command settings, stop a specific run
  and open Tracking to review the sky or save a result.
- Download Copernicus terrain from the RF map, check a 50 km antenna
  survey area, view elevation offline and clear dashboard downloads.
- Measure DAB or known carriers in the Calibration panel. Export clock
  history and save a verified result to a matching receiver configuration.
- Airspy R2 and Mini DAB calibration uses native receive rates. Preview
  noise with `sdrbox calibrate noise airspy` or add `--antenna bench` to
  save readings for comparison.
- Select a receiver on the antenna coverage map, expand the display,
  compare compatible surveys and export results as CSV or JSON.

### Changed

- Larger responsive RF and traffic maps, keyboard navigation and section
  links that work with browser history.
- Terrain shadows reuse calculations across bands and limit memory and
  sampling work. Surveys skip incomplete skylines.
- DAB acquisition respects configured antenna power and driver settings.
  Check bias tee safety before connecting an antenna.

### Fixed

- The Debian installer ignores older files in `dist/` and verifies the
  installed package versions before reporting success. A previous Vulkan
  build stays out of installs that skip GPU acceleration.
- RF map version mismatches and failed refreshes now clear obsolete data
  and explain how to recover. Walking surveys wait for a fresh location.
- GPS validates position and satellite messages. Snapshots use the saved
  correction to centre the software search so a driver ignoring or
  rounding it cannot bias the result. Clock saves recheck the receiver
  and reject stale, simulated and unreliable readings.
- Carrier estimates exclude the receiver's DC peak and account for a
  shared sampling clock. Airspy firmware corrections reject simulated
  and incompatible log entries.
- The CLI distinguishes inconclusive DAB measurements from an external
  reference mismatch and keeps both out of the calibration log. Driver
  discovery skips unrelated audio plugins for fully specified stations.
- Release preparation waits for GitHub to list a newly created draft before
  uploading assets, with four bounded retries and a single creation attempt.

## [0.12.0] - 2026-12-18

### Added

- The packaged dashboard prepares a token and self-signed certificate at
  startup. Use `sdrbox certificate` to manage the certificate and check its
  [fingerprint](docs/dashboard.md#https-and-certificates) before signing in.
- [SECURITY.md](SECURITY.md), with the supported-version policy, GitHub private
  vulnerability reporting as the primary route, a detail-free contact fallback,
  disclosure expectations and safe research boundaries.
- Release evidence now includes a tagged-source SPDX JSON SBOM, a deterministic
  machine-readable release inventory and GitHub build-provenance attestations
  covering every published asset and the unified checksum manifest itself.
- [docs/support-levels.md](docs/support-levels.md), which distinguishes an
  implemented path from simulated, packaged, recorded-signal, physical-device
  and endurance evidence, with a qualification-record template.
- `bias_tee:` on a radio in the stations file, a **Bias tee** field in the
  dashboard's station editor, a **bias tee** tag on stations and radio cards
  that power the antenna socket, the setting in **About this radio**, and
  `sdrbox bias-tee status|info|set`. Which radio has one, voltage, current
  and how each job gets it: [docs/bias-tee.md](docs/bias-tee.md).

### Changed

- The packaged dashboard uses HTTPS on port 8080. Update saved URLs, kiosk
  settings and remote trust configuration. Network logins require TLS by
  default. The dashboard limits concurrent connections, event streams,
  request bodies and login attempts.
- SoapyRemote is disabled until explicitly enabled. A legacy web firewall
  entry for 55132 no longer grants access. Configure individual trusted peers
  in `SDR_SOAPYREMOTE_NETS` using the [edge instructions](docs/security.md#soapyremote-exact-peers-only).
- TDOA recordings default to 8 GiB per run. Node spool usage, map caches,
  RF map imports, replay concurrency and decoder output have explicit limits.
- Backup, restore and unattended profiles now stage one immutable archive,
  enforce compressed/member/expanded metadata budgets, stream regular files,
  reject link and parent-swap races, and publish restored/output files
  atomically. Root-consumed profile state moved to the root-only
  `/var/lib/sdrbox-profile` spool.
- Portable profiles no longer carry `/etc/default/sdrbox` or
  `/etc/sdrbox/tx-enabled`; network, disk-import and transmit authorization
  remain deliberate per-machine choices.
- Root housekeeping now traverses service-owned trees through bounded,
  no-follow directory descriptors. A renamed parent cannot redirect owner
  repair or recording deletion, and unreadable SigMF metadata fails closed.
- The README now labels hardware paths by their actual evidence instead of
  calling every implemented radio “supported”, uses the organization demo as
  the canonical site, includes Windows in the download chooser, puts the
  qualification caveat near the introduction and provides a task-based
  documentation index.
- The primary Linux instructions now install from an explicit stable release
  tag. Following mutable `main` remains documented as the development route.
- Architecture, controller and diagram documentation now describe current
  supervised `sdrdsp` jobs, the dashboard authentication boundary and partial
  real-hardware evidence without retaining obsolete “not yet merged” or
  blanket “not tested on hardware” claims.

### Fixed

- The transmit console signals stop before writing the audit record and
  surfaces audit failures. The HackRF amplifier setting now reaches the
  backend when explicitly enabled.
- Release jobs locate draft assets by numeric release ID and check the
  draft state before uploading. Browser tests use local orbital data and
  offline maps so upstream network delays cannot hold up test teardown.
- Demo dashboard presentation: the Spectrum & RF replay now keeps the RF map's
  empty real-data view distinct from its explicit made-up town, its browser
  test exercises both states, and the dashboard screenshot can be regenerated
  after the themed-page split instead of waiting for a Tracking-only panel.
- ADS-B merging: the merged readsb no longer keeps exiting. A station whose
  gain sdrbox manages (no `gain:` set) is started through `sdrbox gain
  launch`, which rebuilt its command without the merging settings, so its
  readsb served Beast on 30005, the merged readsb's port, and the merged
  readsb exited at every start with "Address already in use". The same
  launcher also dropped a radio's `bias_tee:`, and now keeps every setting.
  When the merged readsb does exit, the health check and the journal now say
  why, in readsb's own words.
- More receiver jobs honour the bias tee (antenna port power) setting. Before,
  `bias_tee: true` on a station reached only readsb, airspy_adsb,
  AIS-catcher and acarsdec, and `options: {biastee: true}` on a radio only
  sdrdsp jobs: OpenWebRX+ got it as a SoapySDR device argument it ignores
  (an Airspy's LNA or SpyVerter stayed unpowered), the HackRF needs
  `bias_tx` not `biastee`, recordings ran `airspy_rx` without `-b` (which
  switches it off), and gain tuning measured without the LNA powered. Now
  one `bias_tee:` on a radio (every job) or a station (wins) reaches
  decoders, sdrdsp, OpenWebRX+ (its own field, per band with a SpyVerter),
  recordings, gain tuning, spectrum, survey, bench and calibration, spelt
  per driver (`biastee`, `bias_tx`, `biastee_rx`). The old `options:`
  spellings still work. Check existing settings before the upgrade, especially
  for DC-shorted antennas. The GPS panel and `sdrdsp multi` retain separate
  settings.
- The bias tee is switched off before a job that does not want it: no
  driver switches it off when a program closes the radio, so a port an
  earlier job powered stayed powered (`sdrbox bias-tee launch`, run by a
  launch hook on Airspy, HackRF and RTL-SDR Blog sticks). A job that asked
  for it on and could not get it does not start.
- `bias_tee: true` is refused where it cannot work: on the bladeRF x115
  (bladeRF 1 has no bias tee; also `bladeRF_adsb` and OpenWebRX+'s bladeRF
  source), and on drivers sdrbox cannot switch.
- Stale hardware claims: the RTL-SDR Blog V4 has a bias tee like the V3
  (4.5 V, 180 mA); the NESDR and bladeRF x115 have none; the Airspy's
  50 mA is a user figure, Airspy publishes none; sdrbox/README's decoder
  table listed readsb, Dire Wolf and multimon-ng as RTL-SDR only.

## [0.11.0] - 2026-12-17

### Added

- Tracks panel: every sender (aircraft, ship, APRS station, pager, sensor)
  over a window, with how often and by which stations it was heard, its
  level per station, a timeline and links: an aircraft and its ACARS, APRS
  stations of one callsign, one sender heard by several radios (which hears
  it best), hunter bursts a decoder understood, senders always heard
  together (never tyre sensors). `GET /api/tracks`, `/api/tracks/one`.
- Fox hunt panel: a live level meter with peak, floor and an optional beep
  on any free radio; readings with bearing and place per hunt; where the
  bearings cross, with a warning for bearings that point away; what else
  the box saw on that frequency (hunter catches, decodes, TDOA fixes);
  GeoJSON and CSV export. `/api/fox`, `/api/fox/reading`, `/api/fox/forget`,
  `/api/fox/export`.
- Live Decoded feed: each decode shows its kind, sender (linked to its
  track), signal level, frequency and radio, new / n-th time / back after
  a gap, other stations that heard it, position and key facts.
- Signal hunter: whether a hunter station runs, what a decoder made of each
  catch, and a button that sends a catch's frequency to the fox meter.

### Changed

- Dashboard: the panels are split over pages by theme, with a row of tabs
  under the header: **Overview** (receivers, stations, health, decodes,
  schedule, OpenWebRX+ bridge), **Decoders** (`/decode`), **Tracking**
  (`/track`), **Spectrum & RF** (`/spectrum`), **Ham radio** (`/ham`),
  **Lab** (`/lab`), plus **Map** and **Transmit**, which now carry the same
  tabs. Each page loads only its own panels; `/track#p-tdoa` opens a panel
  from anywhere. A panel's extension names its page (`page = "track"`).
  The demo website's dashboard replay has the same six themed controller
  pages; the dedicated Map and Transmit pages remain live-only.
- One install and update procedure for a Debian 13 or Ubuntu 26.04 PC,
  `sudo ./scripts/01-install.sh --with-debs`, at the top of the README and
  of [docs/install.md](docs/install.md), with a table of the other routes
  (packages only, release `.deb` files, images) and what each leaves out.
  The README used to lead with `build-debs.sh --install`, which skips
  Docker, backports and the decoders.
- [docs/troubleshooting.md](docs/troubleshooting.md): "Radios disconnect",
  how to read the kernel log (a replug, error -71 on the link, a program
  that lost the radio) and what to do for each.

### Fixed

- OpenWebRX+ lost a radio for good after it dropped off USB for a moment:
  the compose file gave the container a copy of `/dev/bus/usb` made at
  start, so the radio's new device number never appeared inside and
  OpenWebRX+ stayed on "no more SDR devices available" until the next
  restart (33 minutes on a real box). The container now bind-mounts
  `/dev/bus/usb` with `device_cgroup_rules: ["c 189:* rwm"]`, and sees a
  radio that comes back. `01-install.sh` applies the compose file to an
  existing OpenWebRX+ container on every run, so an update brings it in.
- On a PC the distribution's `soapyremote-server` (SoapySDRServer as root
  on every interface, enabled when the package installs) lent the radios to
  anyone on the LAN. `01-install.sh` and the `sdr-box` package turn it off
  once; `--check` reports it. Edge nodes keep their own server.

## [0.10.1] - 2026-12-17

### Added

- RF map: measured points, a real survey. **Measure here** takes a noise
  reading with a radio at the map's frequency, placed at this device's
  position, a clicked spot or the box (GPS fix); **Start walking** repeats
  it as you move. Readings build the map with the open data: near them
  the heatmap follows them, far away it is the estimate. Dots per reading,
  a measured layer, CSV export and import. A radio busy with a station
  pauses it for each reading.

- RF map: get the open data (masts, power lines, railways, land use) for
  the area from the panel with one click, kept on the box per area and used
  offline after; import transmitter lists, OpenCelliD, WiGLE or Overpass
  files from the browser; see what is kept, how much of the map it covers
  and how old it is, and forget an area. A ready-made Overpass query for a
  box that is never online. `sdrdsp rfmap query`, `data`, `forget`,
  `import --replace`.
- RF map: **Pick a spot… > Map this spot** surveys another place than the
  box (a hilltop, a field-day site) without moving the box.
- RF map: the real map goes above or below the heatmap with its own
  opacity and the heatmap's (two sliders, a swap button, each side keeps
  its values); above, the map is blended in so the noise colours stay
  strong.

- Antenna survey: a list of bands to tick for the noise check (broadcast,
  aviation and marine, amateur, ISM, and satellite downlinks such as weather
  satellites at 137 MHz, Inmarsat, Iridium, HRPT and GPS L1). Bands a
  radio can't reach are skipped with a note.
- Antenna survey: new "GPS satellites" job draws a sky view of which
  directions and elevations the antenna hears GPS satellites from.

### Changed

- RF map: no made-up town any more when the box knows nothing about the
  area: the real map alone with what is missing. The demo scene is a
  checkbox ("made-up demo town") to try the panel.

- CI rides out outages of outside services
  ([docs/testing.md](docs/testing.md#outside-outages)): job containers come
  from Amazon's copy of the official Docker images instead of Docker Hub
  (repository variable `CI_REGISTRY` switches registry), `apt-get` repeats a
  run that failed on a mirror or network error and then moves to a second
  official mirror, Docker Hub pulls on runners go through `mirror.gcr.io`
  first, and pinned downloads retry. Real failures (a missing package, a
  conflict, a failing test) still fail at once.
- Dashboard, map and transmit pages share one stylesheet (`static/base.css`)
  and every panel follows the same conventions: one size for buttons and
  fields, the same sub-headings, empty-state lines and notices
  ([docs/dashboard.md](docs/dashboard.md#one-look-on-every-page)).

### Fixed

- `01-install.sh --with-debs`, `build-debs.sh --install` and `11-sdrdsp.sh`
  failed with "Packages were downgraded and -y was used without
  --allow-downgrades" when the installed packages sorted higher than the
  fresh build (one from another branch, or built after the version bump but
  before the release tag reached the clone). They now install this
  checkout's build anyway and say which installed version was newer.
  Builds between releases are versioned by commit time,
  `0.10.0+git20261217.134512.ge1b094d`, which only grows on main, instead of
  the commit count since the tag. The package-upgrade CI job now also
  reinstalls an older-sorting build.
- RF map: with a position but no data for the area, the panel said only
  "run `sdrdsp rfmap fetch`", and a fetch run by hand as another user went
  to a folder the dashboard never reads. Data for a new place replaced the
  old one, imports of a second list replaced the first, and a map larger
  than the fetched area looked quiet outside it without a word: now areas
  add up, imports merge, and the panel says how much of the map the data
  covers. A see-through heatmap below the real map no longer shows a grid
  of seams between its cells.

- Dashboard: the Message log and Captures panels lost their **Hide** button
  and jump-bar link at the first live update. Dark mode: text fields in the
  Gain, Antenna survey and other panels were white, links (RF map places,
  "How it works") were dark blue, and the GPS sky, APRS polar plot and
  gadget badges used light-only colours. WSPR and APRS, Gadgets and Pagers
  no longer show empty headings when there is nothing to show.
- GPS: the clock calibration and the decoded-feed line are written before
  the measurement counts as finished (a test that read the feed right after
  could miss it).

- Antenna survey "Extra bands": plain numbers are now MHz (`144:146`,
  `430-440`, `1090`), units are case-insensitive, each band may be up to
  100 MHz wide, and every mistake gets its own message instead of the
  misleading "at most 50 MHz wide".
- Antenna survey wizard keeps what you typed when the panel refreshes.
- Every frequency box reads text the same way
  ([docs/dashboard.md](docs/dashboard.md#typing-frequencies)): the pager
  channel refused `439.9875` and the gain tuner tuned `144.8` as 144.8 Hz;
  a plain number is now MHz below 100 000 everywhere, and `m`/`g` suffixes
  work in any case (also `sdrbox gain tune`, `bench --freq`, `--carrier`).
- Live spectrum: the width menu offers only rates the radio takes. An
  Airspy asked for 2.4 MS/s silently kept 10 MS/s and an RTL-SDR above
  3.2 MS/s kept its old rate, so signals showed at the wrong frequency;
  `sdrdsp` now refuses such rates on every receive path with the rates that
  work, and checks an Airspy against what the radio itself reports (R2 or Mini).
- Live spectrum: converter boards count (bladeRF XB-200, RTL direct
  sampling, Airspy SpyVerter), the radio's `ppm` corrects the axis, and a
  radio that is unplugged or held by another program gets a message instead
  of a traceback.
- TDOA capture refuses a shared rate one of the radios would ignore (an
  Airspy at the default 2.4 MS/s), naming the node; 2.5 MS/s suits all four.
- Two tests that failed now and then on a busy runner (demo feed, spectrum
  status).

## [0.10.0] - 2026-12-16

### Added

- Unattended running ([docs/maintenance.md](docs/maintenance.md)):
  `sdrbox clean` (hourly `sdrbox-clean.timer`, enabled by the package) frees
  space when the data or system disk drops below `MIN_FREE_GB` (apt cache,
  dangling Docker layers, journal to 256 MB, then the oldest unprotected
  recordings) and hands files that `sudo` runs left in `/var/lib/sdrbox`
  back to the service user; `sdrbox doctor` shows the last run. Alerts
  (`alerts:` in the stations file: ntfy, a JSON webhook or e-mail) on new,
  lasting and resolved health problems; `sdrbox alerts test`. sdrbox pings
  the systemd watchdog (`WatchdogSec=180`) so a hung service restarts; the
  Raspberry Pi images turn on the hardware watchdog.
- Ham info panel: the magnetic field at the station. Declination, inclination
  and field strength from the built-in World Magnetic Model WMM2025; the
  nearest INTERMAGNET observatory with a local K estimate per 3 hours, H
  deviation and rate of change; Hp30 (GFZ), Dst and the solar wind at L1 (Bz,
  Bt, speed, density) with a storm outlook and warnings
  (`sdrdsp/geomag.py`, `sdrdsp spacewx --observatory`).
- Ham info panel: local weather from Open-Meteo (now, 24 h, 3 days, pressure
  tendency) with radio hints: thunderstorms, gusts, icing, heavy rain, fog and
  a 24-hour tropo ducting strip (`sdrdsp/localwx.py`).
- Change the station position from the dashboard without `--allow-edit`
  (latitude/longitude, Maidenhead locator or the browser's position): saved in
  `/var/lib/sdrbox/location.yaml`, which wins over the stations file's
  `location:` in sdrbox and sdrdsp; `--lock-location` turns it off.
- **Restart SDR box suite** button: `sdrbox-suite-restart.path` (root) updates
  the ADS-B map, restarts OpenWebRX+ and sdrbox (`POST /api/suite/restart`).
- GPS on every radio that reaches L1 (Airspy, HackRF, bladeRF, RTL-SDR),
  receive only ([docs/gps.md](docs/gps.md)). `sdrdsp gps` records 1575.42
  MHz, finds the satellites and their Doppler to a fraction of a hertz, and
  measures the radio's clock error against the Doppler the broadcast
  ephemeris predicts: a few parts per billion from one second of signal,
  without a 10 MHz input. `sdrdsp gps fix` gets a position from a 60 s
  recording with GNSS-SDR and keeps the ephemeris it decoded. Checked on
  GNSS-SDR's public CTTC recording (fix within 10 m, satellites agreeing to
  0.03 Hz).
- GPS panel and background snapshots: `sdrbox serve` borrows idle radios
  (lease `gps capture`, giving way to any station) for a snapshot every
  30 min and a fix every 12 h once 4+ satellites are heard; sky plot, clock
  per radio next to its `ppm:`, **Apply** (writes `ppm:`), **Use as
  station location**. Precise clock readings go to the calibration log.
  `gps:` section in the stations file; the bias tee stays off unless a
  radio is listed under `gps: bias_tee:`. `sdrbox gps status`,
  `sdrbox serve --no-gps`, `GET /api/gps`.
- Gain and sensitivity per radio and band ([docs/gain.md](docs/gain.md)):
  sdrbox knows each radio's real gain stages (RTL tuner table, Airspy
  LNA/MIX/VGA and linearity/sensitivity presets, HackRF AMP/LNA/VGA,
  bladeRF lna/rxvga1/rxvga2) and passes one setting to every program.
  Stations without a gain of their own are auto-tuned right before they
  start when the radio has no fresh setting for the band (`sdrdsp
  autotune`: noise-floor knee, ADC headroom, clipping and intermodulation
  detection), stored per radio serial and band, re-tuned when a station
  moves to another band, and refined from decoded traffic (`refine:
  observe|explore`). Stations file: `autotune:` section, `gain: tune`,
  `gain: agc`, `gain_stages:`. Dashboard panel "Gain & sensitivity" (stage
  sliders, pin per band, Tune now with a floor/SNR chart, policy, TX stage
  caps), `sdrbox gain show|stages|tune|pin|unpin|forget`, `GET /api/gain`.
  The gain store is in backups.
- rtl_433 stations print `rssi`/`snr`/`noise` per message (`-M level`).
- Several ADS-B receivers on one map: each ADS-B station (RTL-SDR, Airspy,
  HackRF, bladeRF; readsb or dump1090) now serves Beast on its own port
  (30200 + the radio's place in `devices:`), and `sdrbox serve` runs a
  merged readsb that reads them all and serves port 30005 for the map
  (and takes Beast from other feeders on 30004). Before, a second ADS-B
  station could not open port 30005 and kept restarting, so only one radio
  reached the map. Optional `adsb:` section: `merge`, `beast_port`,
  `beast_in`, `window` ([docs/adsb.md](docs/adsb.md#several-receivers-on-one-map)).
- ADS-B receivers panel on the dashboard and `sdrbox adsb compare`: per
  receiver message rate, aircraft, aircraft only it heard, furthest range,
  range per 15° direction (polar plot) and median signal against the other
  receivers on the same aircraft, to compare antennas, directions and
  radios. `GET /api/adsb/compare`, `POST /api/adsb/compare/reset`.
- Antenna survey panel on the dashboard: on demand, a wizard asks per radio
  what to listen to (ADS-B, AIS, APRS, what already runs, or only noise) and
  about its antenna (all-round or directional, heading, beamwidth, height,
  place), listens for a chosen time and measures coverage from the decodes
  with a position: per antenna the furthest target per 10° sector, gaps
  (short or silent directions) with their likely cause, the measured
  pattern against the declared heading, the radio horizon (and the terrain
  skyline with DEM tiles), a noise check per band, the composite of all
  radios, a comparison with the previous survey, and advice. Starts and
  stops the decoders it needs; a busy radio is only taken over when asked
  and its station restarted afterwards. `sdrbox survey list|show|analyse`,
  `GET /api/survey/layer` for maps, and an "antenna survey" overlay in the
  RF map ([docs/antenna-survey.md](docs/antenna-survey.md)).
- `python3 -m sdrdsp.panel horizon`: the terrain skyline per sector around
  the antenna, for one or more antenna heights.
- Traffic map page (`/map`, **Map** in the dashboard's header): everything
  decoded with a position on one map, a layer per kind (APRS with plain,
  compressed and Mic-E positions, objects and digipeated/direct; aircraft;
  ships; rtl_433 sensors with GPS; radiosondes and other positioned decodes;
  WSPR spots as locator squares; satellites with footprint and ground
  track), the box and its nodes, measured antenna coverage and ADS-B range
  per receiver when present, range rings, Maidenhead grid, day and night.
  Trails, a 15 min to 7 day window, a replay slider, a filterable list and
  details with distance and bearing. `GET /api/map/traffic`,
  `GET /api/map/satellites`, optional `map: satellites:`
  ([docs/traffic-map.md](docs/traffic-map.md)).
- Pagers panel on the dashboard (POCSAG decoder, receive only): listen live
  on any radio with multimon-ng (DAPNET 439.9875 MHz by default, another
  channel and the speeds POCSAG 512/1200/2400 and FLEX to choose), the
  latest pages and most-paged RICs from the message store, decoding a SigMF
  recording with sdrdsp's own decoder, and a self-test. Shows the region's
  note when paging is protected (Switzerland). `GET /api/pagers` and friends
  ([docs/dashboard.md](docs/dashboard.md#pagers-panel)).
- `sdrdsp gadget pocsag decode` reads every speed (`--baud auto`, the
  default), splits a recording into transmissions, reads long recordings
  in blocks (`--max-seconds`) and gives each page its speed and time.
- `sdrbox firmware calibrate airspy`: show, store or erase the clock
  correction an Airspy keeps in its own flash (0x20000), so every program
  gets it without a `ppm:` line; `--from-log` adds the latest
  `sdrbox calibrate ppm` result. Same guards as `flash` (serial typed,
  previous value saved). Written through libairspy, since Debian and Ubuntu
  ship no `airspy_calibrate`
  ([docs/firmware.md](docs/firmware.md#sdrbox-firmware-calibrate-airspy)).
- `sdrbox firmware status` shows each Airspy R2's and HackRF's clock source
  (locked to the 10 MHz reference, or on its crystal, or "replug: the
  reference came after power-up") and the Airspy's stored correction, and
  warns when the stations file says `clock: external` but the radio is not
  on it, or when a `ppm:` line would correct an Airspy twice.
- `sdrbox rtl-eeprom`: every RTL-SDR stick's EEPROM (strings, serial, tuner,
  flags), `backup`, `restore`, and `bias on|off` for the RTL-SDR Blog
  driver's bias-tee-always-on bit, with a backup first, the serial typed,
  and a warning for Blog V4 sticks whose strings were changed
  ([docs/firmware.md](docs/firmware.md#rtl-sdr-the-eeprom)).
- `sudo sdrbox tx on|off|status`: an administrator turns the TX page on
  or off without restarting sdrbox (`/etc/sdrbox/tx-enabled`), and sees what
  it still needs. `serve --allow-tx` keeps working.
- Dashboard **Sensors** panel and `sdrbox sensors`: every ISM sensor rtl_433
  hears as a card with temperature, humidity, pressure, wind, rain, UV,
  light, power, energy, air quality, battery and signal in common units,
  min/max, the trend over the last hour and a chart; name or hide sensors;
  passers-by and tyre sensors filtered out by default
  ([docs/dashboard.md](docs/dashboard.md#sensors-panel)).
- **Callsign log** panel and `sdrbox calls list|show`: every callsign heard on
  APRS and WSPR with country, first/last heard, count, distance, last message
  and path, per-callsign history, notes and stars, CSV export
  ([docs/dashboard.md](docs/dashboard.md#callsign-log)).
- **Clean up recordings** panel and `sdrbox recordings list|clean|keep`: disk
  use per recordings folder, delete by age, size or pick after a preview,
  Keep mark for SigMF recordings; `recordings: {allow_delete: false}` turns
  deleting off ([docs/dashboard.md](docs/dashboard.md#clean-up-recordings)).

### Changed

- `sdrbox firmware flash airspy` reads the Airspy's stored clock
  correction before and after the write, keeps it in the backup note, and
  prints the command that puts it back if the write changed it.
- Message log: time window, "Show more", click a sender to search for it.
- The firewall's default ports add 30003, 30004 (merged readsb) and the
  range 30200-30399 (each ADS-B receiver's own ports); `SDR_FIREWALL_PORTS`
  now takes ranges. An existing `/etc/sdr-box.conf` keeps its own list: add
  `30003 30004 30200-30399` there.
- `sdrbox adsb env` writes the merged readsb's port (30005, or
  `adsb: beast_port:`) as the map's `BEASTPORT`.

### Fixed

- TX page: on an installed box it now uses `/etc/sdrdsp/tx-bands.toml` (it
  read only the built-in bands) and runs sdrdsp like every other feature;
  a plain number is MHz (`432.5`) with a live band hint; editing the form
  after Arm drops the armed request; Transmit stays grey until the callsign
  matches and cannot fire twice; the radio's own station is listed under
  "Pauses"; only TX options (`xb200`) reach sdrdsp; a failing sdrdsp is
  shown instead of retried every second; "sdrbox not reachable" when the
  page loses the box; the audit view reads only the end of the log.
- `sudo sdrdsp ...` (rfmap, context, prop, spacewx) no longer leaves root-owned
  caches in `/var/lib/sdrbox` that the service then can't update: sdrdsp
  hands them back to the folder's owner when it ends.
- Workbench: Compare showed one run's view instead when opened within 1.5 s
  of starting a replay. Nightly: the flake hunt's two failures (a test that
  assumed root, a browser test that could not run twice).
- `sdrdsp invent gps-tof --live` (and `echo-tof`) on an RTL-SDR or HackRF
  tuned a quarter of the sample rate off the signal (512 kHz at 2.048 MS/s)
  and then refused its own recording; spread signals are now tuned right on
  the frequency, and recordings slightly off L1 are shifted instead of
  refused (found on a real RTL-SDR).

## [0.9.0] - 2026-12-16

### Added

- OpenWebRX+ bands: about 45 built-in bands (IARU Region 1 and European
  allocations: HF ham and broadcast, airband, ACARS, ADS-B, marine/AIS, DAB+,
  PMR446, CB, ISM 433/868/2400/5800, weather and amateur satellites, 13 cm,
  6 cm) in groups `ham broadcast aviation marine pmr ism satellite utility`.
  A station lists bands, groups or `all`; groups and `all` keep only what the
  radio reaches. `sdrbox openwebrx bands` shows which radio gets which band
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#profiles)).
- Eleven new `sdrdsp invent` experiments, all runnable on an Airspy R2 and a
  HackRF One (docs/inventions.md, "Wave 4"): `gps-tof` (GPS satellites,
  Doppler and the sub-millisecond time of flight from C/A correlation),
  `echo-tof` (DAB+ echo delays and extra path; a cable's velocity factor),
  `moon-echo` (the GRAVES radar's Moon echo found at its predicted bistatic
  Doppler, 2.5 s of flight), `faraday` (ionospheric electron content from
  polarisation fades of cubesat beacons), `johnson-noise` (noise figure from
  a resistor in ice and hot water), `radio-check` (ppm, image rejection,
  phase noise, DC spike, spurs, clipping), `gain-linearity` (1 dB
  compression and dynamic range per gain setting), `talk-o-meter` (speech
  versus music on an FM station), `sky-bingo` (a daily ADS-B plane-spotting
  card), `band-music` (a band's activity as a WAV melody) and `fuzz`.
- `sdrdsp invent run fuzz all`: a fuzzer for the box's own parsers and
  experiments (damaged logs, edge-case IQ, broken SigMF, Flipper `.sub`,
  Mayhem `.C16`, APRS, POCSAG, odd `--set` values) that reports every crash
  with its place and a command to reproduce it. The test suite runs it on
  every target.
- RF map: a real street map over the RF layer (translucent, the default) or
  under it, with a slider for how much of it shows; tiles come through
  sdrbox (`/api/basemap`), cached in `<data dir>/tiles` so an offline box
  keeps the ones it has seen and the RF layer works without any. The source
  is OpenStreetMap by default (credited, a real User-Agent, two downloads at
  a time, tiles kept 7 days, a pause after errors), or `sdrbox serve
  --map-tiles` with another URL, a folder of tiles, or `off`.
- RF map: **Set the box's position** puts the box on the map (click, drag
  to move, zoom, type lat/lon, or this device's position) and saves it as
  the stations file's `location:` (`PUT /api/location`, needs
  `--allow-edit`; a backup is kept). The RF map and new jobs use it at
  once. Edge nodes can be placed too (`remotes: <name>: location:`).
- RF map: every station with a place is drawn (this box, edge nodes, TDOA
  nodes); stations at the same spot are spread on a small ring with lines
  back to it, and hovering the spot lists them all.
- `sdrdsp invent live` runs the text experiments straight from a radio:
  aprs through Dire Wolf on sdrdsp's FM audio, ism-census through rtl_433
  on a 250 kS/s IQ slice, pmr446, spectrum-watch and coax-light through a
  power sweep (SoapySDR step sweep on any radio, hackrf_sweep on a HackRF
  for wide spans, `--span` to move it). wspr and clocks run live too: wspr
  decodes 2-minute blocks with wsprd. Every experiment that a radio can do
  is in that radio's menu and in the Invent panel; the others are listed
  with the reason (range, a missing converter, two coherent channels, a
  BLE/WiFi sniffer). `sdrdsp invent live-list` and `invent show` list the
  Airspy and HackRF verdicts ([docs/inventions.md](docs/inventions.md#which-radio-runs-which-experiment)).
- Ham info panel and `sdrdsp spacewx`: solar flux, sunspot number, Kp and A,
  X-ray class with a 6-hour sparkline, recent flares, >=10 MeV protons, the
  NOAA R/S/G scales, SWPC alerts and the 3-day forecast; a 24-hour band
  outlook (160 m to 23 cm) with MUF, LUF and foF2; sunrise, sunset, grey
  line and aurora odds; the next satellite passes; decodes per band and
  hour, ADS-B aircraft, WSPR spots and APRS stations from the box itself;
  and checked references (IARU Region 1 band plans, USKA, OFCOM, CEPT
  T/R 61-01, SWPC, KC2G). Fetched in the background into a cache, each
  source at its own pace with a timeout: the page never waits, and offline
  it shows the cached copy with its age (`GET /api/hamwx`,
  `POST /api/hamwx/refresh`, `sdrbox serve --spacewx-dir`,
  `--spacewx-offline`). Docs: docs/ham-info.md.
- Dashboard page budget: `perf/dashboard-budget.json` caps what the page
  costs a browser (first load, live event sizes, requests per minute,
  drawing time per update, main-thread time, DOM size, memory growth);
  the "Dashboard in a browser" CI job checks it and writes the numbers to
  the job summary.
- Dashboard: a bar under the header jumps to each panel, and every panel
  can be folded away (remembered per browser).
- Signal-path regression guard: `sdrbox perf check` holds every guarded
  number of a report to `perf/baselines.json` (per distro, processor and
  mode) and fails CI when one moves past its tolerance; `sdrbox perf
  baseline` records them. New `tx` benchmark area (`sdrdsp perf --areas
  tx`): Morse keying and APRS AFSK timing, and the `tx-test` and gadget
  transmit flowgraphs into a stand-in radio (samples, latency, key edges,
  carrier error, peak level, underruns, CPU). RX results now carry CPU per
  channel; each area its peak memory; the GPU rows the memory of a
  32-channel plan and the GPU-vs-CPU channel error. Speeds are scaled by a
  machine speed index timed in the same run
  ([docs/benchmarks.md](docs/benchmarks.md#regression-guard)).
- `sdrdsp cpu`: the CPU's SIMD level (x86-64-v1 to v4, NEON/ASIMD on the
  Pi 3/4), what numpy dispatches to, VOLK, Vulkan, CUDA and OpenCL, with
  advice; in `sdrbox doctor` too, and the dashboard's Benchmarks panel shows
  the CPU level and VOLK state (docs/acceleration.md).
- VOLK (GNU Radio's SIMD kernels) is profiled for each CPU it meets:
  `sdrdsp volk status|profile|path`, `sdrdsp-volk.service` at every boot at
  idle priority (a no-op on a known CPU, so live sticks moved between PCs
  re-tune themselves), profiles in `/var/lib/sdrdsp/volk/<cpu id>`. sdrdsp
  sets `VOLK_CONFIGPATH` itself; shells and desktops get it from
  `/etc/profile.d` and `environment.d`.
- Optional CUDA channelizer (`--accel cuda`, and first choice of `auto`)
  when CuPy is installed and passes its check; falls back to Vulkan, then the
  CPU, also mid-stream. Never shipped in the images. `sdrdsp accel` and
  `sdrdsp perf` time it beside Vulkan and the CPU.
- docs/acceleration.md: which CPU and GPU features are used, VOLK, and why
  OpenCL, Windows ML, DirectML and VESA are not (research, with patterns from
  the Recordbox STEMS GPU work).
- One list of what the SDR box offers on every platform
  (`sdrbox/src/sdrbox/components.txt`): sdrdsp, decoders, ADS-B on every
  radio, AIS/ACARS, more decoders (SatDump, WSJT-X, fldigi, welle.io,
  gnss-sdr, gr-satellites), desktop apps, GPU, kiosk, OpenWebRX+, with what
  the PC install, the live USB images (and systems installed from them) and
  the Raspberry Pi images install by default. `scripts/01-install.sh`, both
  image builds and the netinstall ISO's first boot install from it
  (`scripts/components.sh`); the image builds fail when a default is missing.
  `sdrbox extras` shows what a box has and adds the rest
  (`sudo sdrbox extras install <id>`); `01-install.sh --no-extras` /
  `--skip-extras` ([docs/platforms.md](docs/platforms.md)).
- The Raspberry Pi images now carry sdrdsp with GNU Radio (new
  `scripts/11-sdrdsp.sh`): live spectrum, watches, burst hunter, gadgets,
  live experiments and transmit work on a Pi as on the PC.
- The PC install now installs ADS-B (readsb, airspy_adsb, bladeRF_adsb),
  AIS-catcher, acarsdec and the extra decoders by default, as the images do.
  The live USB images gain the extra decoders.
- Radio menus: a feature whose programs are not installed stays listed with
  "not installed on this box: sudo sdrbox extras install <id>". New "Try it
  with another program" entries free the radio, tuned for FT8 (WSJT-X),
  DAB+ (welle.io), Meteor-M images (SatDump), cubesats (gr-satellites) and
  GPS (gnss-sdr), within each radio's range.
- docs/platforms.md: components x platforms and features x radios, generated
  from the code (`tools/make_platform_matrix.py`, checked in CI).
- TX page in the dashboard (`/tx`, the **Transmit** link) for licensed
  amateurs: CW beacon, NBFM test tone, APRS packets with your callsign, or
  playback of one of your own IQ recordings, from the HackRF or the bladeRF.
  Off unless `sdrbox serve --allow-tx`, a dashboard token and `licence:
  callsign` are all set. Arm (power limits, `sdrdsp tx-test --check` against
  the TX band allowlist), confirm by typing the callsign, a big STOP button,
  a hard time limit, the TX guard pauses nearby receivers and sdrbox holds
  the radio meanwhile; every step goes to `/var/lib/sdrbox/tx-audit.jsonl`
  (`tx_console:` section, docs/transmit.md). OpenWebRX+ stays receive-only.
- `sdrdsp tx-test` modes `aprs` (AX.25 via AFSK1200, `--aprs-text`,
  `--packets`) and `playback` (`--file`, CW ID before and after), `--text`
  for the CW/MCW message, `--max-seconds`, `--check` (the plan as JSON, no
  GNU Radio needed), a device with Soapy args (`hackrf:serial=...`), and
  `sdrdsp tx-bands` (the allowlist as JSON).
- Every receiver's dropdown in the dashboard now lists everything that radio
  can do, from one capability table (`sdrbox/src/sdrbox/capabilities.py`):
  explore (free for SDR++ / GNU Radio), live spectrum, decoders, watches,
  the burst hunter, a Meteor recording, the live experiments, and its
  hardware facts. What the hardware cannot do stays listed, greyed out,
  with the reason. A pick runs as a menu station `<feature>@<radio>` under
  the same lease and TX guard. `GET /api/features`,
  `POST /api/devices/{name}/features/{id}/start`
  ([docs/dashboard.md](docs/dashboard.md#every-radios-menu)).
- `sdrdsp invent live`: the experiments on a live stream, IQ from a radio
  in blocks, or text from a decoder pipe, a growing log or an sdrbox
  station's feed; one JSON result per update. Refuses a radio an sdrbox
  station holds, skips blocks while the TX guard is active.
  `sdrdsp invent live-list`; `run: sdrdsp`, `command: invent` stations
  ([docs/inventions.md](docs/inventions.md#live-input-sdrdsp-invent-live)).
- Device key `upconverter:` (`spyverter`, `ham-it-up` or the LO, e.g. `120M`):
  the only thing that makes sdrbox count HF through a converter. Health
  warns about a station `offset:` on a device that declares none.
- Ships and aircraft messages: `decoder: ais-catcher` (AIS, 162 MHz, with
  AIS-catcher's ship map on port 8100) and `decoder: acarsdec` (ACARS,
  131 MHz, Europe's channels by default, `channels:` for others), on all
  four radios and on edge-node radios. AIS-catcher drives an RTL-SDR, Airspy
  or HackRF itself and acarsdec an RTL-SDR or Airspy; the other cases get a
  slice of IQ from the new `sdrdsp iq`. `scripts/10-ais-acars.sh` builds
  AIS-catcher v0.71, libacars v2.2.3 and acarsdec v4.7 at pinned commits
  (also in the live and Pi images); new message kind `acars`;
  `sdrdsp testsignal --ais N`; CI job "AIS and ACARS build";
  docs/ais-acars.md.
- The dashboard's station editor refuses a decoder the radio cannot run when
  you save (with the reason), offers the decoder names, and takes the names
  people type (`multimon-ng`, `ais`, `acars`, `dire wolf`). The "only one
  station may autostart" error says how to fix it.
- Gadgets in the spirit of the Flipper Zero and PortaPack Mayhem,
  `sdrdsp gadget ...` ([docs/gadgets.md](docs/gadgets.md)): `convert`
  (Flipper `.sub` RAW/BinRAW and Mayhem `.C16`/`.C8` to and from SigMF),
  `pulses` (ProtoView-style analyzer: frames, PWM/pulse-distance/Manchester,
  bits, chip family), `hunt` (signal hunter: a SigMF snippet and a
  `hunt.jsonl` line for every burst; also a `run: sdrdsp`, `command: hunt`
  station), `bestiary` (every rtl_433 device type heard, rarity and
  achievements, IDs hashed), `fox` (fox-hunt level bar and rising beep),
  and for licensed amateurs `paint` (text or pictures on a waterfall),
  `pocsag` (make and decode pages) and `chat` (AX.25 AFSK 1200 messages).
  The three that can transmit write a SigMF file by default and go on air
  only with `--tx`, inside an allowed band, with a callsign and Morse ID,
  through the TX guard. No replay of others' remotes, no rolling-code
  attacks, no jamming.
- Dashboard **Gadgets** panel and `GET /api/gadgets`: the bestiary from
  the message store and the hunter's latest catches.

- APRS (`decoder: direwolf`) and pager (`decoder: multimon`) stations run on
  an Airspy, HackRF or bladeRF, and on a radio on an edge node: `sdrdsp rx`
  demodulates NBFM and feeds the decoder the audio rtl_fm would. HackRF,
  bladeRF and remote RTL sticks tune 250 kHz off the channel (DC spike);
  `offset:` (upconverter) now works for these stations on an RTL stick too.
  The job log says when the sdrdsp package (GNU Radio) is missing. The setup
  wizard offers APRS on the Airspy when no RTL stick is left for it.
- rtl_433 stations on an Airspy or HackRF ask for a rate the radio can do
  (2.5 and 2 MS/s) instead of rtl_433's 250 kS/s, and refuse an Airspy rate
  it cannot sample at. dump1090 on a non-RTL radio points to `decoder: readsb`.

- bladeRF in `sdrbox firmware`: FX3 firmware (`bladerf-fx3`) and FPGA images
  from Nuand's pages, checked against Nuand's published SHA-256: the
  standard hosted image (`bladerf-hosted`, v0.14.0 to v0.16.0), the ADS-B
  decoder (`bladerf-adsb`) and bladeRF-wiphy (`bladerf-wiphy`, xA9 only).
  New `load` (FPGA into RAM, no flash write) and `erase-autoload`; `flash`,
  `restore` and `recover bladerf` (FX3 bootloader) cover the bladeRF too.
  It detects the model and FPGA size, picks versions from the same Nuand
  release as the installed libbladeRF, refuses images of another size, the
  ADS-B or wiphy image into flash, and FX3 updates over a stored FPGA, and
  backs up the flash regions it replaces
  ([docs/firmware.md](docs/firmware.md#bladerf-fx3-firmware-and-fpga-images)).
- ADS-B on a bladeRF: a `decoder: readsb` station on a bladeRF runs Nuand's
  ADS-B FPGA through `bladeRF_adsb` into readsb (`lna:`, `vga1:`, `vga2:`);
  `06-adsb.sh` builds `bladeRF_adsb` at a pinned commit and fetches the
  verified FPGA image ([docs/adsb.md](docs/adsb.md#with-a-bladerf)).

- `sdrbox firmware` grows a HackRF firmware catalogue: stock (any release),
  Mayhem stable and Mayhem nightly, with images per board
  (`--board one|pro|portarf`). `sdrbox firmware list` shows each one's
  releases and how each is verified; `backups` and `restore` put the
  previous flash back (backups now carry a `.json` note with the SHA-256).
- Model detection and guards for `sdrbox firmware`: HackRF board ID, revision
  and host tools version, Airspy model and board ID, USB port, hubs and link
  speed, and which program holds a radio open. It refuses images for another
  board, stock releases older than the board revision supports, host tools
  too old for r9/r10 boards, old Mayhem on an H4M (`--portapack`), and
  radios in use; it warns about hubs, slow
  links and PortaPack batteries
  ([docs/firmware.md](docs/firmware.md#what-it-checks-before-writing)).
- ADS-B on a HackRF: a `decoder: readsb` station on a HackRF uses readsb's
  own HackRF driver (`06-adsb.sh` now builds readsb with `HACKRF=yes` and
  rebuilds an older build without it). `gain:` is the LNA (0-40 dB),
  `vga_gain:`, `amp:` and `bias_tee:` are optional
  ([docs/adsb.md](docs/adsb.md#with-a-hackrf)).
- ADS-B on an Airspy: a `decoder: readsb` station on an Airspy runs
  `airspy_adsb` (12 MHz on an R2) into readsb, which still feeds the map.
  `06-adsb.sh` installs `airspy_adsb` (pinned, sha256-checked) when an
  Airspy is plugged in or with `--airspy`. Other radios get a clear "needs an
  RTL-SDR or an Airspy" error ([docs/adsb.md](docs/adsb.md#with-an-airspy-instead)).
- `sdrbox firmware` (`status`, `fetch`, `flash`, `recover`): firmware
  updates for HackRF (stock and PortaPack Mayhem) and Airspy R2 / Mini,
  following the vendors' own update guides and tools. It detects the
  installed version and whether a HackRF runs Mayhem, offers the latest
  stable release only, checks its SHA-256 against GitHub's asset digest and
  a pin in sdrbox, reads the old flash into a backup, and writes only after
  you type the radio's serial. Stock firmware is never written over Mayhem
  without `--replace-mayhem`. Airspy HF+ is reported, not flashed. Weekly
  "Firmware pins" workflow re-downloads the pinned releases
  ([docs/firmware.md](docs/firmware.md#sdrbox-firmware-check-and-update)).
- SD-card low-write mode (`sdr-sd-card`, `scripts/09-sd-card.sh`), built into
  the Raspberry Pi images: journal and `/tmp` in RAM, root filesystem
  `noatime,commit=60`, dirty pages written after 60 s, no swap file on the
  card, rsyslog off, apt lists refreshed weekly
  ([docs/raspberry-pi.md](docs/raspberry-pi.md#the-sd-card-fewer-writes-and-a-usb-disk)).
- The USB data disk (`sdrbox storage`) takes the busy writers when the
  system runs from an SD card, eMMC or a live session: the decoded-message
  database (`state/<host>/messages.db`) and the system journal follow the
  disk, `SDR_OFFLOAD=auto|1|0` in `/etc/sdr-box.conf`
  ([docs/storage-and-profiles.md](docs/storage-and-profiles.md#what-moves-to-the-data-disk)).
- "Attach a USB disk" hint in the dashboard and kiosk health table,
  `sdrbox doctor` and `sdrbox storage status` on an SD card, eMMC or live
  session without one (`SDR_DISK_HINT=0` silences it).
- NVIDIA Maxwell support, checked end to end for the GTX 745 and GTX 750
  ([docs/nvidia.md](docs/nvidia.md)). `scripts/08-nvidia.sh` (also
  `01-install.sh --nvidia`) installs the driver branch that supports the
  card (Debian 13: 550 from `non-free`; Ubuntu 26.04: `nvidia:580` through
  `ubuntu-drivers`), never the `-open` kernel modules on pre-Turing cards,
  and pins apt below 590, which drops Maxwell, Pascal and Volta.
- `sdrdsp accel` names the GPU on the PCI bus, its kernel driver, the last
  NVIDIA branch for it and what to fix (open modules, a too-new driver,
  missing Vulkan ICD, NVK hidden by Debian 13's Mesa); `--sweep` times the
  GPU and CPU channelizers for 8 to 64 channels. `python3 -m
  sdrdsp.gpuinfo` gives the same report without Vulkan.
- GPU memory caps: a channelizer may use at most a quarter of the card's
  memory (`SDRDSP_VK_MAX_MEMORY_MB`), and on NVIDIA cards at least 64 MiB
  stay free (`SDRDSP_VK_MIN_FREE_MB`); otherwise that receiver runs on the
  CPU and says why.
- `sdrbox gpu status` and `sdrbox gpu apply`: NVIDIA temperature, load,
  memory, clocks, power and persistence through `nvidia-smi`; persistence
  mode and an optional power limit (`/etc/default/sdrbox-gpu`) at boot by
  `sdrbox-gpu.service`. The same numbers in `/metrics` (`sdrbox_gpu_*`) and
  in the health checks (temperature, full memory). `sdrbox perf` reports
  name the GPU.
- `sdrbox tune` ([docs/system-tuning.md](docs/system-tuning.md)): checks the
  system limits an SDR box needs and offers the optional ones
  (`sudo sdrbox tune apply rt-users|writeback|irqbalance`, `revert`).
  `sdrbox doctor` includes it, `sdrdsp accel` and `sdrbox gpu status`.

- `sdrbox-live data-disk` and a desktop icon: use a USB disk (label
  `SDRBOX-DATA`) for recordings, decoded messages, logs and settings in a
  live session, keeping its files; the console and `sdrbox-live status`
  suggest it.
- CI performance report for the live images in the job summary
  (`scripts/ci/live-perf-report.sh`): sizes, initramfs content, boot time
  to the live root and to multi-user, RAM in use, slowest units, for a
  normal and a toram boot (new boot test step `toram`).
- Dashboard panels for the inventions and the RF map. **Invent**: the
  `sdrdsp invent` catalogue with ratings, filter and sort; run an
  invention's self-checked demo or run it on a recording or log from the
  data folder, with the result plotted; start the live ones on a radio
  (the radio's menu station, same lease and TX guard) and watch the results
  per block. **RF map**: the `sdrdsp rfmap` layers per band on a grid around
  the box, quiet sites, transmitters and lines on top, hover for every
  layer, and the box's spot across the bands; the made-up demo town until
  `sdrdsp rfmap fetch` has data. `GET /api/invent`, `/api/rfmap`
  ([docs/dashboard.md](docs/dashboard.md#invent-panel)).
- `sdrdsp invent` is easier on the command line: `list` shows live or not
  and where to listen; `show` prints frequencies to try, how to get the
  input, options with defaults, tips and example commands (`--json`);
  `run` checks the input first and explains what is wrong (missing data
  file, wrong kind of input, low sample rate, far-off frequency, unknown
  option); `-v` on `run`, `demo` and `live` says what is read and found;
  `live` without a pipe, a frequency or a radio says what to give it. The
  Invent panel shows the same guide and warnings
  ([docs/inventions.md](docs/inventions.md)).
- Windows: a portable zip, `sdrbox-windows-x64-<version>.zip` (docs/windows.md),
  built and smoke-tested on a Windows CI runner: sdrbox, the dashboard,
  sdrdsp, GNU Radio 3.10, SoapySDR with the RTL-SDR, Airspy, HackRF and
  bladeRF drivers and tools (conda-forge), a POSIX shell (MSYS2) for decoder pipelines and
  the decoders that ship Windows builds. Launchers `sdrbox-dashboard.cmd`,
  `sdr-shell.cmd`, `sdrbox.cmd`, `sdrdsp.cmd`; settings and data in `data\`
  next to them (`SDRBOX_ROOT`). No OpenWebRX+, readsb, acarsdec, firmware
  flashing or Linux system integration there. sdrbox runs its test suite on
  Windows in CI; on Linux nothing moves (`sdrbox.paths`, `sdrbox.oscompat`).
  `python -m sdrbox` works like the `sdrbox` command.

### Changed

- OpenWebRX+ bridge: with an upconverter declared, the LO (`lfo_offset`) and,
  for a SpyVerter, the bias tee are set per band: HF goes through the
  converter, VHF and up tune the radio directly, on the same device.
- The example stations file and `sdrbox setup` give the Airspy, bladeRF and
  (from the dashboard) HackRF every band they reach (`profiles: [all]`).
- Dashboard speed on a busy box: one status snapshot per second for all
  open pages instead of one per page; live events send only what changed
  (`/api/events?delta=1`: about 0.3 kB per update instead of 40 kB) and
  no longer carry each job's last log lines, which changed with every
  decoder line and redrew the whole page every second; panels draw and
  poll only while on screen and never in a background tab; identical
  markup is not re-parsed; gzip for pages and JSON. First load 342 kB in
  28 requests is now 46 kB in 20; drawing an update on a 4x slowed CPU
  went from 46 ms to 13 ms.
- The gadgets bestiary (every rtl_433 message of 30 days) is no longer
  rebuilt on the live status path every 30 s: the status shows the last
  result and refreshes it in the background every 5 minutes.
- `sdrbox setup` no longer assumes the Airspy has a SpyVerter: the question
  defaults to no, also with `--yes` (`--spyverter` to say yes), and a yes
  writes `upconverter: spyverter` on the device.
- Raspberry Pi and live images: ADS-B works with all four radios out of the
  box. Besides readsb they now carry `airspy_adsb` (Airspy), `bladeRF_adsb`
  and the verified ADS-B FPGA images for the bladeRF 1 x40/x115; the live
  images gain readsb itself (before, none of it). `dfu-util` is installed
  everywhere for `sdrbox firmware recover hackrf`
  ([docs/adsb.md](docs/adsb.md#in-the-images)).
- Raspberry Pi images no longer carry the C compiler and build headers that
  readsb's build left behind; the live images also drop the ADS-B build
  headers. Libraries the built programs use are kept and checked
  (`image/purge-build-tools.sh`).
- The Pi and live image builds now run on pull requests that change
  `scripts/lib.sh`, `scripts/09-sd-card.sh` or `config/packages/base.list`
  (live) too; a change there alone used to skip them.
- readsb and dump1090 rewrite `aircraft.json` in RAM
  (`/run/sdrbox-jobs/decoded/<station>`, `RuntimeDirectory=` of
  `sdrbox.service`) instead of on the data disk every second.
- Backups take the decoded-message database from where it is now (the data
  disk when it moved there), and honour the stations file's `store: path:`.
- The sdrbox package raises the socket buffer ceilings to 100 MiB on the PC
  too (`/usr/lib/sysctl.d/60-sdr-box.conf`), for SoapyRemote streams from
  Pi edge nodes; before only the Pi had them. `sdrbox.service` gets
  `LimitNOFILE=65536` and `LimitRTPRIO=50`.
- The Vulkan library (`sdrdsp-vulkan`) reports the PCI vendor and device ids
  and the VRAM size (library ABI 2; install `sdrdsp` and `sdrdsp-vulkan` of
  the same version, as their dependencies already require).

- Live images, faster and slimmer ([image/README.md](image/README.md#live-usb-image)):
  a lean initramfs for the ISO (no graphics, network or server storage
  drivers and no firmware; they load from the system a moment later), no
  second initramfs inside the root filesystem, no documentation, translations only for English, German, French and Italian,
  no wallpaper collection; hardware database and library caches built with
  the image instead of at every boot; on live sessions only, no apt,
  man-db, fstrim or e2scrub timers and a journal capped at 64 MB; the boot
  menu waits 5 s instead of 10. In CI (QEMU/KVM): ISOs 14-15 % smaller (Debian amd64
  1009 -> 865 MiB), initramfs about half (Ubuntu 84 -> 36 MiB), boot to
  multi-user.target 13.6 -> 6.2 s (Debian) and 12.9 -> 5.4 s (Ubuntu), RAM
  after a toram boot 120-250 MiB lower.

- `sdrbox-live install` picks the target from a numbered list with size,
  model, serial, bus and what is on each disk. It never offers or accepts
  the boot stick (also after a toram boot), an `SDRBOX-DATA` or persistence
  disk, a read-only disk or one too small; unattended installs refuse a
  disk that is not empty unless `--erase-existing` is given.

### Fixed

- OpenWebRX+ no longer offers HF bands on an Airspy that has no SpyVerter.
  The example stations file declared `upconverter: spyverter` and gave the
  Airspy a 40 m/20 m station with `offset: 120M`; the bridge trusted the
  station offset. Now only the device's `upconverter:` puts HF on a radio, a
  station offset without one is ignored with a warning, and a band a radio
  cannot tune is left out (with the reason) instead of failing the station.
  If your /etc/sdrbox/stations.yaml came from the old example, remove
  `upconverter: spyverter` from the Airspy unless one is fitted and change its
  station to `profiles: [all]` without `offset:`.
- The dashboard's Schedule panel fetched `/api/schedule` on every live
  update (about once a second) while a scheduled run, such as a Meteor pass,
  was in progress. It now reloads when a run starts or ends, and otherwise
  every 30 s.
- Packages built between releases (`scripts/build-debs.sh`) now carry a
  `+gitN.gHASH` version suffix, so `dpkg -l` and the dashboard show which
  commit is installed instead of the last tag's plain `0.8.0`; the commit is
  also written to `sdrbox/BUILD_COMMIT` for `sdrbox perf` reports.
- A station whose program is not installed (exit 127, or a shell saying
  `command not found`, e.g. `AIS-catcher`, or `airspy_adsb` inside the
  Airspy ADS-B pipeline) now fails at once with "<program> is not
  installed" in its log, the health check and the station table, instead
  of five restarts with a bare exit code. The radio menus grey out ADS-B on
  an Airspy or bladeRF when `airspy_adsb` / `bladeRF_adsb` is missing, even
  if `readsb` is there. Found on a real Debian 13 box.
- The daily health check (`sdr-healthcheck.service`) left OpenWebRX+
  stopped whenever a check failed (a radio not plugged in): it stopped the
  container first and only started it again after a successful check. It
  now restarts it in every case, and only if it was running. A radio that
  an sdrbox station, OpenWebRX+ or SDR++ is streaming from is reported as
  "in use by another program (pid, command): not tested" (WARN) instead of
  a FAIL every day.
- The dashboard's and kiosk's OpenWebRX+ link used the box's bare host name
  (`http://<hostname>:8073`, from the service file), which other computers
  on the LAN often cannot resolve; it now uses the address the page was
  opened with.
- A HackRF in use no longer looks unplugged. SoapyHackRF opens each HackRF to
  list it, so one that OpenWebRX+, a station's sdrdsp or SDR++ was streaming
  from vanished from sdrbox's radio scan: the dashboard said "not plugged
  in" next to its running job, every menu item was off ("radio not
  connected"), another station could not take the radio over, the health
  check logged FAIL every 5 minutes and `--auto-power-cycle` would cut its
  power. sdrbox now also looks for HackRFs on the USB bus (sysfs, nothing is
  opened) and keeps a busy one under the same key; health says "in use by
  another program" when it is not sdrbox's own job.
- Stations that take over a radio no longer crash out. The radio can stay
  open for a moment after the job before it stops (and OpenWebRX+ keeps it
  until the bridge restarts it), so the new job failed to open it, burned
  its restarts and ended "failed". For 45 s after a handover, exits are
  retried every 2 s and do not count towards giving up.
- The udev rule keeps every radio out of USB autosuspend
  (`power/control` = on), also when the global setting came after the radio
  was plugged in.
- About forty crashes the new fuzzer found, now clean refusals or handled:
  NaN or empty recordings, a SigMF file with no frequency or an impossible
  sample rate, empty or damaged sweep CSVs, aircraft.json values of the
  wrong type, duplicate timestamps in drift scans, cut Remote ID packs,
  nested rtl_433 fields, and options such as `--set window=0` or `=inf`.
- Live experiments on a radio crashed GNU Radio (the block collector was
  garbage-collected while the flowgraph ran); presence, navaids, trunk-id
  and doppler-pass were greyed out in the menus for want of a frequency
  (they now have defaults); hydrogen asked the Airspy R2 for 2.4 MS/s,
  which it cannot do, and kept a whole minute of wideband IQ in memory;
  narrow experiments ran the HackRF at 8 MS/s for an 8 kHz channel; APRS
  live from an sdrbox station read nothing (the feed is JSON, not TNC2).
- Invent and RF map panels no longer look stuck: runs show their elapsed
  time and can be cancelled (`POST /api/invent/cancel`,
  `POST /api/rfmap/cancel`, which stop the sdrdsp process on the box); a
  new RF map request replaces the one still computing instead of piling
  up processes; a failed Invent catalogue says why with **Try again**
  instead of "Loading…" forever, and is retried every 30 s instead of on
  every request; the experiment check no longer starts a process on the
  server's event loop (which froze every page meanwhile); timeouts and
  network errors are reported.
- The `sdrdsp-vulkan` package ships its library stripped (52 KB instead of
  248 KB) and linked with full RELRO and the stack protector, as a Debian
  build would; lintian reported it as an error. CI now runs lintian on
  `sdrdsp-vulkan` too, on Debian and Ubuntu, amd64 and arm64.
- Morse keying (CW tx-test, every Morse ID) no longer drifts: elements
  were each rounded to whole samples, so at 13 wpm key edges wandered up to
  96 µs from PARIS timing; now 10 µs at most.
- The Airspy is no longer grabbed by the kernel's V4L2 SDR driver (`airspy`,
  seen as `Registered as swradio0` in `dmesg`), which kept `airspy_info`,
  SoapyAirspy and OpenWebRX+ from opening it. The sdr-box blacklist now has
  `blacklist airspy` on the PC, live and Raspberry Pi images; `01-install.sh`
  and the `sdr-box` package unload it right away. `01-install.sh --check`
  checks it, and `02-check-devices.sh`, `05-smoke-test.sh` and `sdrbox doctor`
  say which kernel driver or program holds a radio that cannot be opened.
- Dashboard and kiosk dropdowns closed by themselves and clicks went missing:
  every live update (about once a second) rebuilt the receiver cards, station
  table and panels with `innerHTML`, so an open menu closed, its pick snapped
  back, and a click or tap held across an update landed on a node that was
  gone. The pages now update in place (`static/dom.js`) and leave a dropdown
  alone while it is in use.
- OpenWebRX+ showed "No SDR devices available" on a fresh package install:
  sdrbox wrote the device list to `/var/lib/openwebrx/settings.json`, but
  `openwebrx/docker-compose.yml` mounted `openwebrx/data/` from the checkout,
  and sdrbox (user sdr) could neither write there nor run `docker restart`.
  The compose file now mounts `/var/lib/openwebrx`, the sdrbox package
  creates it as group plugdev (2775), and the new default `restart: request`
  has the root unit `sdrbox-openwebrx-restart.path` restart the container
  (the folder's group and mode are reset at boot; a missing folder with no
  device to give is a warning, not an error; a permission error names the fix)
  ([docs/openwebrx-devices.md](docs/openwebrx-devices.md#how-it-works)).
- `/var/log/sdr-box` logs are readable by everyone and writable by group
  plugdev, whoever created them: `health.log` was created 0644 by the root
  health timer, so `sdrbox` (user sdr) and manual `02-check-devices.sh` runs
  could not append to it. tmpfiles now sets existing logs to 0664 group
  plugdev, the timer runs with `UMask=0002`, sdrbox creates the log 0664,
  logrotate uses `su root plugdev` (it refused the group-writable folder),
  and `02-check-devices.sh` falls back to `~/.local/state/sdr-box` with a
  warning instead of failing when it has no write access.
- Installing the locally built packages no longer triggers apt's "Download
  is performed unsandboxed as root ... couldn't be accessed by user '_apt'"
  notice when the checkout is in a private home folder: `01-install.sh
  --with-debs` and the new `build-debs.sh --install` install from a copy in
  `/tmp` that `_apt` can read.
- The OpenWebRX+ user command in the docs failed with "python3: can't open
  file '//openwebrx.py'": the pinned image installs OpenWebRX+ from .deb
  packages, so the command is `docker exec -it openwebrx openwebrx admin
  adduser <name>`. New CI job "OpenWebRX+ user command" runs it in the
  pinned container.
- `04-workstation.sh`: pip no longer upgrades packages that apt installed
  (h11, httpcore and friends) inside `/opt/sdr-box/venv`, which made pip's
  dependency resolver report httpcore/httpx incompatibilities on Debian. The
  venv install is constrained to the system's versions and falls back, with
  a warning, only when a package truly needs something newer; `pip check`
  runs at the end. New CI job "Workstation venv" covers it on both
  distributions.
- Debian: `01-install.sh` no longer reports `docker-compose-v2` as
  unavailable before falling back. It picks the Compose v2 package that the
  main archive has (`docker-compose-v2` on Ubuntu, `docker-compose` on
  Debian 13, `docker-compose-plugin` from Docker's repository), keeps an
  existing `docker-ce`, and only warns when none is found. `--check` now
  checks `docker compose` too, and the CI package check resolves the Docker
  packages on both distributions
  ([docs/install.md](docs/install.md#docker-and-compose)).
- Debian: a backports suite that cannot be fetched (mirror without it,
  Debian testing) no longer stops the install; the source is dropped with a
  warning and SDR++ falls back to the upstream .deb.
- Live boots no longer wait 6 s for a data disk profile that is not opted
  in (`sdrbox-profile.service` held up SSH, sdrbox and the desktop on every
  live boot without a data disk).
- docs/gpu.md said a GTX 750 works through NVK in both live images. Debian
  13's Mesa (25.0) does not enable NVK on Maxwell to Volta cards, so on
  Debian 13 such a card needs NVIDIA's driver; Ubuntu 26.04's Mesa does
  list it.

## [0.8.0] - 2026-12-14

### Added

- Live spectrum in the dashboard and the touch kiosk
  ([docs/dashboard.md](docs/dashboard.md#live-spectrum)): the power spectrum
  of a free radio with a scrolling waterfall, peak hold, station markers,
  retune and double-click to centre; recordings play the same way. Rows come
  from the new `sdrdsp spectrum` (JSON lines; simulated band, SigMF
  recording or a radio through SoapySDR) over `/api/spectrum/stream`. One
  process per radio for all pages; the view holds the radio's lease and
  gives way at once when a station starts on it or the radio is freed.
  Works with `--simulate demo`; `--no-spectrum` turns it off.
- Touch kiosk, many screens ([docs/kiosk.md](docs/kiosk.md)): a panel
  catalogue (`image/kiosk/panels.txt`, `sdr-kiosk --list-panels`) with the
  official DSI panels, Waveshare DSI panels, Pimoroni HyperPixel, HDMI
  sizes and SPI screens, and `panel=custom` with `overlays=` for any other
  model. HDMI panels without good EDID get their mode forced on the kernel
  command line (`hdmi-1024x600` and so on, or `video_mode=`). The kiosk
  starts when a touch screen or display appears after boot (udev), counts
  USB touch controllers that report as tablets, picks the touch panel when
  two screens are connected (`output=`), and takes a touch calibration
  (`touch_matrix=`). The Pi image check verifies every overlay in the
  catalogue is on both images.
- Touch kiosk ([docs/kiosk.md](docs/kiosk.md)): `/kiosk`, a full-screen
  touch view of the dashboard (receivers with Start and Stop, decodes, a
  local map of ADS-B, APRS and AIS positions, the latest capture's
  waterfall, OpenWebRX+, health) with an idle screensaver that cycles live
  data, dims at night and shifts against burn-in; `/api/kiosk` (host,
  temperature, load, memory, disk, addresses). `scripts/07-kiosk.sh`
  installs it on a local screen: cage with `sdr-kiosk-web` (WebKitGTK), the
  same on Debian, Raspberry Pi OS and Ubuntu, on tty7 as the box's user.
- The Raspberry Pi images carry the kiosk (`build-pi.sh --no-kiosk` leaves
  it out). It starts by itself when a touch screen is connected;
  `sdrbox-kiosk.txt` on the boot partition turns it on or off, picks the
  panel (official 7" and Touch Display 2, HDMI, SPI), rotation, mode and
  slides, and writes the display lines into `config.txt` (one reboot).
- CI job "Touch kiosk" on Debian and Ubuntu, amd64 and arm64: settings,
  install, and cage (headless) opening the page.

### Changed

- Raspberry Pi images are smaller: firmware no Pi 3 or 4 can load (PC
  graphics cards, PCIe Wi-Fi, laptop audio, server network cards) is left
  out, and dpkg keeps it out on upgrades
  (`/etc/dpkg/dpkg.cfg.d/sdr-box-pi-firmware`). On Ubuntu, whose kernel
  pulls in all of linux-firmware, that is about 600 MB of the root file
  system and about 550 MB of the download; the Pi's own Wi-Fi and Bluetooth
  and USB Wi-Fi, Bluetooth, Ethernet and DVB sticks keep their firmware. The
  Pi image check verifies the size stays under GitHub's 2 GiB release limit.
- The demo ADS-B decoder reports a position, so the maps have an aircraft.
- The README opens with a download guide (which file for a PC, a live USB
  stick, a Raspberry Pi or an existing system) and previews of the tuner
  and the experiments.
- Faster multi-channel decoding ([docs/gpu.md](docs/gpu.md)): the shared
  CPU channelizer (`--accel cpu`) runs its FFTs in single precision on
  several threads (scipy, now a dependency of sdrdsp) and handles all
  channels of one width in one step: the channelizer itself is about twice
  as fast. Without a GPU, `auto` now uses it for receivers with 12 or more
  channels, where per-channel filters fall behind (`SDRDSP_FASTCONV_MIN`,
  `SDRDSP_FFT_THREADS`). `sdrdsp perf` adds a 16-channel row.

### Fixed

- Live spectrum: a `bins` or `fps` that is not a number gets a 400 with
  the allowed values instead of a server error.
- Kiosk: the dashboard token no longer shows in the process list or the
  journal. `sdr-kiosk-web` takes the address from `SDR_KIOSK_URL`, and logs
  addresses without the `#token=` part.
- Kiosk: when `url` shows another box, this box's own token is not sent
  there (point `token_file` at that box's token instead).
  `sdr-kiosk --status` says whether the token is passed and why.
- Kiosk: with `kiosk=auto`, a USB touch panel that appears a few seconds
  after the display still starts the kiosk (up to 20 s wait).
- Demo website links use the repository's exact spelling (`SDR-revival`);
  the lowercase address returned 404.
- Live image self-test: the SSH check waits up to 90 s for host keys, the
  SSH service or socket, and a listener on port 22, instead of checking
  once right after boot (Ubuntu's socket-activated SSH could still be
  starting). On failure it logs the SSH units' status.

## [0.7.0] - 2026-12-14

### Added

- Weak signals in heavy noise ([docs/weak-signals.md](docs/weak-signals.md)):
  `sdrdsp weak demo|scan|match|fold|coherence|combine|coincide` with a
  matched filter, CA-CFAR, coherent and incoherent folding, long-FFT
  carrier search, cyclostationary (cycle frequency) detection, spectral
  kurtosis with time-frequency excision, a noise blanker, two-receiver
  coherence with an exact threshold, multi-receiver alignment and
  maximal-ratio combining (the TDOA correlator), and coincidence between
  channels or nodes with a chance-rate p-value. Each method has a
  simulated scene that checks its own answer, on noise alone too.
- Environment context ([docs/environment.md](docs/environment.md)):
  `sdrdsp context fetch|show|import-strikes|correlate` for earthquakes
  (USGS, EMSC), Kp and its forecast, 10.7 cm flux and X-ray flares (NOAA
  SWPC), thunderstorms, CAPE and pressure-level soundings (Open-Meteo) and
  ionosondes (KC2G); lightning only from your own export (Blitzortung
  terms) or the sferics counter. Lagged correlation with circular-shift
  p-values, superposed-epoch analysis and coincidence-after-event tests.
- Propagation ([docs/propagation.md](docs/propagation.md)):
  `sdrdsp prop profile|horizon|viewshed|reflectors|tropo|windows|dem-fetch|demo`
  with Copernicus GLO-30 and SRTM terrain (numpy GeoTIFF reader, no GDAL),
  Fresnel clearance, Deygout knife-edge diffraction (ITU-R P.526),
  two-ray reflection, troposcatter (ITU-R P.452), terrain echoes, ducting
  and k-factor from the weather (ITU-R P.453), an HF MUF/LUF planning
  model, and an advice-only TX-window planner for the HB9 bands (F2,
  sporadic E, meteor showers, aurora, tropo).
- RF-pollution map ([docs/rf-map.md](docs/rf-map.md)):
  `sdrdsp rfmap fetch|import|wigle-api|map|sites|tdoa|demo` estimates
  noise per map cell from OpenStreetMap land use (ITU-R P.372), power
  lines and electrified railways, transmitters (OSM, transmitter lists,
  OpenCelliD) with terrain shadowing and front-end overload, and WiFi
  counts (no MAC addresses kept); suggests quiet sites and TDOA node
  layouts with the `tdoa plan` error model.
- Workflow "Live data sources" (weekly and on demand): the context
  fetchers, Overpass and a Copernicus tile against the real services.

- Demo website on GitHub Pages ([docs/demo-site.md](docs/demo-site.md)):
  the real dashboard replaying a recorded `--simulate demo` session, a TDOA
  hunt on a Leaflet map (hyperbolas, ellipses, expected-error map), ADS-B
  aircraft decoded from synthetic Mode S frames with node clock sync, a
  scrolling 2 m waterfall, and every `sdrdsp invent demo` with charts and an
  ISM census / Remote ID map. Built from the repo's own code by
  `tools/make_site.py`, checked in a browser (`tests_ui/test_site.py`),
  published by `pages.yml`. All places made up.
- Diagrams (`tools/make_diagrams.py`: architecture, TDOA principle, site
  build) and demo screenshots (`tools/site_screenshots.py`) in the README,
  architecture, TDOA, ADS-B, workbench and dashboard docs.

- Inventions catalogue ([docs/inventions.md](docs/inventions.md)) and
  `sdrdsp invent list|show|demo|run`: 14 receive-only experiments, each
  with physics, use cases, ratings (inventiveness, usefulness, difficulty)
  and numpy code that simulates its scene, checks its own answer and then
  runs on real recordings or decoder logs: winds and temperature aloft
  from Mode S EHS, drone Remote ID (BLE/WiFi) decoder, GRAVES meteor
  counter, rtl_433 ISM census with RSSI placement, 21 cm hydrogen line and
  Sun drift scans, presence and breathing from a carrier's level, VLF
  solar flares (SID) and lightning sferics, hackrf_sweep drone video /
  WiFi / hopper sorting, Allan deviation against the GPSDO, DAB+/DVB-T
  passive radar, VOR radial and ILS DDM, satellite Doppler pass fit, and a
  privacy-preserving WiFi client counter.
- A single external partition labelled `SDRBOX-DATA`
  (ext4, exFAT, FAT, NTFS) is mounted on the data folder when plugged in
  (udev rule + `sdr-box-storage@.service`), with folders for recordings,
  captures, validation results, backups and profiles. `sdrbox storage
  status|prepare|mount|umount|save|eject`.
- Box profiles: `sdrbox profile export|show|apply|find` write and apply one
  file with a box's stations, settings, SSH public keys, time zone,
  keyboard, locale and extra packages, never a password (the dashboard
  token and OpenWebRX+ users only with `--with-secrets`).
  `sdrbox-profile.service` applies one at boot from the boot stick or a
  trusted data disk (opt-in), on a fresh Raspberry Pi card from the boot
  partition, on any box from `/var/lib/sdrbox/pending-profile.tar.gz`;
  extra packages follow once online (`sdrbox-profile-packages.service`).
  [docs/storage-and-profiles.md](docs/storage-and-profiles.md).
- Live images: the Vulkan GPU accelerator (`sdrdsp-vulkan`, Mesa drivers)
  is built in; the installer carries the live session's settings over as a
  profile (`sdrbox-live install --profile auto|none|FILE`); `sdrbox-live
  persistence --file DIR` keeps changes in a file on another disk;
  `sdrbox-live status` shows data disk, memory, swap and compression.
- Compressed swap in RAM (zram, zstd, half the RAM up to 4 GiB) on every
  box that has `systemd-zram-generator` (now recommended by `sdrbox`;
  installed in the live and Raspberry Pi images).

- Five more inventions (19 in all): `wspr` (propagation panel from your
  decodes and the wspr.live archive: bands, farthest path, km per watt,
  day/night/greyline), `aprs` (plain, compressed, Mic-E and object
  positions, weather, direct vs digipeated), `inmarsat` (geostationary
  wobble from L-band Doppler; EGC SafetyNET bulletins kept, private traffic
  counted and dropped), `coax-light` (speed of light and velocity factor
  from stub notches in a hackrf_sweep) and `crystal-tempco` (oscillator
  warm-up and ppm per degree).
- `sdrdsp hub`: fetch NOAA SWPC X-ray flux and Kp, wspr.live, OpenSky,
  SatNOGS DB, SondeHub, aprs.fi and APRS-IS (listen-only) into one record
  shape; export as JSON lines, GeoJSON or CSV; share WSPR spots with
  WSPRnet and RF-heard APRS with APRS-IS (receive-only igate). Sharing is
  off by default: it needs a switch in `/etc/sdrbox/sharing.toml`
  (example in `config/sharing.example.toml`) and `--send`; the locator is
  cut to 4 characters. Guide: [docs/data-sharing.md](docs/data-sharing.md).
- Dashboard panel **WSPR and APRS** (`sdrbox serve --wspr-log --aprs-log
  --wspr-locator --radio-home`): spots per band, latest spots, APRS
  stations with distance, path and weather, and a polar plot around the
  antenna.
- Inventions page: diagrams (wind triangle, passive radar, WSPR flow, coax
  stub) and references for every experiment, both checked by the tests.
- Five more inventions (24 in all), for professional radio and physics:
  `trunk-id` names the system on a channel from its waveform alone
  (analogue FM with CTCSS, DMR, P25, NXDN/dPMR, TETRA, TETRAPOL, MPT1327),
  without decoding anything; `trunk-stats` turns trunk-recorder or
  SDRTrunk call metadata into talkgroup activity, Erlangs per hour and the
  Erlang B chance of "system busy" (radio IDs only counted, hashed);
  `pmr446` finds busy and quiet PMR446 channels, analogue or digital, and
  the CTCSS code in use; `sidereal` measures the sidereal day and the
  length of the year from drift scans; `refraction` fits the atmosphere's
  k-factor (inversions, ducting) from the furthest aircraft heard per
  altitude.
- Workflow **Inventions soak** (weekly, on pushes to main and on demand):
  every invention's demo on 300 random scenes on x86-64 and ARM64 runners,
  Python 3.11 and 3.13, with a pass-rate table in the run summary
  (`scripts/ci/invent_soak.py`), and a read-only fetch from each keyless
  online platform of `sdrdsp hub` to catch API changes. Not part of the CI
  gate.

- Stronger test harnesses ([docs/testing.md](docs/testing.md)): property-based
  tests (Hypothesis) for the stations file, frequencies, the message store,
  CSV export, captures and geodesy; supervisor fault injection; database and
  backup integrity tests; docs-versus-command-line checks for every
  `sdrbox` and `sdrdsp` command; a soak test of the real server; coverage
  tables in each CI run's summary; registered pytest markers.
- Nightly workflow on GitHub's runners (`nightly.yml`): both suites on
  Debian and Ubuntu, x86-64 and ARM64, in random order with thousands of
  property examples and Vulkan parity; a flake hunt; a 30-minute soak;
  mutation testing per module. A failed night opens an issue.
- `sdrbox restore FILE --verify`: checks a backup without writing anything.
  Backups now record a SHA-256 for every file and SQLite's integrity check of
  the database copy, and `sdrbox backup` reads back what it wrote.

### Changed

- Live images compress the root filesystem with zstd (several times faster
  to unpack: boot, program starts, "copied to RAM") unless the image would
  come near GitHub's 2 GiB limit, then xz (`build-live.sh --comp auto`, the
  new default).
- `sdrbox restore` (and `profile apply`) leaves files that are already
  identical alone instead of keeping a `.before-restore` copy of each.

### Fixed

- Unattended installer checks now use disposable credentials and discard
  their test ISOs. All Pi workflow builds take credentials at first boot.
- The live installer stops on disk or copy failures and checks credentials
  before erasing a target. Persistence checks the boot medium and partition
  geometry. Data disk operations reject busy and ambiguous devices. Private
  backups require Linux file permissions. An interrupted profile copy keeps
  the previous file, and failed unmounts leave the partition contents intact.
- Live and Raspberry Pi images: the unit that makes SSH host keys at the
  first boot was ordered after basic.target and before ssh.socket, which
  starts earlier on Ubuntu; systemd could break that cycle by dropping
  ssh.socket, leaving SSH closed.
- A decoder that printed bytes that are not UTF-8 stopped its job's output
  reader: the job showed "running" forever, its decodes were lost and its
  pipe filled up. Output is now decoded with replacement characters.
- A job that crashed five times over its whole life (say once a week) was
  given up for good. Only five crashes in a row without a healthy run of
  five minutes give up now; `restarts` still counts them all.
- The stations file: odd values (`freq: .inf`, `gain: high`, `devices` as a
  list, a list as a station's `device`, `profiles: 5`, `autostart: "no"`)
  crashed `sdrbox check` with a traceback instead of a message; `autostart`
  must now be true or false.
- Backups: a symlink in a backed-up folder made the whole archive
  unrestorable (restore takes regular files only); now it is skipped and
  listed. A truncated archive could pass, because nothing read to the gzip
  trailer; restore now checks it and refuses damaged archives before writing
  anything, and writes each file through a temporary name.
- Two processes opening a new message database at once (the service and a
  `sdrbox messages` export) could fail with "database is locked".
- `sdrdsp`: an empty recording crashed the capture reader (waterfall,
  replay); altitudes south of 89° S were 12,700 km off; `inf` and `nan`
  were accepted as frequencies.
- docs/architecture.md listed `sdrbox assign` and `sdrbox free`, which never
  existed; `sdrbox runs list|show` had no help text.
- A flaky TDOA node-health test (an exact match on a measured clock offset).
- Inventions that passed only on lucky scenes, found by the soak run:
  `spectrum-watch` now sorts emitters by their width in one sweep, so a
  frequency hopper is no longer mistaken for WiFi; `hydrogen` averages
  longer in its demo; the `wspr` and `trunk-stats` demos check what the
  scene guarantees; `trunk-id` no longer needs clean GMSK levels to name
  TETRAPOL, and ignores sub-audible noise when reading CTCSS.
- The dashboard could stay on "connecting" for minutes after a start: the
  first status poll planned satellite passes while holding the scheduler
  lock, and fetching the orbital elements from CelesTrak can take 30 s per
  request (or time out offline). The status now plans without passes until
  the elements have loaded in the background, and the scheduler fetches
  them outside its lock. This was the intermittent "Dashboard in a browser"
  CI failure.

## [0.6.0] - 2026-12-14

### Added

- Live USB images (`image/build-live.sh`) for Debian 13 and Ubuntu 26.04,
  amd64 and arm64: boot to try the whole box without installing (Xfce,
  SDR++, Gqrx, dashboard, all drivers and decoders), keep changes on the
  stick (`sudo sdrbox-live persistence` adds a persistence partition behind
  the image; boot "Try with persistence"), copy to RAM to free the stick's
  USB bandwidth, and install to a disk (`sudo sdrbox-live install` or the
  boot menu: GPT, BIOS and UEFI with the signed shim, no network needed).
  Built from scratch with mmdebstrap and live-boot on both distributions;
  hybrid MBR ISO for BIOS, UEFI and Secure Boot. No password, key or host
  key inside: the live user logs in on the console and desktop only, and
  `sdrbox-credentials.txt` on the stick's small SDRBOXCFG drive sets the
  password and SSH keys (live and installed), as on the Pi images. Workflow
  `live-image.yml` builds all four in Debian/Ubuntu containers, checks them
  (`scripts/ci/live-image-check.sh`) and boots the amd64 ones in QEMU/KVM
  (`scripts/ci/live-boot-test.sh`: GRUB menu under BIOS, UEFI and Secure
  Boot; live session; persistence across reboots; BIOS and UEFI installs
  booted to the login prompt). Releases attach them (`release.yml` job
  "Live USB images"). image/README.md "Live USB image".
- README badges: CI and image workflows, latest release, downloads,
  licence, Dependabot, supported systems (Debian 13, Ubuntu 26.04,
  Raspberry Pi OS), architectures, Python, GNU Radio, Vulkan and radios.
- Remote TDOA nodes (LAN or WireGuard): a node with a `tdoa_node:` section
  records its own radio at a time the PC picks (`/api/tdoa-node`, token
  and X-Sdrbox header, radio leased, files dropped once fetched), and the
  PC's hunt mode asks every `agent =` node in the nodes file, records its
  own radios at the same moment, downloads the files and runs
  `locate --max-offset`. `sdrbox tdoa nodes`, `GET /api/tdoa/nodes` and a
  **Check nodes** button show each node's round trip, clock offset, chrony
  state and radio. New `tdoa:` options `lead`, `max_offset`, `format`.
  docs/wireguard.md (WireGuard hub, chrony, tokens, data volumes).
- `sdrdsp tdoa locate --max-offset S` lines up recordings that started up
  to S seconds apart (nodes on their own clocks) on the reference before
  the fine measurement; `sdrdsp tdoa record` records one radio at
  `--start-at EPOCH`; `capture` gained `--start-at`, `--only` and
  `--format ci8|ci16|cf32` (SigMF ci8/ci16_le writing); `simulate
  --offset-ms`.
- `sdrdsp tdoa plan` maps the expected position error of a node layout and
  compares it with one PC with three antennas (`--single-site M`): the
  single site gives a bearing at best, so a fix needs nodes kilometres
  apart. docs/tdoa.md "One PC or several sites?".
- GPU acceleration (optional, Vulkan): the channels of a `sdrdsp multi`
  receiver share one FFT channelizer (overlap-save fast-convolution filter
  bank) instead of each filtering the full-rate stream, on a GPU (GTX 750
  with NVIDIA's 580-or-older driver, Intel/AMD through Mesa, Raspberry Pi 4
  v3dv) or with numpy on the CPU. `--accel auto|vulkan|cpu|off`,
  `accel = ...` in receivers.toml or `$SDRDSP_ACCEL`; `auto` falls back to
  the old path without a GPU. Waterfall FFTs also run on the GPU. A GPU
  timeout or device loss switches to the CPU mid-stream without a gap.
  `sdrdsp accel` lists devices and checks the GPU against the CPU. New
  package `sdrdsp-vulkan` per architecture (amd64, arm64) in releases,
  `01-install.sh --gpu`, CI on lavapipe for Debian/Ubuntu × amd64/arm64,
  CPU-vs-GPU rows in `sdrdsp perf`. docs/gpu.md.
- TDOA: `python3 -m sdrdsp tdoa simulate|capture|locate` locates a
  transmitter from recordings made at three or more nodes (PC and Raspberry
  Pi edge nodes through SoapyRemote). A reference transmitter in the same
  recording (a DAB+ site) removes each node's start offset; the fix comes
  with a 1-sigma error ellipse, an SVG map and GeoJSON. docs/tdoa.md,
  config/tdoa-nodes.example.toml.
- ADS-B clock sync: `python3 -m sdrdsp adsb-sync record|analyse|simulate`
  reads each node's readsb Beast port, pairs the position frames several
  nodes heard, and fits every node's clock offset, drift (ppm) and timing
  noise from where the aircraft said they were; held-out aircraft are then
  located by TDOA alone and compared with their broadcast position. Mode S
  CRC, CPR position decoding and a Beast reader in sdrdsp/modes.py.
- DAB+ clock measurement: `python3 -m sdrdsp calibrate dab` gives a radio's
  ppm from any DAB+ ensemble twice (frame timing and carrier) and flags
  disagreement; `--scan` picks the strongest ensemble. No generator needed,
  and it works where 2G is gone.
- `python3 -m sdrdsp noisemap`: noise floor, strongest signal, signal
  count and clipping per band and gain, with a suggested gain.
- `sdrbox calibrate ppm|log|noise|antennas|report`: runs those on every
  radio, keeps a calibration log (/var/lib/sdrbox/calibration, in
  `sdrbox backup`), drift per day, antenna ranking per band, a Markdown
  report; `/api/calibration` and a Calibration panel on the dashboard.
- TDOA hunt mode and live map: a `tdoa:` section in the stations file makes
  sdrbox locate the target every `every` seconds (or once, on demand), log
  each fix (/var/lib/sdrbox/tdoa, in `sdrbox backup`), post it to the live
  feed, and draw nodes, references and the track on the dashboard's TDOA
  panel (no map tiles; a link opens the latest fix in OpenStreetMap). The
  nodes' radios are leased like a station's. `sdrbox tdoa run|hunt|fixes`,
  `/api/tdoa`, `/api/tdoa/hunt`, `/api/tdoa/run`. With `--simulate` the
  target circles the nodes. `sdrdsp tdoa simulate --target --seed`; simulated
  recordings carry their true position, and fixes report the frequency and
  recording time.
- Docs: calibration, RF chain and clock distribution diagrams, inventory
  and still-to-get list, calibration report template and issue form.

### Fixed

- Raspberry Pi Ubuntu image: the first-boot credentials unit was ordered
  before `ssh.socket` but after `basic.target`, an ordering cycle systemd
  can break by skipping it (it did in the live image, which has Ubuntu's
  socket-activated SSH too), leaving `sdrbox-credentials.txt` unapplied. It
  now runs early in boot without default dependencies (found by the live
  image's boot test).
- The OpenWebRX+ bridge could report "not pending" before its debounced
  sync had written the settings file, so a reader right after could see the
  old settings.

## [0.5.0] - 2026-12-13

Measure, record, replay: benchmarks of the whole box on Debian and Ubuntu,
x86 and ARM; a capture workbench that replays recordings through the real
decoders and compares runs; Raspberry Pi 3 and 4 as edge nodes lending their
radios to the main box; and sdrdsp twice as fast with many channels. Still
not run on the real radios.

### Added

- `sdrbox perf` (and `python3 -m sdrdsp perf`): benchmarks of sample
  conversion, pipes, the GNU Radio scheduler, FFTs, the real receive chains
  at RTL/Airspy/HackRF rates, the built-in decoders, multimon-ng and Dire
  Wolf on synthetic APRS packets, the HTTP API and the message store. Each
  report records the machine (OS, kernel, CPU, SIMD, Python, NumPy, GNU
  Radio, VOLK). `sdrbox perf compare` puts reports side by side, and the
  dashboard has a Benchmarks panel (`/api/perf`). The Benchmarks workflow
  runs on Debian 13 and Ubuntu 26.04, x86-64 and ARM64, and writes one
  comparison table. CI runs a quick pass on every pull request. Guide and
  tuning suggestions: `docs/benchmarks.md`.
- Capture workbench (`docs/workbench.md`): recordings carry rich SigMF
  metadata (`sdrbox:` namespace: station, radio, serial, gain, ppm, clock,
  machine, versions; `sdrdsp record --meta`). `sdrbox captures`
  lists and shows recordings. `sdrbox replay` runs a station's decoder
  (sdrdsp rx, Dire Wolf, multimon-ng, rtl_433) on a recording instead of the
  radio. Every live start and every replay is a run, and `sdrbox runs
  compare` sets two runs side by side. `sdrbox captures annotate` writes a
  run's decodes into the file as SigMF annotations. The dashboard's
  Captures and Runs panels show the waterfall with decodes on top, replay
  buttons and the comparison.
- `sdrdsp waterfall`; `sdrdsp rx --realtime` and the `fd:<n>[:<rate>]` audio
  output; `sdrdsp testsignal --aprs N` (an NBFM recording with N APRS
  packets).

- Raspberry Pi 3 and 4 as edge nodes. `image/build-pi.sh` builds a microSD
  image from Raspberry Pi OS Lite 64-bit (2026-12-11, Debian 13) or Ubuntu
  Server 26.04.1 for Raspberry Pi (both pinned by SHA-256). It contains the
  edge software, the login user, cloud-init files for hostname and Wi-Fi,
  the first-boot wizard, the SoapyRemote server and the firewall. Guide:
  `docs/raspberry-pi.md`, with what each Pi can carry.
- `scripts/01-install.sh --edge`: the slim `config/packages/edge.list` (no
  GNU Radio, desktop tools or Docker), `sdr-soapyremote.service` (lends the
  radios to the main box on port 55132), the usbfs limit lifted at boot, and
  only the `sdrbox` package with `--with-debs`.
- `sdrbox board`: detects a PC, Raspberry Pi 3 or Pi 4, prints its reliable
  sample rates, checks the autostart stations against the Pi's USB budget
  and reports Pi under-voltage. It also runs with the periodic health check
  on a Pi.
- The setup wizard has an edge profile (`--profile auto|edge|full`, automatic
  on a Pi): RTL decoders (two on a Pi 3, three on a Pi 4), no OpenWebRX+,
  and the Airspy, bladeRF and HackRF left free for the main box.
- Remote radios: `remotes:` in the stations file lists edge nodes, and their
  radios join `sdrbox devices` (new `NODE` column) with `node:` to match on.
  They work with OpenWebRX+ (`soapy_remote`), `run: sdrdsp` and rtl_433;
  tools that open the USB device themselves refuse them with a clear
  message. `sdrbox nodes` and the health check say whether each node answers.
- `soapysdr-module-remote` in the base package list (the main box's
  SoapyRemote client).
- Releases include both Raspberry Pi images (`.img.xz` and `.sha256`).
  release.yml builds them on arm64 once the release is published, attaches
  them and refreshes the notes. Published images carry no password or key:
  `build-pi.sh --first-boot-credentials` makes the first boot read them from
  `sdrbox-credentials.txt` on the card. If that file is left empty, it makes
  a random password, shows it on the console and writes it to the card. The
  Pi image workflow also takes a `release_tag` to attach images to an
  existing release.
- CI: "Pi image configs" (cloud-init schema on Debian 13 and Ubuntu 26.04),
  "Pi edge install" (`01-install.sh --edge` on arm64 runners) and the
  "Raspberry Pi image" workflow (builds and inspects both images on arm64).

### Changed

- sdrdsp sizes the output buffers of radio sources, file sources and
  first-stage channel filters to about 20 ms of samples instead of GNU
  Radio's 32 KiB default. The scheduler was the bottleneck at MS/s rates:
  8 NBFM channels from one 10 MS/s stream now run about 2.1× faster
  (3.3× to 6.9× real time on the test machine), a single NBFM receiver at
  10 MS/s 2.9× faster. Numbers in [docs/benchmarks.md](docs/benchmarks.md).

### Fixed

- Dire Wolf stations never started: Dire Wolf exits without a configuration
  file. They now use the receive-only `scripts/direwolf-rx.conf` (installed
  with the packages). The station command dropped the no-op `-D 1`.
- The message store gained a `run_id` column and a `runs` table. Existing
  databases are upgraded in place on the first start.

## [0.4.0] - 2026-12-13

Aircraft on a map and a proper clock: one RTL stick decodes ADS-B for a
tar1090 map, each of several RTL sticks gets its own serial, and the 10 MHz
GPS reference becomes the clock every radio is measured against. Still not
run on the real radios.

### Added

- ADS-B map: `scripts/06-adsb.sh` builds readsb v3.16.22 from source (tag
  checked against its commit) and starts tar1090 from `adsb/docker-compose.yml`
  (image pinned by digest, port 8078, Dependabot watches it). `sdrbox adsb
  env` writes the map's `.env` (antenna position, Beast port, time zone) from
  the stations file; `.env` is ignored by git. Guide: `docs/adsb.md`.
- `sdrbox rtl-serial`: lists RTL sticks with their serials, flags duplicates
  and writes a new serial with `rtl_eeprom` (only with one stick plugged in,
  unless `--several`; asks first; `--dry-run`).
- `clock: external` per device for radios that run from the 10 MHz GPS
  reference (HackRF, Airspy R2, bladeRF). sdrbox rejects a `ppm:` on them,
  and `sdrbox bench --carrier` fails one that reads more than 0.2 ppm off.
- The setup wizard gives a third RTL stick an APRS station (Direwolf on
  144.800 MHz); the example stations file and the simulated radios have
  three sticks.
- CI: "readsb build" (Debian 13 and Ubuntu 26.04) and "ADS-B map" (sdrbox's
  readsb command line against the real readsb, the pinned map serving its
  page and `aircraft.json`).
- Docs: the GPSDO as the primary clock reference in `docs/bringup.md` (which
  radios take 10 MHz, levels, carriers derived from it); in
  `docs/rf-frontend.md` the antenna assignment, ADS-B next to an airport,
  satellite dish converters (LNB supply, LNB drift) and the oscilloscope and
  logic analyzer on the bench; the rest of the inventory in
  `docs/hardware.md`.

### Changed

- The readsb station now serves Beast output on port 30005 (`beast_port:` to
  change it; readsb opens no port with `--net` alone), passes the stations
  file's `location:` as `--lat`/`--lon`, and takes `bias_tee: true`.
- The firewall's default ports add 8078 (map) and 30005 (Beast); an existing
  `/etc/sdr-box.conf` keeps its own list, so add them there.
- Hints for duplicate RTL serials (`02-check-devices.sh`, wizard,
  troubleshooting) point to `sdrbox rtl-serial`.

## [0.3.0] - 2026-12-13

Ready for the bench: the box now measures each radio against pass marks,
watches its live streams for dropped samples and USB errors, power-cycles a
radio that hangs, pauses nearby receivers while it transmits, knows which
country it listens in (Switzerland and France built in, several at once),
keeps its web ports on the local network and backs itself up. Still not run
on the real radios; `docs/bringup.md` is the plan for that first run.

### Added

- `sdrbox bench` and `sdrdsp bench`: the bring-up measurements per radio, one
  after another or `--together`: dropped samples, delivered sample rate, level
  and, with `--carrier`, the clock error in ppm, with pass/fail marks, a
  Markdown table for the hardware report and a JSON copy in
  `/var/lib/sdrbox/bench`. New `ppm:` per device in the stations file, passed
  to decoders, sdrdsp jobs and OpenWebRX+. Test plan: `docs/bringup.md`.
- Stream health and `GET /metrics` (Prometheus): dropped-sample lines per
  station, USB errors from the kernel log, job CPU and memory, free disk,
  temperature; new drops, USB errors and low disk show as health warnings.
- `sdrbox power-cycle` and `sdrbox serve --auto-power-cycle`: switch a hung
  radio's USB port off and on with uhubctl (`power: {hub, port}` per device),
  with a cooldown and a daily cap; udev rule so group plugdev may do it.
- TX guard: `sdrdsp tx-test` asks sdrbox (`POST /api/tx/begin|end`) to pause
  receive stations tuned near the TX frequency and to free the transmitting
  radio, and refuses without it unless `--no-guard`; stations resume when the
  test ends or after `tx_guard: max_seconds`.
- Regions (`regions: [CH, FR]`, several at once): extra OpenWebRX+ profiles
  (radiosondes, DCF77, ALS162), suggested stations, regulator links and
  receive rules; `sdrbox regions`, `GET /api/regions`; local regions in
  `/etc/sdrbox/regions/`. TX limits stay with the licence country.
- `sdrbox backup` / `sdrbox restore` and a weekly `sdrbox-backup.timer`:
  stations, settings, OpenWebRX+ users and a consistent copy of the message
  database in one owner-only archive.
- Firewall for the web ports (`scripts/firewall.sh`,
  `sdr-box-firewall.service`): 8080, 8073 and 55132 answer the local network
  only, filtered before Docker's rules (which bypass ufw); tested in network
  namespaces in CI.
- `sdrbox doctor` shows each radio's USB link speed and warns when the
  bladeRF runs on USB 2.
- Docs: `docs/bringup.md`, `docs/rf-frontend.md`, `docs/monitoring.md`,
  `docs/security.md`, `docs/regions.md`.

- `docs/releases/v0.2.0.md`: hand-written notes for 0.2.0 with highlight,
  package and command tables, and a **Release notes** workflow that rewrites
  the notes of a published release from `main` without moving its tag.

### Changed

- OpenWebRX+ is pinned to release 1.2.133 by digest instead of `:latest`;
  Dependabot proposes updates.
- `sdrbox.service` joins group `systemd-journal` to read the kernel log.
- `--ppm` is accepted by `sdrdsp record` too.

### Fixed

- Release notes no longer break lines where CHANGELOG.md wraps them, and do
  not link a compare view to a version that was never tagged.

## [0.2.0] - 2026-12-13

The box can now install itself from a USB stick, set itself up on first boot,
hand receivers to OpenWebRX+, run GNU Radio receivers and timed satellite
recordings as supervised jobs, keep everything it decodes, and ship as Debian
packages with tagged releases. Nothing here has run on the real radios yet.

### Added

- OpenWebRX+ bridge: `run: openwebrx` stations write OpenWebRX+'s `sdrs`
  device list into its `settings.json` (only `sdrbox-*` entries are touched,
  atomic write, one-time backup) and restart the container once per burst of
  changes. Built-in Region 1 band profiles fitted to each radio, overridable
  in an `openwebrx:` section; `sdrbox openwebrx render` prints the result
  without writing; a dashboard panel shows the bridge state.
- `run: sdrdsp` stations: sdrbox starts and supervises sdrdsp `rx`, `record`
  and `multi` jobs; `source: file:<rec>.sigmf-meta` replays a recording.
  TX commands are refused when the stations file loads and again on the final
  command line: sdrbox never transmits.
- sdrdsp `--events`: JSON lines for signal open/close, decoded Morse and
  recording start/done, shown on the dashboard; `testsignal --morse` makes
  keyed test recordings.
- Decoded-message store: every decode goes into SQLite with full-text search,
  classified as ADS-B, AIS, APRS, pager, ISM or other with key fields indexed.
  Direwolf and multimon-ng text output is parsed; readsb/dump1090 aircraft are
  read from `aircraft.json`. `/api/messages`, `/api/messages/stats`,
  `/api/messages/export.csv`, `sdrbox messages search|stats`, a Message log
  panel, retention, `--db` and `--no-store`.
- Scheduled runs: `schedules:` with `at:` times (daily, weekdays, every N
  minutes) or satellite passes take a device over and give it back to the
  previous station afterwards; overlaps are decided by priority.
  `/api/schedule`, `run-now`, `sdrbox schedule list` and a Schedule panel.
- Satellite pass prediction (optional `sdrbox[sat]`, sgp4) from CelesTrak OMM
  elements cached 12 h or a local TLE/OMM file. The example records
  Meteor-M N2-3 and N2-4 LRPT on 137.9 MHz (NOAA 15/18/19 were switched off
  in 2025).
- Debian packages `sdr-box` (meta), `sdrbox` and `sdrdsp` for Debian 13 and
  Ubuntu 26.04, built reproducibly by `scripts/build-debs.sh`; install with
  `sudo apt install ./dist/*.deb`. systemd units, the `sdr` service user, a
  udev rule for the five radios, the kernel blacklist and a conffile
  `/etc/sdrbox/stations.yaml`. `01-install.sh --with-debs`.
- First-boot wizard: `sdrbox setup` recognises the RTL-SDR V3 and NESDR,
  Airspy (+SpyVerter), bladeRF (+XB-200) and HackRF, proposes a stations
  file, shows a diff and writes it with a backup; `sdrbox-firstboot.service`
  runs it once radios are present. Also `sdrbox --version`.
- USB installer image: `image/build-iso.sh debian|ubuntu` remasters the
  official Debian 13 netinst (preseed) or Ubuntu 26.04 live-server
  (autoinstall) ISO with our packages into a BIOS+UEFI USB image that installs
  the box unattended. It erases the target disk, so it needs `--erase-disk-ok`
  and asks once at boot unless built with `--no-confirm`. `image.yml` builds
  both ISOs on demand and for tags (too large for every pull request).
- Hardware smoke test `scripts/05-smoke-test.sh`: USB presence, tools,
  firmware/FPGA versions, a short receive-only capture per radio, dropped
  samples, USB controller sharing; PASS/WARN/FAIL table and JSON report. Every
  radio command goes through a receive-only guard.
- Releases: `vX.Y.Z` tags run the full CI, build the `.deb` files, the sdrbox
  wheel and sdist, `SHA256SUMS` and `COMMIT-LOG.txt`, and publish a GitHub
  release with notes from this file (`docs/releasing.md`).
- CI: package install and `01-install.sh` in clean Debian 13 and Ubuntu 26.04
  containers, end-to-end test of sdrbox running sdrdsp on a recorded signal
  (decoded Morse reaches the feed), smoke test against stub tools, installer
  config validation (debconf, Subiquity schema). All in the `CI gate`.
- Dashboard live updates: the page follows `/api/events` (server-sent
  events) instead of asking every 2 seconds, and falls back to polling when
  the stream cannot stay open; the header says which.
- Job logs: a **Log** button per station shows the job's command line, state
  and last output lines (`/api/stations/{name}/log`).
- Edit stations from the dashboard (`sdrbox serve --allow-edit`): add,
  change, rename and delete, each checked like `sdrbox check` and against the
  schedules, with a timestamped backup; only the changed station restarts
  (`Manager.reload`). `args` stays file-only. `/api/config`,
  `PUT|DELETE /api/stations/{name}`.
- Optional dashboard login: `sudo sdrbox token` writes `/etc/sdrbox/token`;
  with it the page asks once per browser (HttpOnly, SameSite=Strict cookie)
  and scripts send `Authorization: Bearer`. Extra service options go in
  `/etc/default/sdrbox` (`SDRBOX_ARGS`).
- `sdrbox doctor`: one read-only Markdown report (versions, USB tree,
  SoapySDR and each radio's tool, kernel and service logs, health log,
  stations file) with secrets redacted, to attach to an issue.
- `01-install.sh --dry-run` (what an install would add, no sudo) and
  `--check` (exit 1 when something is missing); `scripts/uninstall.sh`
  removes what the scripts installed by hand and, with `--packages`, purges
  the packages after backing up `/etc/sdrbox`. Data and drivers stay.
- Docs: [troubleshooting](docs/troubleshooting.md),
  [dashboard](docs/dashboard.md), [step-by-step install](docs/install.md),
  [CONTRIBUTING.md](CONTRIBUTING.md), and issue forms for hardware reports and
  bugs. The README starts with the quick start and the real clone URL.
- CI: the dashboard in headless Chromium (login, live updates, start/stop,
  log, station editor), a package upgrade test from the latest release (the
  admin's stations file and state must survive), `--check` and the uninstaller
  after the installer test, and an sdrdsp coverage floor.

### Changed

- The project is now under the MIT licence (`LICENSE`).
- `sdrbox.service` runs `/usr/bin/sdrbox`; the health check runs
  `/usr/lib/sdr-box/scripts/02-check-devices.sh`.
- Features plug into sdrbox through `extensions.py` (manager events, API
  routes, dashboard panels) instead of editing the core.

### Fixed

- Stopping a job right after starting it could leave its process running.
- One failing package install script (for example the bladeRF firmware
  download without network) no longer blocks every later package in
  `01-install.sh`.
- sdrbox finds `record-iq.sh` when installed outside the repository.

## [0.1.0] - 2026-12-12

First version: install scripts for both distributions, the sdrbox controller,
GNU Radio flowgraphs with the sdrdsp tools, and CI. Never tagged; the history
below is from pull requests #1 to #3.

### Added

- Base installer for Debian 13 (trixie) and Ubuntu 26.04 as parallel
  first-class targets (`scripts/01-install.sh`): packages, driver blacklists,
  udev rules, Docker and the daily health-check timer.
- Device checks and stream tests for the RTL-SDR sticks, Airspy R2, HackRF and
  bladeRF x115 (`scripts/02-check-devices.sh`), firmware helpers
  (`scripts/03-update-firmware.sh`) and a host report (`scripts/00-host-report.sh`).
- Workstation layer (`scripts/04-workstation.sh`): build tools, decoders, a
  Python environment, data folders, logging and USB tuning; SigMF IQ recorder
  (`sdr-record`) and a source builder (`sdr-build`).
- OpenWebRX+ in Docker with device profiles for the five radios.
- sdrbox controller (#1): device inventory with simulated devices, stations
  file, leases, decoder commands, job supervisor, health checks, REST API,
  dashboard, `sdrbox devices|check|status|serve` and a systemd unit; later
  extension hooks for manager events, features and dashboard panels.
- GNU Radio flowgraphs and the `sdrdsp` package (#2): nine flowgraphs, receive,
  multi-channel listening, SigMF recording and guarded transmit tests, all
  runnable on recordings; diagrams and hardware pictures.
- CI (#3): lint job (ruff, shellcheck, markdownlint, lychee, actionlint,
  flowgraph structure), package lists resolved on both distributions, sdrbox
  tests with a coverage floor, flowgraph tests, a single `CI gate` check,
  Dependabot and a pull request template.

### Changed

- The DSP package is named `sdrdsp`, beside the `sdrbox` controller.
- All Python code is linted and formatted with ruff.

### Fixed

- Package names that CI found missing on one of the two distributions.
