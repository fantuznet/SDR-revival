"""GPS L1 receive, capture and reference (docs/gps.md). Receive only.

    plan.py       how each radio records L1: rate, gain, bias tee, clock spread
    acquire.py    satellites in a short recording, Doppler to a fraction of a hertz
    ephemeris.py  RINEX navigation files, satellite positions, predicted Doppler
    clock.py      the radio's clock error (ppm) from measured vs predicted Doppler
    receiver.py   position fix with GNSS-SDR on a recording
    simulate.py   synthetic constellation and recordings (tests, demo mode)
    cli.py        `sdrdsp gps ...`

GPS is a public broadcast; nothing here transmits, and there is no way to
make it: the only outputs are files and JSON.
"""
