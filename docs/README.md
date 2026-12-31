# Documentation

The [project page](../README.md) says what SDR box is. This page lists every guide.
Start with the task at hand, or look for a topic in the [list of all pages](#all-pages).

## By task

| Task | Start here |
| --- | --- |
| See current priorities and follow-up issues | [Project roadmap](roadmap.md) and [operator needs](operator-needs.md) |
| Choose a platform and understand what has actually been tested | [Support and qualification levels](support-levels.md), then [Platforms and radios](platforms.md) |
| Install or update a Linux PC | [Installation](install.md), then [Your first evening with the box](first-evening.md) |
| Boot a live system, prepare a Pi or use Windows | [USB images](../image/README.md), [Raspberry Pi](raspberry-pi.md), [Windows](windows.md) |
| Configure and operate the controller | [Dashboard](dashboard.md), [Controller reference](../sdrbox/README.md), [Troubleshooting](troubleshooting.md) |
| Bring up a physical radio | [Bring-up plan](bringup.md), [Hardware reference](hardware.md), [Inventory](inventory.md) |
| See what the box asks online, and stop it | [Privacy](privacy.md) |
| Check a download, or see what is signed | [Security and release integrity](release-integrity.md) |
| Understand deployment security or report a vulnerability | [Security and backups](security.md), [Hardening review and follow-ups](security-review.md), [Security policy](../SECURITY.md) |
| Develop or release the project | [Contributing](../CONTRIBUTING.md), [Architecture](architecture.md), [Releasing](releasing.md) |

## All pages

| Page | What is in it |
| --- | --- |
| [support-levels.md](support-levels.md) | The difference between implementation, simulated/recorded tests, packaging, physical qualification and endurance evidence |
| [security-review.md](security-review.md) | P0/P1 remediation evidence and the remaining security qualification/defence-in-depth register |
| [release-integrity.md](release-integrity.md) | **Security and release integrity**: verify a download, what each check proves, what is signed on which platform, the checks that run, and what is missing |
| [development-practices.md](development-practices.md) | Project-management, testing/CI, security, performance, documentation and release working agreement |
| [testing.md](testing.md) | How the project is tested: what runs on every pull request and every night, where each test lives, markers, property-based tests, coverage floors |
| [platforms.md](platforms.md) | **Capability matrix by platform and radio**: what the PC install, live USB, Pi images and Windows bundle carry, `sdrbox extras`, and which hardware paths are implemented; qualification is tracked separately |
| [install.md](install.md) | The scripts one at a time, workstation layer, IQ recording, USB ports, health check, `--dry-run`/`--check`, uninstall |
| [demo-site.md](demo-site.md) | **Demo website**: replays of the dashboard, a TDOA hunt, ADS-B, a waterfall and the inventions on synthetic data; how it is built and published |
| [storage-and-profiles.md](storage-and-profiles.md) | **External data disk and box profiles**: recordings and validation results on a disk labelled `SDRBOX-DATA`, profiles for RAM-only live boots, permanent installs and Pi cards, zram and live-session speed |
| [dashboard.md](dashboard.md) | The dashboard: pages by theme (Overview, Guide, Decoders, Tracking, Spectrum & RF, Ham radio, Lab, Fleet, System, Map, Point, Transmit), light, dark and red night colours, live view, job logs, editing stations, login token, API |
| [guide.md](guide.md) | **Guide page** (`/guide`): nine goals, from the first aircraft to a clock calibration, each with its steps; a strip goes along to the tools, and the box sees which steps are done |
| [fleet.md](fleet.md) | **Several boxes on one page** (`/fleet`): the PC and its Pi nodes with health, radios, stations and decodes; pairing with a code, what a node lets the main box do, TDOA recordings with a key that opens nothing else, what the other boxes hear on the map and, if both sides want it, in one message log |
| [traffic-map.md](traffic-map.md) | **Map page** (`/map`): APRS, aircraft, ships, sensors, sondes, WSPR spots, satellites, receivers and fox hunt bearings on one map, with trails, a time slider and replay |
| [bearing.md](bearing.md) | **Direction finding** · Compare frequencies, modes and antennas in the dashboard or CLI. Check switched levels, calibrated pairs and arrays against a known beacon |
| [pointing.md](pointing.md) | **Point page** (`/point`): a Yagi or another directional antenna turned by hand, with a phone as its instrument panel: signal meter with a tone, compass, bearings that cross on the map, the antenna's pattern, where to point through a satellite pass, and a check against known directions. Tested on simulated radios only so far |
| [bearing-terrain.md](bearing-terrain.md) | **Terrain for a bearing**: the hills in each candidate direction, and echoes that could fake one |
| [transmit.md](transmit.md) | **TX page** (`serve --allow-tx`): CW beacon, test tone, APRS, playback of your recordings from the HackRF or bladeRF; band allowlist, callsign ID, arm and confirm, STOP, audit log |
| [first-evening.md](first-evening.md) | **Your first evening with the box**: seven things to do, from the update to aircraft on a Windows PC, with what came out on real radios |
| [troubleshooting.md](troubleshooting.md) | Symptoms and fixes for the first run on the radios, and for reception that is weak, silent or wrong; `sdrbox doctor` |
| [field-tests.md](field-tests.md) | **Field tests**: every check on a real radio, which ones passed, when and with which radio, and which are still open; the same list as in the dashboard (Guide page), where you note your own |
| [sdrbox/README.md](../sdrbox/README.md) | The controller: stations file, decoders, message store, schedules, commands |
| [architecture.md](architecture.md) | How sdrbox is built |
| [diagrams.md](diagrams.md) | System, software layers, receive chain, multi-receiver and TX sequence (Mermaid) |
| [bringup.md](bringup.md) | **The first run on the radios**: steps with pass marks, `sdrbox bench`, the 10 MHz GPSDO as clock reference |
| [windows.md](windows.md) | **Windows (setup program or zip)**: sdrbox, dashboard, sdrdsp, GNU Radio, SoapySDR and the radios' drivers, decoders with Windows builds, aircraft with sdrdsp; the driver step without Zadig, updates, where files go, what works |
| [raspberry-pi.md](raspberry-pi.md) | **Raspberry Pi 3 / 4 edge node**: what each Pi can carry (bladeRF only on a Pi 4), SD-card images (Raspberry Pi OS or Ubuntu), the Pi's radios used from the main box |
| [kiosk.md](kiosk.md) | **Touch kiosk**: the dashboard full screen on a Pi touch screen (official 7", HDMI or SPI panels) or any monitor, with an idle screensaver of live data; settings from the SD card |
| [adsb.md](adsb.md) | ADS-B on its own RTL stick and the aircraft map (readsb + tar1090), serials per stick |
| [airspy-families.md](airspy-families.md) | **Airspy models**: how to tell them apart, their firmware, and which take a GPS clock |
| [airspy-report.md](airspy-report.md) | **Airspy interruptions**: compare the logs of two Debian setups with `scripts/airspy-report.py` |
| [airspy-community-firmware.md](airspy-community-firmware.md) | **Community firmware for the Airspy R2**: what two others built, what it shows about lost samples, why SDR box does not install it |
| [airspy-r2-upstream.md](airspy-r2-upstream.md) | **Airspy R2 upstream comparison** of packing modes, tuner precision and clock settings after rc10-6 |
| [Airspy R2 firmware lab](../firmware/airspy-r2/README.md) | Source and simulations of an experimental firmware. Nothing in it can be installed |
| [receiver-performance.md](receiver-performance.md) | **Firmware trials**: what another receiver firmware would have to prove first. Keep the maker's firmware |
| [airspy-hf.md](airspy-hf.md) | **Airspy HF+** Dual Port and Discovery: what it can receive, its driver, rates and gain |
| [bladerf.md](bladerf.md) | **bladeRF x40 and x115 with an XB-200**: cables, clock, first test, sending and receiving at once |
| [sdrplay.md](sdrplay.md) | **SDRplay RSP**: the program of its maker that you install by hand, inputs, rates, gain and bias tee |
| [more-radios.md](more-radios.md) | **More radio models**: which ones work, which could come next and what each needs, which one to buy |
| [ais-acars.md](ais-acars.md) | Ships (AIS-catcher) and aircraft messages (acarsdec) on any of the radios |
| [bias-tee.md](bias-tee.md) | **Bias tee (antenna port power)**: which of the radios has one (voltage, current, revision), `bias_tee:` on a radio or a station, how every job gets it, safety with DC-shorted antennas |
| [rf-frontend.md](rf-frontend.md) | Antennas and which radio gets which, filters, LNAs and bias tee, input limits, ADS-B near an airport, dish converters, scope and logic analyzer, TX guard, 10 MHz reference, grounding, interference, heat |
| [workbench.md](workbench.md) | **Capture workbench** ("Wireshark for radio"): recordings with rich SigMF metadata, replay through any station's decoder, live and replay runs side by side, waterfall with decodes |
| [tdoa.md](tdoa.md) | **Locating transmitters (TDOA)** from the PC and edge nodes: a DAB+ reference removes clock offsets; aircraft (ADS-B) measure node clocks and check the accuracy |
| [wireguard.md](wireguard.md) | **Remote TDOA nodes over WireGuard**: nodes record at an agreed time and send the file; WireGuard, chrony and pairing |
| [gain.md](gain.md) | **Gain and sensitivity**: every radio's real gain stages, auto-tuning per radio and band before a station starts, learning from decoded traffic, pins from the dashboard |
| [calibration.md](calibration.md) | **Calibration**: clock error from DAB+ (no generator), carrier or GPSDO lock, drift log, gain and noise-floor maps, antenna ranking, report |
| [checkup.md](checkup.md) | **Station check-up** (`sdrbox checkup`, System page): noise and carriers that never stop at one radio, a leaking 10 MHz clock among them, compared with the check before, and what to do |
| [rf-chain.md](rf-chain.md) | RF chain per radio and 10 MHz clock distribution (Mermaid) |
| [clock-reference.md](clock-reference.md) | **Clock reference**: which radio runs from the 10 MHz GPSDO and which from its crystal (`sdrbox clock`), compared with `clock:`; the 10 MHz checked against DAB+ transmitters; GPSDO fix, satellites and PPS from gpsd; kernel PPS; Leo Bodnar GPS clock status, guarded settings, [passive and on-demand satellite readings](bodnar-telemetry.md) and [read-only LBE-142x checks](bodnar-142x.md) |
| [bodnar-comparison.md](bodnar-comparison.md) | **Leo Bodnar clocks**: read one with two programs on Linux and compare |
| [Field checklist](field-checklist.md) | Verify GPSDO identity and lock flags, OpenWebRX+ listener continuity, TETRA frequency measurements and the DMR channel scan. |
| [dmr.md](dmr.md) | **DMR networks** (`sdrdsp dmr`, dashboard Decoders page): every DMR channel in a band slice, live or in a recording, with colour code, Tier III network, site and announced neighbour sites, vendor systems by name, use of both time slots and encryption flags; no voice, no addresses, no decryption; tested on synthetic signals and against DSDcc, including one public off-air sample, and on one amateur repeater received by the box, with two calls |
| [tetra.md](tetra.md) | **TETRA network monitor** (`sdrdsp tetra`, dashboard Decoders page): which TETRA networks and cells are on the air, location areas, neighbour cells, load, security class and encryption flags from the broadcast signalling only; no voice, no addresses, no decryption; tested on synthetic signals, against osmo-tetra and on real networks received with a bladeRF |
| [satellite-pictures.md](satellite-pictures.md) | **Pictures from weather satellites** (`sdrbox satpictures`, dashboard Decoders page): Meteor-M passes are recorded, cut down to the satellite's channel (`sdrdsp reduce`), decoded with SatDump and shown with their number of frames |
| [weather-satellites.md](weather-satellites.md) | **Weather satellites** (`sdrbox weathersats`, dashboard Decoders page): what Meteor-M, MetOp, Elektro-L3, NOAA and Meteosat send today, which antenna and radio it takes, building a V-dipole for 137 MHz and a helix feed for a TV dish, schedules to copy, a self-test with made-up signals. At 1.7 GHz not tried on a real satellite yet |
| [helix-antenna.md](helix-antenna.md) | **A helix antenna in three levels**, from a drain pipe with a tin lid to one for outdoors: drawings, templates in real size, wire, supports and cables for 1.7 GHz, the same design at other frequencies. Calculated and simulated, not built yet |
| [helix-holder/](helix-holder/README.md) | **A holder for that antenna from a 3D printer**: print files for 9 to 11 turns and three thicknesses of wire, drill template, steps, source. Drawn and checked on the computer, not printed yet |
| [amateur-satellites.md](amateur-satellites.md) | **Amateur satellites and the ISS** (`sdrbox satplan`, `sdrdsp downlink`, dashboard Decoders page): which of some thirty satellites are worth recording tonight and why, one station tuned for each pass, then pictures (SSTV), packets (1200 and 9600 baud) and Morse beacons without the Doppler shift. The Doppler curve of a pass names every satellite in the recording and says how far off its frequency is. On real passes the curves worked and Morse of three satellites was read; packets and pictures not yet |
| [tetrapol.md](tetrapol.md) | **TETRAPOL networks** (Polycom, INPT; `sdrdsp tetrapol`, and in the network watch): which cells are on the air, their channels, neighbours and load, and whether calls are marked as encrypted, from what a cell tells every radio; no speech, no messages, no radio or group numbers, no decryption; tested on synthetic signals, against TETRAPOL-kit and for an hour on real networks |
| [network-watch.md](network-watch.md) | **DMR, TETRA and TETRAPOL networks across several radios** (`sdrbox netwatch`, dashboard Decoders page): some radios stay on the control channels, the others visit the channels those hand out and search the bands; one view per network with who hears what, also what a paired box heard; the plan follows the networks to their neighbour sites, DMR and TETRAPOL channel numbers get their frequencies, and the load of each site is kept for a year. Tested on made-up networks, and with two real radios on TETRA and one DMR network |
| [station-watch.md](station-watch.md) | **Station watch**: a short list of cells and repeaters, and an alert when one goes quiet |
| [decoder-test.md](decoder-test.md) | **Decoder test**: every digital reader on one of your recordings, compared with the result you kept |
| [clear-traffic.md](clear-traffic.md) | **Clear DMR and TETRA calls** (`sdrdsp calls`, dashboard Decoders page): records calls that are not encrypted, with the share of wrong bits, and makes sound of them with voice decoders that you build yourself; keeps clear text messages too. Amateur bands at any time, other channels only in test mode or with a switch of the box's administrator, the [exception for skilled, licensed operators](clear-traffic.md#the-exception-for-skilled-licensed-operators) who are authorized for a network; nothing encrypted is ever kept. Tested on made-up signals and, for DMR speech, one public off-air sample, not yet with the box's own radios |
| [inventions.md](inventions.md) | **Inventions**: 42 receive-only experiments (one is a fuzzer for the box's own parsers) with ratings, diagrams, references and runnable code (`sdrdsp invent`): winds aloft from airliners, drone Remote ID, WSPR and APRS panels, meteor counting, ISM census, hydrogen line, speed of light from a coax stub, Inmarsat wobble, DMR/TETRA/PMR446 identification, TETRA and DMR network monitors, weather balloons on the map, FM stations by name with distant reception, GPS interference seen through aircraft, trunked-radio traffic, sidereal day, atmospheric refraction, presence, solar flares, passive radar and more |
| [privacy.md](privacy.md) | **What goes online**: every service the box asks by itself, what it learns and when, one switch that stops it all, and the optional check for a new version |
| [data-sharing.md](data-sharing.md) | **Data hub** (`sdrdsp hub`): fetch space weather, WSPR, OpenSky, SatNOGS, SondeHub, aprs.fi and APRS-IS data; export your decodes as JSON lines, GeoJSON or CSV; share with WSPRnet and APRS-IS (opt-in, off by default) |
| [tracks.md](tracks.md) | **Tracking**: every sender over time across radios and decoders, links (aircraft and its ACARS, several radios, hunter bursts decoded, senders heard together), the live feed's details, and a **fox hunt** panel with a level meter, bearings and where they cross |
| [gadgets.md](gadgets.md) | **Gadgets** in the spirit of Flipper Zero and PortaPack Mayhem (`sdrdsp gadget`): Flipper `.sub` and Mayhem `.C16` captures to and from SigMF, a ProtoView-style pulse analyzer, a signal hunter, the sensor bestiary, a fox-hunt meter, and for licensed hams a waterfall painter, POCSAG pages and AX.25 chat through the TX guard |
| [weak-signals.md](weak-signals.md) | **Weak signals in heavy noise** (`sdrdsp weak`): matched filter, folding, carrier search, cyclostationary detection, spectral kurtosis, noise blanker, cross-receiver coherence and combining, coincidence between nodes |
| [environment.md](environment.md) | **Environment context** (`sdrdsp context`): earthquakes, lightning, storms, Kp, solar flux, flares, ionosondes, and honest correlation tests against what the radios hear |
| [propagation.md](propagation.md) | **Propagation** (`sdrdsp prop`): terrain from Copernicus/SRTM, line of sight, diffraction, reflections, troposcatter, ducting from the weather, HF model, and an advice-only TX-window planner for the ham bands |
| [gps.md](gps.md) | **GPS** (`sdrdsp gps`, dashboard panel): satellites on L1 with any Airspy, HackRF, bladeRF or RTL-SDR, each radio's clock error against GPS (parts per billion, no 10 MHz input), position fix with GNSS-SDR, snapshots whenever a radio is idle. A [station that moves](gps.md#a-station-that-moves) (car, boat, camper) takes its place from gpsd all the time |
| [ham-info.md](ham-info.md) | **Ham info** (`sdrdsp spacewx`, dashboard panel): solar flux, sunspots, Kp, flares, protons, NOAA scales and alerts, 3-day forecast, band outlook and MUF, grey line, aurora odds, satellite passes with optional SatNOGS downlinks, nearby repeaters with shift and tone from HearHam, the ÖVSV (Austria) and local directories, a scan list for CHIRP, HF beacons sending now (`sdrdsp beacons`), APRS and WSPR matches, local noise readings, and checked references (IARU R1 band plans, Swiss rules, SWPC) |
| [antenna-survey.md](antenna-survey.md) | **Antenna survey**: coverage per antenna and direction from ADS-B, AIS and APRS positions, gaps, horizon, composite of all radios, before/after; one radio through [every source in turn](antenna-survey.md#every-source-in-turn) with the result band by band; noise check on ticked bands (satellite downlinks too) and a GPS sky view |
| [reception-3d.md](reception-3d.md) | **3D reception map**: the space the antenna really covers over the terrain, how often aircraft are heard in it, what is missed and why, what more signal would bring, every place a signal came from in the kept history, direct against bent or reflected per point, the land up to 200 km around by how a signal gets here and which bands should be open, live traffic, antenna positioning advice, what another height or place would bring, the best places nearby, how many messages of aircraft and ships arrive, reception by the hour, a day played back, two antennas in one picture, weather balloons and fixed senders as tests, [every band](reception-3d.md#every-band) with what it heard and missed, files for Google Earth, a 3D printer and Blender, before/after an antenna change and over time |
| [rf-map.md](rf-map.md) | **RF-pollution map** (`sdrdsp rfmap`): noisy and quiet places from OpenStreetMap, the transmitter registers of Switzerland, Austria, France, Italy, the UK, the USA and Canada (Australia: not tried on the real file yet), your own lists, OpenCelliD and WiFi counts, got from the panel; zoom, move and pick any spot; [automatic repeater overlays](rf-map.md#find-nearby-repeaters-without-a-csv); measured points from a radio on a walk; quiet sites and TDOA node layouts |
| [ideas.md](ideas.md) | Techniques from other SDR projects: what was taken, what is still open |
| [inventory.md](inventory.md) | Inventory per item (serials, revisions, firmware, photos) and what is still to get |
| [gpu.md](gpu.md) | **GPU acceleration** (Vulkan, optional): many channels from one stream through one shared FFT, for an old GTX 750, Intel/AMD graphics or a Pi 4; automatic CPU fallback. Not measured on a real card yet |
| [acceleration.md](acceleration.md) | **CPU and GPU acceleration**: SIMD level of this CPU (SSE2 to AVX-512, NEON), VOLK profiled per CPU at boot, optional CUDA, `sdrdsp cpu`; why not OpenCL, Windows ML, DirectML |
| [nvidia.md](nvidia.md) | **NVIDIA cards, Maxwell first** (GTX 745, GTX 750): the right driver branch (580 is the last) and its apt pin, NVK status per distribution, monitoring, limits, GTX 745 vs 750 speed |
| [system-tuning.md](system-tuning.md) | **System limits for SDR**: USB buffers, autosuspend, socket buffers, CPU governor, zram, service limits on by default; real-time priority, writeback and IRQ balancing on request (`sdrbox tune`) |
| [benchmarks.md](benchmarks.md) | `sdrbox perf`: DSP, decoders, streaming, API and storage on Debian vs Ubuntu, x86-64 vs ARM64; what each radio needs; tuning suggestions |
| [unattended-stations.md](unattended-stations.md) | **Stations that run alone**: which of the next four settings you need, and what to check after each |
| [Station health](station-health.md) and [resource limits](station-limits.md) | Opt-in progress checks, bounded restart attempts and Linux cgroup budgets |
| [Shared capture](shared-capture.md) and [edge IQ](edge-iq.md) | Multiple receive channels on one radio or a fixed stream to a restricted SSH reader |
| [Dashboard backups](security.md#dashboard-backups) | Request a private snapshot from the System page and check it on the host |
| [radio-plan.md](radio-plan.md) | **Who gets which radio** (dashboard Overview, `sdrbox plan`): what holds each radio now, what is planned, who wins and why, warnings ahead of time; book a radio for a while or for one program |
| [maintenance.md](maintenance.md) | **Unattended running**: `sdrbox clean` (disk space, file owners, hourly), alerts by ntfy, webhook or e-mail, what the box does when a file, the disk, the network or the clock fails, recovery of failed stations and radios plugged in late, rules that react to decodes (alert, start a station), schedules that retry and refresh orbital elements, the sdrbox and Raspberry Pi watchdogs |
| [signal-generator.md](signal-generator.md) | **A test signal by cable** from a small Si5351A board, 8 kHz to 160 MHz and its multiples: is a radio deaf, how far off is its clock |
| [weather sensor](../firmware/weather-868/README.md) | **An own weather sensor** at 868 MHz from two small boards; it shows up in the Sensors panel |
| [station-report.md](station-report.md) | **Station report**: a day or a week on one page and as a message: what was heard, what is new, what broke and came back, passes, sensors |
| [home-assistant.md](home-assistant.md) | **Home Assistant and MQTT**: sensors, stations, radios and problems appear in Home Assistant by themselves; decodes of OpenWebRX+ (FT8, APRS, ships, aircraft, balloons) come into the message log |
| [monitoring.md](monitoring.md) | Lost samples and what they mean for each radio, USB errors, Prometheus `/metrics`, power-cycling a hung radio |
| [accounts.md](accounts.md) | **Logins and roles for people who share a box**: viewer, operator, admin, who may transmit, the `sdrbox user` command, what the token still opens |
| [security.md](security.md) | Firewall for the web ports (Docker-proof), logins, pinned OpenWebRX+ image, backups |
| [SECURITY.md](../SECURITY.md) | Supported security-fix policy and vulnerability reporting without publishing sensitive details |
| [regions.md](regions.md) | Receiving in your country: CH, FR, IT, DE, AT, ES, GB and US built in, a band plan for each ITU region, several countries at once; which country counts (`regions:`, the position or the licence); what may be received; visiting prefixes |
| [countries.md](countries.md) | **Rules by country** (`sdrdsp country`, dashboard panel): amateur bands, power, licence classes and visitors in 14 countries; transmitting abroad as F/HB9XYZ, in the USA with the call district; no transmitting while the GPS says another country; what changes across the next border; calling and emergency frequencies; add your own country |
| [hardware.md](hardware.md) | The radios, the rest of the inventory (antennas, GPSDO, test gear), coverage chart, TX bench, USB layout, makers' links |
| [firmware.md](firmware.md) | Firmware versions and recovery |
| [openwebrx-devices.md](openwebrx-devices.md) | OpenWebRX+ device profiles |
| [gnuradio/README.md](../gnuradio/README.md) | Flowgraphs, `sdrdsp` commands, TX safety rails, tests |
| [image/README.md](../image/README.md) | **Images**: the live USB system that changes nothing on the PC, the unattended USB installer (it erases the disk), and how the Raspberry Pi cards are built |
| [releasing.md](releasing.md) | Cutting a tagged release; what it contains; [CHANGELOG.md](../CHANGELOG.md) |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Working on the repository: checks, CI, pull requests, reporting hardware results |
