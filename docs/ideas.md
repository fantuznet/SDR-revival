# Ideas from the community

Techniques and features seen in other SDR projects and write-ups, what this
box took from them, and what is still open. This is a longer-horizon idea
backlog, not a delivery promise; accepted work and its current order live in
the [project roadmap](roadmap.md). Each open item below says what it would
need. Experiments of our own, with code you can run today, are in
[inventions.md](inventions.md).

## Taken

| Idea | Seen in | Here |
| --- | --- | --- |
| TDOA with unmodified RTL sticks and a reference transmitter for clock offsets | [TDoA thesis with RTL-SDRs](https://www.rtl-sdr.com/thesis-on-locating-transmitters-with-tdoa-and-rtl-sdrs/) | `sdrdsp tdoa` ([tdoa.md](tdoa.md)) |
| Aircraft positions as reference beacons to model receiver clocks | [mlat-server](https://github.com/mutability/mlat-server) (AGPL; ideas only, no code taken) | `sdrdsp adsb-sync` |
| GPS timestamps for TDoA across distant receivers | [KiwiSDR TDoA](https://www.rtl-sdr.com/kiwisdr-tdoa-direction-finding-now-freely-available-for-public-use/) | The GPSDO; the DAB+ reference covers nodes without GPS |
| DAB+ as a calibration source where GSM is gone | [CalibrateSDR](https://www.rtl-sdr.com/?p=49349) | `sdrdsp calibrate dab`, timing and carrier cross-checked |
| Hyperbola and heat-map views of a fix | KrakenSDR's [web interface](https://github.com/krakenrf/krakensdr_docs/wiki/05.-KrakenSDR-Web-Interface-Controls) | `tdoa.svg`, `tdoa.geojson` |
| Live map of fixes, repeated fixes on a schedule ("hunt mode") | [Kraken Pro Cloud Mapper](https://github.com/krakenrf/krakensdr_docs/wiki/11.-Kraken-Pro-Cloud-Mapper), KrakenSDR | The dashboard's TDOA panel on a street map, `sdrbox tdoa hunt` ([tdoa.md](tdoa.md#hunt-mode-and-the-live-map)) |
| Weather balloons with positions on the map | [radiosonde_auto_rx](https://github.com/projecthorus/radiosonde_auto_rx), [rs1729/RS](https://github.com/rs1729/RS) | `sdrdsp invent live radiosonde`, own decoder for the Vaisala RS41, Graw DFM and Meteomodem M10/M20, with a landing forecast on the map ([inventions.md](inventions.md#radiosonde)) |
| A map of GPS interference from aircraft reports | [gpsjam.org](https://gpsjam.org/faq/) | The dashboard's GPS interference panel, from your own ADS-B receiver ([inventions.md](inventions.md#gps-watch)) |
| A decoder that follows the noise instead of a fixed level | [rtl_433](https://github.com/merbanan/rtl_433/blob/master/docs/STARTING.md) recommends `-Y autolevel` | Every rtl_433 station, with a narrow slice of a wide radio in front ([architecture.md](architecture.md#which-radio-runs-which-decoder)) |
| A map that says when it gets no traffic | [docker-tar1090](https://github.com/sdr-enthusiasts/docker-tar1090) checks its own health | The dashboard compares the map's traffic with what the box receives ([adsb.md](adsb.md)) |
| Names of all FM stations, to notice distant reception | [redsea](https://github.com/windytan/redsea), [FMLIST](https://www.fmlist.org/) | The dashboard's FM stations panel, own RDS decoder ([inventions.md](inventions.md#fm-stations)) |
| Guides beside the page they explain, with steps that check themselves | Grafana's [interactive guides](https://grafana.com/docs/plugins/grafana-pathfinder-app/latest/getting-started/) | The dashboard's Guide page and its strip ([guide.md](guide.md)) |
| Sensors and states in Home Assistant by themselves | [rtl_433_mqtt_hass](https://github.com/merbanan/rtl_433/blob/master/examples/rtl_433_mqtt_hass.py) announces the sensors of rtl_433 | `mqtt:` in the stations file: sensors with the names of the Sensors panel, and stations, radios and problems too ([home-assistant.md](home-assistant.md)) |
| Decodes from OpenWebRX+ in the box's message log | [OpenWebRX+](https://github.com/luarvique/openwebrx) can report what it decodes over MQTT | The same `mqtt:` section reads them into the log, the Map and the callsign log ([home-assistant.md](home-assistant.md#decodes-from-openwebrx-into-the-message-log)) |

## Open

| Idea | Seen in | What it would take |
| --- | --- | --- |
| PPS injected into each radio's input to time-stamp recordings at distant nodes | [DART](https://www.rtl-sdr.com/dart-low-cost-rtl-sdr-tdoa-direction-finding-synced-via-gps-pps-injection/) (about 300 ns RMS between two nodes) | A GPS module per node, a resistive combiner, and pulse detection in `tdoa locate`; removes the need for a reference transmitter in band |
| Coherent direction finding (bearing) with several RTL sticks on one clock | [KrakenSDR](https://www.crowdsupply.com/krakenrf/krakensdr) | Board modification to share one 28.8 MHz clock, a noise source for phase calibration, MUSIC or Bartlett DoA; a different method from TDOA |
| Distributed collection from many small nodes into one database | [GammaRF](https://www.rtl-sdr.com/gammarf-distributed-radio-signal-collection-and-analysis-with-rtl-sdr-and-hackrf/) | Edge nodes already stream radios; they could also push decodes to the main box's store |
| Alerts when a known signal appears; signal fingerprint library | Spectrum loggers on DragonOS | Fingerprints from workbench captures (bandwidth, modulation, burst timing); a matcher on `sdrdsp rx --events`; notifications |
| DAB+ audio and ensemble listing | welle.io (already installed), dablin | A decoder station type; the calibration scan already finds the ensembles |
| Satellite automation | SatNOGS, SatDump, gr-satellites | Weather and [amateur satellites](amateur-satellites.md#compared-with-other-projects) are recorded and decoded by themselves ([satellite-pictures.md](satellite-pictures.md)); SatNOGS network client as an option. SatDump's [autotrack](https://github.com/SatDump/SatDump/tree/9fee0793c7d42bea2d401d330422e18c33c126fa/src-cli/legacy/autotrack) decodes during the pass and reports its state over HTTP; sdrbox records first |
