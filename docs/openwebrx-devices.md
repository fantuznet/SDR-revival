# OpenWebRX+ device setup

Add each SDR in the web UI (Settings > SDR devices and profiles). Always select
a device by serial number, not by index, so a reboot or a re-plug never swaps them.
Get the serials from `./scripts/02-check-devices.sh all`.

| Device | Type in OpenWebRX+ | Device string | First profiles | Notes |
| --- | --- | --- | --- | --- |
| RTL-SDR Blog V3 | RTL-SDR | serial of the V3 | ADS-B 1090 MHz, 2.4 MS/s | Turn on bias tee only for an active antenna |
| NooElec NESDR | RTL-SDR | serial of the NESDR | Airband 118-137 MHz or marine VHF 156-162 MHz | |
| Airspy R2 + SpyVerter | Airspy | `serial=0x...` | HF: 40 m, 20 m; set a 120 MHz frequency offset and bias tee ON | Without SpyVerter: 2 m and 70 cm, no offset |
| bladeRF x115 + XB-200 | SoapySDR, driver `bladerf` | `driver=bladerf,serial=...,xb200=auto` | 6 m, 2 m, 1.25 m | The XB-200 shifts these bands; keep `xb200=auto` so libbladeRF picks the filter |
| HackRF + PortaPack | (leave out by default) | `driver=hackrf,serial=...` | | Kept free for SDR++ and TX; PortaPack must be in HackRF mode |

Only one program can hold a device. Disable a device in OpenWebRX+ (or
`docker stop openwebrx`) before using it in SDR++, SatDump or GNU Radio.
