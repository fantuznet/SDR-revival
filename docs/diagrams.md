# Diagrams

How the box fits together, from antennas to what you see and hear. GitHub
draws the Mermaid blocks below; elsewhere, paste them into
[mermaid.live](https://mermaid.live).

## 1. The whole box

```mermaid
flowchart LR
    subgraph ANT["Antennas"]
        a1["1090 MHz<br/>collinear"]
        a2["VHF air / marine"]
        a3["HF wire<br/>or 2 m / 70 cm"]
        a4["6 m / 2 m<br/>(TX via filter)"]
        a5["wideband<br/>discone"]
    end
    subgraph RADIOS["Radios"]
        r1["RTL-SDR Blog V3"]
        r2["NooElec NESDR"]
        r3["Airspy R2<br/>+ SpyVerter"]
        r4["bladeRF x115<br/>+ XB-200"]
        r5["HackRF One<br/>+ PortaPack"]
    end
    subgraph HOST["Intel i5 PC: Debian 13 or Ubuntu 26.04"]
        usb["USB 3 controllers<br/>(rear ports, PCIe card if needed)"]
        soapy["SoapySDR + drivers"]
        owrx["OpenWebRX+<br/>(Docker)"]
        gr["GNU Radio 3.10<br/>sdrdsp, .grc flowgraphs"]
        dec["Decoders<br/>dump1090, rtl_433, Direwolf, SatDump…"]
        data[("/srv/sdr<br/>iq · decoded · audio")]
    end
    a1 --- r1
    a2 --- r2
    a3 --- r3
    a4 --- r4
    a5 --- r5
    r1 & r2 & r3 & r4 & r5 --> usb --> soapy
    soapy --> owrx
    soapy --> gr
    gr -- "UDP audio" --> dec
    gr -- "SigMF" --> data
    dec --> data
    owrx -- "http :8073" --> web["Browser"]
    gr -- "audio / UDP" --> spk["Speakers, other apps"]
```

A radio is used by one program at a time. OpenWebRX+ owns the devices it is
configured for; stop it (`docker compose stop`) before pointing `sdrdsp` or a
flowgraph at the same radio.

## 2. Software layers

```mermaid
flowchart TB
    subgraph apps["What you run"]
        direction LR
        A1["OpenWebRX+"]
        A2["SDR++ · Gqrx"]
        A3["GNU Radio Companion<br/>gnuradio/flowgraphs/*.grc"]
        A4["python3 -m sdrdsp<br/>rx · multi · record · tx-test"]
    end
    subgraph gr["GNU Radio 3.10"]
        G1["gr-soapy blocks<br/>(soapy.source / soapy.sink)"]
        G2["sdrdsp.chains<br/>Channelizer · Demodulator · Receiver"]
    end
    subgraph soapy["SoapySDR 0.8"]
        S1["rtlsdr"]
        S2["airspy"]
        S3["hackrf"]
        S4["bladerf"]
    end
    subgraph drv["Vendor libraries (Debian/Ubuntu packages)"]
        D1["librtlsdr"]
        D2["libairspy"]
        D3["libhackrf"]
        D4["libbladeRF<br/>+ FPGA hostedx115.rbf"]
    end
    A3 --> G1
    A4 --> G2 --> G1
    A1 --> soapy
    A2 --> soapy
    G1 --> soapy
    S1 --> D1
    S2 --> D2
    S3 --> D3
    S4 --> D4
```

## 3. One receive channel (`sdrdsp rx`, and the RX flowgraphs)

```mermaid
flowchart LR
    src["Radio or SigMF file<br/>complex IQ, 2–20 MS/s"]
    subgraph CH["Channelizer"]
        x["Frequency-xlating FIR<br/>shift channel to 0 Hz<br/>÷ integer"]
        d2["more ÷ stages<br/>if needed"]
        rs["Rational resampler<br/>exact 48 k / 240 k"]
        lp["Channel filter<br/>12.5 k / 8.33 k / 200 k"]
    end
    subgraph DM["Demodulator"]
        sq["Power squelch"]
        dem{"mode"}
        nb["NBFM<br/>2.5 kHz dev"]
        wb["WBFM<br/>broadcast"]
        am["AGC → AM<br/>→ DC block"]
    end
    out["48 kHz audio<br/>sound card · WAV · UDP"]
    lvl["Level probe<br/>(dBFS meter)"]
    src --> x --> d2 --> rs --> lp --> sq --> dem
    dem --> nb --> out
    dem --> wb --> out
    dem --> am --> out
    lp --> lvl
```

What that does to a real signal, stage by stage (synthetic 1 kHz tone, from
`tools/make_doc_images.py`):

![Spectrum at each stage](images/examples/rx_chain_stages.png)

## 4. Many channels from few radios (`sdrdsp multi`)

```mermaid
flowchart LR
    cfg[/"receivers.toml"/]
    subgraph FG["One GNU Radio flowgraph"]
        air["Airspy @ 145.0 MHz<br/>2.5 MS/s"]
        rtl["NESDR @ 125.0 MHz<br/>2.4 MS/s"]
        c1["Receiver nbfm<br/>145.500"]
        c2["Receiver nbfm<br/>144.800 APRS"]
        c3["Receiver nbfm<br/>repeater"]
        c4["Receiver am<br/>124.800"]
    end
    cfg -.-> FG
    air --> c1 --> u1["udp :7355"]
    air --> c2 --> u2["udp :7356 → Direwolf"]
    air --> c3 --> u3["udp :7357"]
    rtl --> c4 --> u4["udp :7360"]
```

![Three channels inside one Airspy stream](images/examples/waterfall_2m_synthetic.png)

## 5. How the DSP tools fit under the controller

Two Python packages, one job each:

- **`sdrbox`** (in `sdrbox/`): the controller. It owns `stations.yaml`, gives
  each radio a job (decoder, OpenWebRX+ band, recorder, or `free`), restarts
  jobs that die, runs health checks and serves the dashboard on :8080. It does
  no signal processing and never transmits.
- **`sdrdsp`** (in `sdrdsp/`, this page): the signal processing. GNU Radio
  receive chains, multi-channel listening, SigMF slices, the guarded TX test.

A station set to `run: free` leaves its radio to an operator-run `sdrdsp`
command or flowgraph. A station set to `run: sdrdsp` has the controller start
and supervise `rx`, `record`, `multi`, the signal hunter or a live experiment (`invent live`); its JSON signal and
decode events enter the same feed as decoder jobs.

```mermaid
flowchart LR
    ui["sdrbox dashboard<br/>:8080"]
    ctl["sdrbox serve<br/>stations.yaml · leases · health"]
    subgraph jobs["Jobs on the radios"]
        dec["decoders<br/>readsb · rtl_433 · Direwolf"]
        owrx["OpenWebRX+"]
        rec["recorder<br/>record-iq.sh"]
        free["free"]
        multi["sdrdsp multi<br/>(receivers.toml)"]
    end
    ui --> ctl
    ctl --> dec
    ctl --> owrx
    ctl --> rec
    ctl --> free
    free -. "operator runs" .-> multi
    ctl -->|"run: sdrdsp"| multi
    multi -->|"events and job status"| ui
```

The controller's design and the command restrictions on supervised `sdrdsp`
jobs are in [architecture.md](architecture.md#sdrdsp-jobs).

## 6. A transmit test, step by step

```mermaid
sequenceDiagram
    actor Op as Operator (HB9 licence)
    participant G as Band guard
    participant T as sdrdsp tx-test
    participant R as HackRF / bladeRF
    participant L as Filter → attenuator → dummy load
    Op->>T: tx-test hackrf 432.5M nbfm --callsign … --dummy-load
    T->>G: signal 432.5 MHz ± 7 kHz, LO 432.4 MHz
    alt outside config/tx-bands.toml
        G-->>T: TxNotAllowed
        T-->>Op: refused (radio never opened)
    else inside one band
        G-->>T: 70 cm
        T->>R: open, tune LO, lowest gain
        R->>L: Morse ID (VVV DE call)
        R->>L: carrier or 1 kHz tone, N seconds
        R->>L: Morse ID (DE call K)
        T->>R: stop, close
    end
```

The bench this assumes is drawn in [hardware.md](hardware.md#transmit-bench).

## 7. Recordings, from capture to archive

```mermaid
flowchart LR
    rec["sdrdsp record<br/>sdr-record (scripts)<br/>record_sigmf.grc"] --> iq[("/srv/sdr/iq/date/<br/>.sigmf-data + .sigmf-meta")]
    iq -- "after 14 days" --> del["deleted by tmpfiles"]
    iq -- "move keepers" --> proj[("/srv/sdr/projects<br/>never cleaned")]
    iq --> tools["Inspectrum · SatDump · SDR++<br/>sdrdsp rx file:…"]
    proj --> tools
```
