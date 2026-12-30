# Bias tee (antenna port power)

A bias tee puts a few volts of DC on the radio's antenna socket, up the coax,
to power an LNA on the mast, an active antenna (GPS, active loop or whip) or
a converter such as the SpyVerter. The default request is **off**. A radio,
station or explicit capture setting can request power. The OpenWebRX+
SpyVerter profile can also request it on HF. Treat an unmeasured port as
potentially powered, even after a job has ended.

> **Never switch it on with a DC-shorted antenna** connected straight to the
> radio: many loops, folded dipoles and ADS-B ground planes, some filters and
> splitters are a short at DC. The bias tee then drives current into a short;
> the radios have little or no protection (the RTL-SDR Blog V3 page warns that
> days of short can damage its regulator). Some gear behind the socket (a
> signal generator, another radio's output, a DC-coupled attenuator) does not
> want DC either. Use it only when the device at the other end takes power.

## Which radio can

Checked against the vendors' documentation and the driver source, for the
radios in this box (older revisions included):

| Radio | Bias tee | Voltage | Current | Notes |
| --- | --- | --- | --- | --- |
| Airspy R2 (and Mini) | **yes**, software switched | 4.5 V | Check the receiver specification before connecting a load | Powers the SpyVerter R2, which passes VHF straight through only when unpowered |
| HackRF One, every revision | **yes**, "antenna port power" | 3.0-3.3 V | 50 mA max | Works in HackRF mode with a PortaPack/Mayhem too. 3.3 V is too little for some 5 V LNAs |
| RTL-SDR Blog V3 and V4 | **yes**, software switched | 4.5 V | 180 mA | Also "always on" from the EEPROM (`sdrbox rtl-eeprom bias`), Blog driver only |
| NooElec NESDR / NESDR SMArt | **no** | | | Only NooElec's SMArTee models have one, 4.5 V always on, not switchable |
| Generic RTL2832U sticks | **no** | | | |
| [SDRplay RSP](sdrplay.md#bias-tee), models after the RSP1 | **yes**, software switched | 4.7 V | 100 mA | On one socket only where there are several, antenna B of an RSPdx-R2 |
| bladeRF x40 / x115 (bladeRF 1) | **no** | | | libbladeRF refuses `bladerf_set_bias_tee` on anything but a bladeRF 2.0. Use an external bias tee or a powered splitter |
| bladeRF 2.0 micro (xA4, xA9) | **yes** (RX and TX ports) | | | Nuand's BT-100 / BT-200 amplifiers run from it |

Sources: [Airspy R2](https://airspy.com/airspy-r2/) ("4.5v software switched
Bias-Tee"), [FlightAware forum on the Airspy's current](https://discussions.flightaware.com/t/airspy-and-bias-tee/51220),
[HackRF One](https://hackrf.readthedocs.io/en/latest/hackrf_one.html) ("antenna
port power, max 50 mA at 3.0 to 3.3 V"), [RTL-SDR Blog V3 guide](https://www.rtl-sdr.com/v3)
(4.5 V, 180 mA), [RTL-SDR Blog V4 datasheet](https://www.rtl-sdr.com/wp-content/uploads/2024/12/RTLSDR_V4_Datasheet_V_1_0.pdf),
[SDRplay RSP1B](https://sdrplay.com/wp-content/uploads/2026/06/RSP1B_Datasheet.pdf) and
[RSPdx-R2 datasheets](https://sdr-kits.net/documents/RSpdx-R2_Datasheet.pdf) (4.7 V, 100 mA),
[NooElec NESDR SMArt series](https://support.nooelec.com/hc/en-us/articles/360005807694-NESDR-SMArt-Series),
[NooElec NESDR SMArTee](https://www.nooelec.com/store/sdr/nesdr-smartee.html) (4.5 V, 250 mA, always on),
libbladeRF `bladerf_set_bias_tee` (bladeRF2.h, `CHECK_BOARD_IS_BLADERF2` in
`board/bladerf2/bladerf2.c`), [bladeRF 2.0 micro accessories](https://www.nuand.com/?p=9599).

`sdrbox bias-tee info` prints the same table; the dashboard's **About this
radio** shows it per radio with the setting in use.

### The converter boards

- **SpyVerter R2** (Airspy): powered by the Airspy's bias tee. With
  `upconverter: spyverter` on the Airspy and no `bias_tee:` anywhere, the
  OpenWebRX+ bridge powers it on the HF bands and leaves it unpowered on VHF,
  so VHF goes straight through ([openwebrx-devices.md](openwebrx-devices.md)).
  Other jobs on that radio need `bias_tee: true` on the station that listens
  on HF.
- **XB-200 / XB-300** (bladeRF): powered from the bladeRF's expansion header,
  not from a bias tee. The XB-300's LNA is switched by its own commands.
- **Upconverters with their own supply** (Ham It Up and similar): USB or
  barrel powered, no bias tee needed; keep it off.
- **Dish LNBs** need 13/18 V and more current than any of these radios give:
  an external LNB supply with a DC block towards the radio
  ([rf-frontend.md](rf-frontend.md)).

## Switching it on

On the radio, for every job on it (an LNA on the mast that is always there):

```yaml
devices:
  rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}, bias_tee: true}
  airspy:   {match: {driver: airspy}, bias_tee: true}
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M}
  wide: {device: airspy, run: openwebrx, profiles: [ham]}
```

On one station only (an antenna that is swapped, or a test):

```yaml
devices:
  hackrf: {match: {driver: hackrf}}
stations:
  ais: {device: hackrf, run: decoder, decoder: ais-catcher, freq: 162M, bias_tee: true}
```

A station's `bias_tee:` wins over its radio's. Setting `bias_tee: false` on
one station requests power off even if the radio says true.
In the dashboard's station editor the **Bias tee** field does the same (as
the radio says / on / off); a station with it on shows a **bias tee** tag on
the Overview.

The old spellings in a radio's `options:` (`biastee: true`, `bias_tx: true`,
`biastee_rx: true`) still work: sdrbox reads them as the radio's `bias_tee:`
and passes the right SoapySDR key for the driver. They used to reach only
sdrdsp jobs; decoders and OpenWebRX+ ignored them.

[GPS](gps.md#the-antenna) snapshots inherit the radio setting.
`gps: {bias_tee: [radio]}` requests power for additional radios. Explicit
`false` on the radio or GPS setting wins. A GPS request alone cannot
identify a switchable RTL stick. The controller checks for USB
manufacturer `RTLSDRBlog` with product `Blog V3` or `Blog V4`, or an
explicit radio-level declaration. Labels and serials alone cannot confirm
the model. For an older
Blog stick with generic USB strings, verify its model and serial before
declaring `bias_tee: true` on the radio. That declaration applies to all
jobs using its default. Check the power hint before swapping an antenna.
The GPS result and its JSONL log retain warnings for automatic captures
as well as manual ones.

By hand, on a radio no station is using:

```sh
sdrbox bias-tee status          # each radio: has one, its setting, stations that use it
sdrbox bias-tee set airspy on   # only with a verified DC-safe load or test fixture
sdrbox bias-tee set airspy off
```

## Checking antenna power

**System → Bias tee** and `sdrbox bias-tee status` show configuration.
[SoapyAirspy](https://github.com/pothosware/SoapyAirspy/blob/master/Settings.cpp)
and [SoapyHackRF](https://github.com/pothosware/SoapyHackRF/blob/master/HackRF_Settings.cpp)
can return the requested boolean even if their native USB call failed.
A matching driver setting only confirms the software state. No voltage
sensor is queried. Antenna power and the 10 MHz reference are independent.

For a bench check, stop every job using that receiver. Disconnect the
antenna and converter with the radio powered down. Fit an insulated
bias-tee test adapter rated for the receiver and a high-impedance DC
voltmeter. With the radio powered, request off, then on and off again.
Check the actual voltage each time before reconnecting any accessories.
Never short the centre pin or use a meter's current range across the port.
Check the receiver manufacturer's limits before testing under load.

Measured that way on one box, without a load, on 2026-12-26: 3.25 V on a HackRF
One and 4.58 V on an Airspy R2 when on, 0 V when off. A program started with it
off also took away the power that the one before had left on. The RTL-SDR
Blog sticks, OpenWebRX+ and a hand-over between two stations are still to do
([#124](https://github.com/fantuznet/SDR-revival/issues/124)).

## What sdrbox does with it

A program can leave the antenna port powered after closing a radio.
Another program can switch it off when opening it. The station launch
hook and manual switch use SoapySDR on a receiver with a reported serial.
For Airspy and HackRF they check the opened serial and advertised control
when those APIs are available. They reject a contradictory driver reply
in either direction. A missing Python binding or unconfirmed on request
on these radios prevents the launch. If the hook cannot open a receiver
to request off, it warns and still allows the receiving program to start.
A manual switch with no readable reply returns an error. Even a failed
command may have changed the port. Check before handling the coax.

| Path | How the setting reaches the radio |
| --- | --- |
| Single-radio stations (decoders, sdrdsp, recordings) | Set on or off just before the program starts, on Airspy and HackRF always, on an RTL stick when it is a Blog stick or the file mentions a bias tee for it; left alone on generic sticks and on the bladeRF unless asked |
| readsb (RTL, HackRF), airspy_adsb, AIS-catcher, acarsdec | Their own flag as well: `--enable-biastee`, `-b`, `BIASTEE on`, `-B 1` |
| sdrdsp jobs and decoders fed by sdrdsp (Dire Wolf, multimon-ng, AIS/ACARS slices) | `--setting biastee=true` (Airspy, RTL), `bias_tx=true` (HackRF), `biastee_rx=true` (bladeRF 2.0) |
| Recordings (`record-iq.sh`) | `airspy_rx -b`, `hackrf_transfer -p`; refused on a bladeRF x115 |
| OpenWebRX+ | Its own `bias_tee` field on the device (written as false on Airspy and HackRF when off), per band with a SpyVerter; refused on a bladeRF (OpenWebRX+ has no switch for it). For a radio on another computer only an Airspy can be switched, once when it is opened; sdrbox warns about the others |
| Gain auto-tuning, spectrum view, survey, bench | Use the radio's `bias_tee:` and request off by default on Airspy and HackRF. The gain store keeps settings measured with the LNA powered apart (`biastee` path) |
| [Calibration](calibration.md) | Radio default, with `--bias-tee` or `--no-bias-tee` for single-radio ppm and noise runs. The Calibration panel (Spectrum & RF) requires `--allow-edit` to switch on a normally unpowered port. DC power may persist after capture |
| bladeRF ADS-B (`bladeRF_adsb`) | Refused: it loads its own FPGA image, and the x115 has none |
| sdrdsp `multi` (receivers.toml) | The radio's (or station's) setting reaches each matching receiver by driver, serial and remote address; a radio with no setting is switched off unless receivers.toml sets it |
| GPS snapshot | Inherit radio power and check the GPS settings. An explicit off wins |
| TX console | Never: the bias tee stays out of transmit jobs |

## Several receivers in one job

For a managed `sdrdsp multi` station, use a serial in `receivers.toml`,
for example `device = "airspy:serial=YOUR_SERIAL"`. Include the exact
`,remote=tcp://pi:55132` suffix for a receiver on that node. The station
override applies only to its selected radio. Other matched receivers
inherit their own explicit radio settings. This does not reserve additional
radios. Keep them free of other jobs.

The controller passes up to 64 settings via
`--receiver-bias DEVICE on|off|default|unresolved`, each selector at most
256 bytes.
`on` and `off` are a `bias_tee:` from the stations file. When there is one
for a driver, every enabled receiver of that driver needs a serial and may
optionally specify a remote address. Only hexadecimal Airspy and HackRF
serials ignore letter case. RTL serials are programmable and must match
exactly, even if they look hexadecimal. All other serials and the remote
address also require an exact match. Leading zeros always count.
Numeric `buflen`, `bufflen`, `buffers` and `asyncBuffs` tuning options
can accompany the serial. Conflicting TOML power settings, duplicate
identities and ambiguous explicit selectors stop the flowgraph before any
source opens.

A primary radio with an explicit power choice needs a reported serial.
If a secondary radio has an explicit choice and lacks a reliable serial,
the controller sends an `unresolved` rule for its driver and node. This
refuses the job only when an enabled receiver could be that radio. For
example, a serial-less HackRF on a remote node need not interrupt a local
Airspy job. Give each receiver a distinct reported serial before using
another HackRF on that node.

`default` goes to a radio with no `bias_tee:` that sdrbox would switch off
before a single-radio job (Airspy, HackRF, an RTL-SDR Blog stick, or an RTL
stick one of whose stations asks for it; never a generic stick or a
bladeRF). That receiver gets the bias tee off unless its own TOML
`settings` choose, so a port left powered by the previous job is not
handed on. A receiver that `default` cannot match by serial is left as
the TOML says, and so is any receiver without a matching radio. Explicit
settings come first under the limit. Standalone `sdrdsp multi` without
these flags keeps its existing behaviour.

## How other projects expose it

- **OpenWebRX+**: a `bias_tee` checkbox per device and per profile (rtl_sdr,
  rtl_sdr_soapy, airspy, hackrf, sdrplay; none for the bladeRF). sdrbox writes
  those fields.
- **SDR++ / SDR#**: a checkbox per source, applied while that source is open.
- **readsb / dump1090-fa / AIS-catcher / acarsdec**: a start flag per program.
- **SoapySDR**: a setting whose name each module chooses (`biastee`,
  `bias_tx`, `biastee_rx`): the reason sdrbox has one word, `bias_tee`, and
  spells it per driver.
- **rtl_biast / rtl_eeprom -b** (RTL-SDR Blog): switch it now, or always on
  from the EEPROM.

sdrbox follows the same idea with one setting per radio and per station, and
adds the one thing none of them does: an explicit off before the next job,
since the state survives the program that set it.
