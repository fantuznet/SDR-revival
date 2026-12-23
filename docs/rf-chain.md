# RF chain and clock distribution

How each radio is wired, from antenna to USB, and how the 10 MHz GPS
reference reaches the radios that take it. Inputs, levels and limits of
each radio are in [bring-up](bringup.md#clock-reference) and the
[RF front-end guide](rf-frontend.md); the parts list is in the
[inventory](inventory.md). GitHub draws the Mermaid blocks; elsewhere paste
them into [mermaid.live](https://mermaid.live).

## Receive chains (suggested starting layout)

```mermaid
flowchart LR
    subgraph ants["Antennas"]
        adsb["1090 MHz<br/>ADS-B antenna"]
        vu1["VHF/UHF<br/>antenna 1"]
        vu2["VHF/UHF<br/>antenna 2"]
        vu3["VHF/UHF<br/>antenna 3"]
        hf["HF wire"]
        dish["Satellite dish<br/>+ LNB"]
    end
    adsb --> f1["1090 MHz<br/>band-pass"] --> rtl1["RTL-SDR Blog V3<br/>(bias-T LNA option)"]
    vu1 --> f2["FM broadcast<br/>notch"] --> rtl2["NooElec NESDR"]
    vu2 --> rtl3["RTL-SDR #3<br/>(APRS 144.800)"]
    hf --> spy["SpyVerter<br/>(+120 MHz)"] --> air["Airspy R2"]
    vu3 --> lim["Limiter /<br/>attenuator"] --> hack["HackRF One<br/>+ PortaPack"]
    dish --> conv["Home-made<br/>down-converter"] --> blade["bladeRF x115<br/>+ XB-200 / XB-300"]
    rtl1 & rtl2 & rtl3 --> hub["Powered USB 2 hub<br/>(uhubctl ports)"]
    hub --> pc["Intel i5 PC<br/>USB 3 ports"]
    air & hack & blade --> pc
```

Rules of thumb behind it:

- One radio per busy job (ADS-B, APRS) so they never wait for each other;
  the wideband radios (Airspy, HackRF, bladeRF) stay free for exploration.
- A band-pass or notch filter in front of an RTL stick does more than any
  gain setting when a broadcast transmitter is near.
- The HackRF is the radio that transmits (licensed ham bands only), so
  receive radios whose antennas are near its antenna are paused by the TX
  guard; the limiter protects the HackRF's own input when another
  transmitter is close.
- The wideband radios go on the PC's own USB 3 ports, not through the hub.

Which antenna goes on which radio is up to the
[antenna ranking](calibration.md#antenna-ranking): measure, then move.

## Clock distribution

```mermaid
flowchart TB
    gps["GPS antenna"] --> gpsdo["10 MHz GPSDO<br/>(+ 1PPS)"]
    gpsdo -->|"10 MHz"| scope{{"Check on the scope first:<br/>shape, high and low level,<br/>never below 0 V"}}
    scope --> split["Splitter or<br/>distribution amplifier"]
    split -->|"3.3 V square"| hclk["HackRF One<br/>CLKIN (SMA)"]
    split -->|"Separate branch"| buf["1.8 V logic buffer"]
    buf -->|"Scope under load before connecting"| check["Verify 0–1.8 V including transients"]
    check --> bclk["bladeRF Classic J71 tamer<br/>pin 1 signal, pin 2 ground<br/>J62 open with XB-200"]
    split -->|"Verify input level and load"| aclk["Airspy R2<br/>MCX clock input"]
    split -.->|"not tried yet"| spyclk["SpyVerter R2<br/>10 MHz on u.FL, inside"]
    gpsdo -->|"1PPS (optional)"| la["Logic analyzer<br/>timing checks"]
    rtl["RTL sticks<br/>(no clock input)"] -.->|"measured, not locked:<br/>sdrbox calibrate ppm --dab"| cal["ppm: in the<br/>stations file"]
    hclk & bclk & aclk -->|"clock: external"| bench["sdrbox bench --carrier /<br/>calibrate ppm: within 0.2 ppm"]
```

For the [bladeRF Classic](bladerf.md#add-a-gps-reference-on-j71), use a
separate, level-converted branch. A fixed pad alone cannot establish a
safe level. Keep J71 off the 3.3 V line and the shared T connections below.

A sine-wave GPSDO output of +7 to +13 dBm swings negative and must not go
straight into a 3.3 V clock input: square it up (a distribution amplifier
with CMOS outputs) or check the input's tolerance first. A splitter divides
the level (a 2-way splitter loses about 3.5 dB per output), so measure the
level at each radio's end of the cable. For compatible inputs only, without a splitter, run one
cable to the radios, join their Ts directly and put a single 50 Ω
terminator on the last one. Keep radios out of the middle of the line: it
can ring below 0 V there. An open cable can
[overshoot far beyond 3.3 V](clock-reference.md#leo-bodnar-gps-reference-clock).
The HackRF One shares CLKIN
and P22 pin 2. Check [PortaPack routing](clock-reference.md#checking-a-receiver-on-debian)
before connecting a reference. Never drive both inputs together.

## Edge nodes and TDOA

For [TDOA](tdoa.md) every node needs the same timing quality. The PC and
each Raspberry Pi node can share one GPSDO only if they are next to each
other; nodes kilometres apart need their own GPS reference, or rely on a
reference transmitter in each recording (DAB+), which is what `sdrdsp
tdoa locate` does. `sdrdsp adsb-sync` measures how well the nodes' clocks
actually agree.

```mermaid
flowchart LR
    subgraph site1["PC site"]
        g1["GPSDO"] --> r1["HackRF / bladeRF"] --> p1["PC"]
    end
    subgraph site2["Node A, km away"]
        g2["GPS module<br/>(optional)"] -.-> r2["RTL stick"] --> p2["Pi 4"]
    end
    subgraph site3["Node B, km away"]
        r3["RTL stick"] --> p3["Pi 3/4"]
    end
    p2 -->|"SoapyRemote<br/>wired Ethernet / VPN"| p1
    p3 -->|"SoapyRemote"| p1
    dab(("DAB+ site:<br/>reference in every<br/>recording")) -.-> r1 & r2 & r3
```
