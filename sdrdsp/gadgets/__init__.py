"""Gadgets: Flipper Zero and PortaPack Mayhem style toys for the SDR box.

`python3 -m sdrdsp gadget ...` (docs/gadgets.md):

    convert   Flipper .sub and Mayhem .C16/.C8 captures to and from SigMF
    pulses    ProtoView-style pulse analyzer: bursts, encoding, bits, chip family
    hunt      signal hunter: save a short recording whenever something keys up
    bestiary  every rtl_433 device type heard, as a collect-them-all list
    fox       fox-hunt meter: signal level as a bar and a rising beep
    paint     text or a picture that draws itself on a waterfall
    pocsag    make and read POCSAG pages (test your pager decoders)
    flex      make and read FLEX 1600 pages
    selcall   make and read 5-tone calls (ZVEI, CCIR, EEA, EIA)
    aprs      APRS and packet frames in a recording (built-in AFSK 1200 receiver)
    chat      short text messages between your own radios (AX.25, AFSK 1200)

Receive first. paint, pocsag and chat write a SigMF file by default; they go
on air only with --tx, inside an allowed amateur band (config/tx-bands.toml),
with a callsign and a CW ID, through sdrbox's TX guard (see txpath.py).
Nothing here replays other people's remotes, attacks rolling codes or jams.
Only numpy is needed, except a live radio (python3-soapysdr) and --tx
(GNU Radio).
"""
