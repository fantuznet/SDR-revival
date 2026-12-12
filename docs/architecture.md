# sdrbox: unified multi-receiver control (proposal)

Status: proposal, waiting for review. Nothing below is built yet.

## Goal

One Linux box (Debian 13 or Ubuntu 26.04) with five SDRs plugged in. Each
receiver is given a job ("ADS-B on 1090 MHz", "2 m APRS", "HF waterfall in
OpenWebRX+", "free for SDR++/TX"), and one web page shows and changes who
does what, whether each device is healthy, and what has been decoded or
recorded.

## Principle: orchestrate, don't reinvent

Good receivers and decoders already exist. sdrbox does not do DSP itself. It
decides which program gets which device, starts and supervises that program,
watches health, and shows it all on one page.

| Need | Existing software sdrbox drives |
| --- | --- |
| Listening, waterfall, many demodulators in a browser | OpenWebRX+ (Docker) |
| ADS-B | readsb / dump1090-fa |
| ISM sensors 433/868 MHz | rtl_433 |
| APRS, packet | Direwolf (fed by rtl_fm or a Soapy pipe) |
| Pagers, misc | multimon-ng |
| Satellites | SatDump |
| Raw capture | `scripts/record-iq.sh` (SigMF) |
| Exploration, TX | SDR++, GNU Radio, PortaPack (device marked "free") |
| Device access | SoapySDR (one API for all four device families) |

## Pieces

```mermaid
flowchart LR
  subgraph USB
    RTL1[RTL-SDR V3]
    RTL2[NESDR]
    AIR[Airspy R2]
    BLD[bladeRF x115]
    HRF[HackRF]
  end
  INV[Inventory<br/>SoapySDR enumerate<br/>by serial] --> MGR
  CFG[stations.yaml<br/>device to job] --> MGR
  MGR[sdrbox daemon<br/>leases + supervisor] -->|start/stop| JOBS
  subgraph JOBS[Jobs]
    OWRX[OpenWebRX+<br/>generated device config]
    DEC[Decoders<br/>readsb, rtl_433, direwolf]
    REC[IQ recorder]
  end
  MGR --> HLT[Health probes<br/>presence, sample test, USB bus]
  MGR --> API[REST + WebSocket API]
  API --> UI[Dashboard<br/>port 8080]
  UI -. link .-> OWRX
```

1. **Inventory.** Lists devices through SoapySDR, keyed by serial number,
   so a re-plug never swaps two RTL sticks. A built-in simulated driver
   gives fake devices for tests and for running on a laptop.
2. **Stations file** (`/etc/sdrbox/stations.yaml`). One entry per job:
   which device (by serial), centre frequency, sample rate, gain, and what
   runs (`openwebrx`, `decoder`, `recorder`, `free`).
3. **Lease manager.** One device, one owner. Moving a device from
   OpenWebRX+ to a decoder releases it from the first before starting the
   second. Marking a device `free` stops everything on it so SDR++ or a
   TX flowgraph can take it.
4. **Supervisor.** Runs each job as a child process (or a container for
   OpenWebRX+), restarts it with backoff if it dies, keeps its log tail.
5. **OpenWebRX+ bridge.** Writes the `sdrs` section of OpenWebRX+'s
   settings for the devices assigned to it, then restarts the container.
   OpenWebRX+ keeps doing the listening UI.
6. **Health.** Every few minutes: is the device on the bus, which USB
   controller it is on, and for idle devices a short sample read that
   checks for dropped samples. Results also go to the existing
   `/var/log/sdr-box/health.log`.
7. **API and dashboard.** FastAPI (Python). One page: a card per device
   with its job, status, health and a band dropdown; a decoded-messages
   feed; recordings list; link to OpenWebRX+.
8. **CLI.** `sdrbox status`, `sdrbox assign <serial> <station>`,
   `sdrbox free <serial>`, for SSH use.

## Example stations.yaml

```yaml
devices:
  rtl-v3:   {match: {driver: rtlsdr, serial: "00000001"}}
  nesdr:    {match: {driver: rtlsdr, serial: "00000002"}}
  airspy:   {match: {driver: airspy}}
  bladerf:  {match: {driver: bladerf}, options: {xb200: auto}}
  hackrf:   {match: {driver: hackrf}}

stations:
  adsb:     {device: rtl-v3,  run: decoder, decoder: readsb, freq: 1090M, rate: 2.4M}
  ism:      {device: nesdr,   run: decoder, decoder: rtl_433, freq: 433.92M}
  hf:       {device: airspy,  run: openwebrx, profiles: [40m, 20m], offset: 120M}
  vhf-uhf:  {device: bladerf, run: openwebrx, profiles: [2m, 70cm]}
  explore:  {device: hackrf,  run: free}
```

## Delivery in steps

| Step | What you get | Tested how |
| --- | --- | --- |
| 1 | Package skeleton, inventory, simulated devices, stations file, lease manager, CLI `status` | pytest with simulated devices |
| 2 | Supervisor for decoder and recorder jobs; health probes | pytest with fake job commands |
| 3 | REST API and dashboard | API tests; screenshot with simulated devices |
| 4 | OpenWebRX+ bridge | config-generation tests; on real box later |
| 5 | Packaging: systemd unit, installer step for Debian and Ubuntu | CI on both distros in containers |
| Later | Scheduled jobs (satellite passes), decoded-message store, GNU Radio examples | |

## Not in scope

- sdrbox never transmits. TX stays manual (SDR++, GNU Radio, PortaPack) on
  a device marked `free`.
- No DSP inside sdrbox.
