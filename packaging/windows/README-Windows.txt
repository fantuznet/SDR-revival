sdrbox and sdrdsp for Windows (portable)
========================================

Unzip anywhere (a folder you own, or a USB stick). Nothing is installed and
nothing outside this folder changes. Settings, logs and recordings go to
the data\ folder next to these files.

1. Radio drivers, once per radio: run Zadig (https://zadig.akeo.ie),
   Options > List All Devices, pick the radio and install "WinUSB".
     RTL-SDR: choose "Bulk-In, Interface (Interface 0)".
     HackRF, bladeRF: as listed.
     Airspy: usually works already; use Zadig only if it is not found.
   Keep SDR# or other tools that need a different driver in mind: one
   driver per radio at a time.

2. Check the radios: double-click sdr-shell.cmd, then type
     SoapySDRUtil --find
     sdrbox devices

3. Run: double-click sdrbox-dashboard.cmd. The dashboard opens on
   http://127.0.0.1:8080 (this computer only). To try it without radios:
     sdrbox-dashboard.cmd --simulate demo
   Edit your stations in data\etc\sdrbox\stations.yaml.

What is in it
  python\   Python with GNU Radio 3.10, SoapySDR and the RTL-SDR, Airspy,
            HackRF and bladeRF drivers and tools (conda-forge)
  app\      sdrdsp, GNU Radio flowgraphs, example configs
  bin\      BusyBox (sh, dd, ...) and decoders with official Windows builds

Not in the Windows bundle: OpenWebRX+ (Linux/Docker), firmware flashing,
the kiosk, data-disk and system tuning commands, readsb and acarsdec.
docs\windows.md lists what works on Windows.

Documentation: https://github.com/fantuznet/sdr-revival/blob/main/docs/windows.md
