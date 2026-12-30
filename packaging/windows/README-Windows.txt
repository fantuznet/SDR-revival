sdrbox and sdrdsp for Windows, without installing
=================================================

Unzip anywhere (a folder you own, or a USB stick). Nothing outside this folder
changes, except the USB driver of a radio when you ask for it in step 1.
Settings, logs and recordings go to the data\ folder next to these files.
There is also a setup program with Start menu entries and updates:
https://github.com/fantuznet/sdr-revival/releases/latest

1. Radio drivers, once per radio: plug the radios in and double-click
   radio-drivers.cmd. It gives those that need it the USB driver that Windows
   brings along (WinUSB). Windows asks for permission.
   A radio set up with Zadig before is ready already.
   One driver per radio at a time: a TV program for an RTL-SDR stick no longer
   sees it afterwards. "sdrbox drivers restore SERIAL" brings the old one back.

2. Run: double-click sdrbox-dashboard.cmd. The dashboard opens on
   http://127.0.0.1:8080 (this computer only). Press "Find radios": it
   writes a first station for each radio and starts them. Close the window
   with the text to stop. To try it without radios:
     sdrbox-dashboard.cmd --simulate demo
   Your stations are in data\etc\sdrbox\stations.yaml.

3. Command line: double-click sdr-shell.cmd, then for example
     sdrbox devices
     SoapySDRUtil --find

What goes online by itself
  There is no account and no telemetry. A few parts ask public services: space
  weather, the weather at the place that you set, pictures of the street map,
  orbits of satellites. "sdrbox online" in sdr-shell.cmd lists who learns what,
  "sdrbox online off" stops all of it. The System page of the dashboard has the
  same switch. All about it:
  https://github.com/fantuznet/sdr-revival/blob/main/docs/privacy.md

What is in it
  python\   Python with GNU Radio 3.10, SoapySDR and the RTL-SDR, Airspy,
            Airspy HF+, HackRF and bladeRF drivers and tools (conda-forge)
  app\      sdrdsp, GNU Radio flowgraphs, example configs
  bin\      decoders with official Windows builds
  THIRD-PARTY.txt lists the programs and libraries with their licences and
  sources. The licence texts are in licences\ and beside each decoder.

Not in the Windows version: OpenWebRX+ (Linux/Docker), firmware flashing,
the kiosk, data-disk and system tuning commands, and acarsdec. Aircraft are
decoded by sdrdsp instead of readsb.

What works, and all the rest:
https://github.com/fantuznet/sdr-revival/blob/main/docs/windows.md
