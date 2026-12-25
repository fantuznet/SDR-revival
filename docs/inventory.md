# Inventory and bill of materials

What the box is built from, one row per physical item, so each can be
traced through bring-up and calibration. The radios' specifications are in
[hardware](hardware.md); how they are wired in [RF chain](rf-chain.md).
Fill in the blanks as items are unpacked; put photos in
[images/photos](images/photos/README.md) and link them in the last column.
The status is a qualification state, not merely whether software support
exists; definitions and the record template are in
[support-levels.md](support-levels.md). Redact full serials from public reports
when they are not needed.

## Radios

| Item | Serial (`sdrbox devices`) | Revision | Firmware / gateware | Clock | Stations file name | Status | Photo |
| --- | --- | --- | --- | --- | --- | --- | --- |
| RTL-SDR Blog V3 | | V3 | (none) | TCXO, measured | | initial Debian evidence; full record pending | |
| NooElec NESDR | | (model on the label) | (none) | crystal, measured | | qualification pending | |
| RTL-SDR #3 | | | (none) | measured | | qualification pending | |
| Airspy R2 | | R2 | (`airspy_info`) | 10 MHz MCX input, used with the GPSDO | | initial Debian evidence; full record pending | |
| SpyVerter R2 | (none) | R2 | (none) | own oscillator; 10 MHz u.FL input inside, not tried | | qualification pending | |
| bladeRF x115 | | bladeRF 1 | (`bladeRF-cli -e version`) | VCTCXO, tamer | | initial Debian evidence; full record pending | |
| XB-200 | (none) | | (none) | | | qualification pending | |
| XB-300 | (none) | | (none) | | | qualification pending | |
| HackRF One + PortaPack | | r1–r8 (`hackrf_info`) | Mayhem (version) | CLKIN 10 MHz, used with the GPSDO | | initial Debian evidence; full record pending | |

The initial Debian entries summarize the observations in issues
[#8](https://github.com/fantuznet/SDR-revival/issues/8) (host),
[#10](https://github.com/fantuznet/SDR-revival/issues/10) (Airspy) and
[#12](https://github.com/fantuznet/SDR-revival/issues/12) (HackRF); they remain
partial until the device-specific fields and bring-up checks are recorded.

The serial is how sdrbox tells radios apart: set each RTL stick's own with
`sdrbox rtl-serial` before putting it in the stations file.

## Clocks, antennas and front ends

| Item | Count | Details to record | Where it is used | Photo |
| --- | --- | --- | --- | --- |
| 10 MHz GPSDO | 1 | Model, output shape and level (scope), 1PPS output | Clock for HackRF, bladeRF, Airspy; reference for the rest | |
| GPS antenna for the GPSDO | 1 | Cable length, sky view | GPSDO | |
| VHF/UHF antennas | 3 | Type, band, where mounted, feed line | See [antenna ranking](calibration.md#antenna-ranking) | |
| ADS-B antenna | 1 | Type, feed line, filter or LNA | ADS-B stick | |
| Satellite antenna | 1 | Model to identify (137 MHz QFH or turnstile?) | Weather satellites | |
| Satellite dish + home-made converters | 1 set | LO frequencies (measure them against the GPSDO) | bladeRF | |
| Filters | assorted | Passband or notch, insertion loss | In front of RTL sticks near broadcast sites | |
| Attenuators, adapters, splitters | assorted | Value, connector | Clock distribution, TX bench | |
| Oscilloscopes | several | Bandwidth | Clock levels before connecting | |
| Logic analyzers | several | Channels, rate | 1PPS, PTT timing | |
| Raspberry Pi 3 / 4 | | RAM, SD card, power supply | Edge nodes ([Raspberry Pi](raspberry-pi.md)) | |

## Still to get (for TDOA and calibration)

Nothing here is needed for the box itself; each line says what it enables.

| Item | Why | Notes |
| --- | --- | --- |
| 10 MHz distribution amplifier or 4-way splitter | One GPSDO feeding three radios at the right level | CMOS outputs suit the 3.3 V clock inputs; a passive splitter loses about 6 dB on 4 ways |
| SMA attenuators (10 dB, 20 dB) | TX bench | |
| 1.8 V logic buffer | [bladeRF J71 GPS reference](bladerf.md#add-a-gps-reference-on-j71), verify levels under load | |
| GPS modules with PPS for remote Pi nodes | Better timing at [TDOA](tdoa.md) nodes far from the GPSDO | Optional: the DAB+ reference corrects start offsets without them |
| Band III (174–240 MHz) antenna, or use a VHF one | [DAB+ clock measurement](calibration.md#clock-error-ppm) | Any VHF antenna that hears DAB+ will do |
| Short, labelled coax jumpers | Same cable length to each clock input | Labels with the radio's stations-file name |
| Powered USB 2 hub that uhubctl can switch | Power-cycling hung RTL sticks | [bring-up](bringup.md) |
