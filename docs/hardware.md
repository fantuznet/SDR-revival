# Hardware reference

![The five radios](images/hardware/devices.svg)

The drawings here are made for this repo (`tools/make_hardware_svg.py`), so
the repo holds no third-party photos. For real photos, the makers' pages are
below. Photos of the actual units on the bench go in
[`images/photos/`](images/photos/README.md).

For the bladeRF x40 and x115, see the [XB-200 receive and clock diagrams](bladerf.md)
and [full-duplex RX/TX wiring](bladerf.md#full-duplex-rxtx-cabling).

## The radios

| Radio | Range | ADC, rate | TX | Connectors | Maker's page (photos, manuals) |
| --- | --- | --- | --- | --- | --- |
| RTL-SDR Blog V3 | 24 MHz–1.766 GHz; 0.5–28.8 MHz direct sampling | 8-bit, 2.4 MS/s stable | no | SMA, USB-A | [RTL-SDR Blog V3 user guide](https://www.rtl-sdr.com/v3) |
| NooElec NESDR | 25 MHz–1.75 GHz | 8-bit, 2.4 MS/s stable | no | SMA or MCX (by model), USB-A | [nooelec.com](https://www.nooelec.com/store/) (pick your model) |
| Airspy R2 | 24 MHz–1.8 GHz | 12-bit, 10 or 2.5 MS/s | no | SMA, MCX 10 MHz clock input, micro-USB | [airspy.com: Airspy R2](https://airspy.com/airspy-r2/) |
| [Airspy HF+ Dual Port, Discovery](airspy-hf.md) (not in the box yet) | 9 kHz–31 MHz and 64–260 MHz | up to 18-bit after decimation, 768 kS/s | no | SMA (Dual Port: one for HF, one for VHF), micro-USB | [airspy.com: Dual Port](https://airspy.com/airspy-hf-plus/), [Discovery](https://airspy.com/airspy-hf-discovery/) |
| [RTL-SDR Blog V4](more-radios.md) (not in the box) | 500 kHz–1.766 GHz | 8-bit, 2.4 MS/s stable | no | SMA, USB-A | [RTL-SDR Blog V4](https://www.rtl-sdr.com/v4/) |
| [SDRplay RSP](sdrplay.md) (not in the box) | 1 kHz–2 GHz | 14-bit up to 6 MS/s, 10 MS/s at most | no | SMA, by model also BNC or a terminal | [sdrplay.com](https://www.sdrplay.com/) |
| SpyVerter R2 | HF up to 60 MHz, shifted up 120 MHz | passive upconverter | no | SMA in/out, bias-T powered, u.FL 10 MHz reference input inside | [airspy.com: SpyVerter R2](https://airspy.com/spyverter-r2/) |
| bladeRF x115 (bladeRF 1) | 300 MHz–3.8 GHz | 12-bit, up to 40 MS/s, full duplex | yes | RX SMA, TX SMA, USB 3 | [nuand.com](https://www.nuand.com/) and the [bladeRF wiki](https://github.com/Nuand/bladeRF/wiki) |
| XB-200 transverter | 60 kHz–300 MHz, filter banks for 50, 144, 222 MHz | board for the bladeRF | yes | expansion header, SMA | [nuand.com](https://www.nuand.com/) |
| XB-300 amplifier | PA + LNA for the bladeRF | board for the bladeRF | yes | expansion header, SMA | [nuand.com](https://www.nuand.com/) |
| HackRF One | 1 MHz–6 GHz | 8-bit, 2–20 MS/s, half duplex | yes, about −10…+15 dBm depending on band | ANT SMA, CLKIN/CLKOUT, micro-USB | [Great Scott Gadgets HackRF docs](https://hackrf.readthedocs.io/en/latest/hackrf_one.html) |
| HackRF Pro (not in the box) | 100 kHz–6 GHz | as the HackRF One in SDR box | yes | | [Great Scott Gadgets: HackRF Pro](https://hackrf.readthedocs.io/en/latest/hackrf_pro.html) |
| PortaPack + Mayhem | screen and controls on the HackRF | firmware | | | [Mayhem firmware](https://github.com/portapack-mayhem/mayhem-firmware) |

The HackRF's amplifiers break easily: [what to avoid](transmit.md#do-not-break-the-hackrf).
Below 8 MS/s its own filter is too wide for the rate, so strong stations beside the band show
up inside it: [what the tools do about it](troubleshooting.md#the-same-station-twice-on-a-hackrf).

For pictures with a free licence (for slides, a wiki), search Wikimedia
Commons, e.g. [HackRF One](https://commons.wikimedia.org/w/index.php?search=HackRF+One&title=Special:MediaSearch&type=image),
and copy the author and licence line from the file page into
[`images/CREDITS.md`](images/CREDITS.md) when you add one.

## Rest of the inventory

| Item | Count | Use in the box |
| --- | --- | --- |
| RTL-SDR sticks | 3 | ADS-B (with the ADS-B antenna), ISM, APRS; told apart by serial |
| VHF/UHF antennas | 3, different sensitivities | 2 m / 70 cm, airband, ISM, APRS ([rf-frontend.md](rf-frontend.md#antennas-and-which-radio-gets-which)) |
| ADS-B antenna | 1 | The ADS-B stick ([adsb.md](adsb.md)) |
| Satellite antenna (model to identify) | 1 | Weather satellites if it is a 137 MHz QFH or turnstile |
| Satellite dish with home-made down- and up-converters | 1 set | 10 GHz receive through an LNB, 2.4 GHz uplink ([rf-frontend.md](rf-frontend.md#satellite-dish-converters)) |
| Filters, connector adapters | assorted | Between antennas and radios; list them here with their passbands |
| 10 MHz GPS reference (GPSDO) | 1 | The clock for the HackRF and Airspy R2, the reference for every other radio ([bringup.md](bringup.md#clock-reference)) |
| Oscilloscopes | several | Clock levels before connecting, supply ripple |
| Logic analyzers | several | 1PPS and PTT timing in TX tests |

Write model names into this table as they come out of the boxes; they
decide filter and level choices.

## Which radio covers what

![Frequency coverage of the five radios](images/examples/coverage.png)

## Transmit bench

![TX bench: radio, band-pass filter, attenuator, dummy load](images/hardware/tx-bench.svg)

Both TX-capable radios put out strong harmonics, so the band-pass filter stays
in line even once an antenna replaces the dummy load. Filters, input limits,
the TX guard and the rest of the RF side: [rf-frontend.md](rf-frontend.md). `sdrdsp tx-test` and the
TX flowgraphs refuse any frequency outside `config/tx-bands.toml` (see
[gnuradio/README.md](../gnuradio/README.md#transmit-tests-licensed-amateurs-only)).

## USB layout

```mermaid
flowchart TB
    subgraph PC["Intel i5 PC (rear panel)"]
        c1["USB 3 controller A"]
        c2["USB 3 controller B<br/>(PCIe card if --together fails)"]
        hub["Powered USB 2 hub"]
    end
    c1 --- blade["bladeRF x115<br/>USB 3, own port"]
    c1 --- hack["HackRF One<br/>own port, 20 MS/s"]
    c2 --- air["Airspy R2<br/>own port, 10 MS/s"]
    c2 --- hub
    hub --- rtl1["RTL-SDR Blog V3<br/>ADS-B"]
    hub --- rtl2["NESDR"]
    hub --- rtl3["third RTL stick"]
```

`lsusb -t` shows which controller each radio landed on;
`./scripts/02-check-devices.sh all --together` checks that they can all
stream at once.

### Two Airspys on one computer

An Airspy R2 at 10 MS/s sends 40 MB/s, which fills a USB 2 link. Two of them
need two links:

- **On a computer with USB 3 (xHCI)** each port of the computer has a link of
  its own, and everything behind one hub shares the port the hub is on. Plug
  each Airspy straight into the computer. Mice, clocks and RTL sticks can
  share a hub.
- **On a computer with USB 2 only (EHCI)** all ports of a controller share one
  link. Use another controller or the lower rate.
- **Behind one hub** two Airspys fit at 2.5 MS/s (`rate: 2.5M`, 20 MB/s
  together), not at 10 MS/s.

`sdrbox board` reads which radios share a link and adds up what their stations
may stream. The periodic health check warns about the same. This is arithmetic
from the USB tree, and a few add-in cards have fewer links than ports. Measure
with both plugged in:

```bash
sdrbox board
sdrbox bench --together
./scripts/02-check-devices.sh airspy --together   # each Airspy by its serial
```

`options: {bitpack: true}` on the device makes an Airspy send its 12-bit
samples without the empty bits: 30 instead of 40 MB/s at 10 MS/s, for a little
more CPU. That makes room for an RTL stick on the same link, not for a second
Airspy at 10 MS/s. It reaches OpenWebRX+, `sdrdsp` and `airspy_adsb`.
AIS-catcher opens the Airspy itself and does not use it.

`sdrbox setup` finds both and matches each by its serial number, so they keep
their names on any port:

```yaml
devices:
  airspy:   {match: {driver: airspy, serial: a74068c82f531693}}
  airspy-2: {match: {driver: airspy, serial: b7f3b2c9a1d0e8f6}}
stations:
  vhf:   {device: airspy, run: openwebrx, profiles: [all]}
  vhf-2: {device: airspy-2, run: openwebrx, profiles: [all], rate: 2.5M}
```

Each has its own stations, gain settings and `ppm:`. With a 10 MHz reference,
give each its own cable from the clock before it gets power
([clock-reference.md](clock-reference.md)): an LBE-1418 has two outputs.
Two ship stations share one ship map address, see
[`map_port`](ais-acars.md#ais-keys).

Two Airspys were only tried with simulated radios so far
([field tests](field-tests.md)).
