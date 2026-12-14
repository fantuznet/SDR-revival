"""Data hub: fetch archives and live data from public radio platforms, share your own.

    sources.py   read-only clients (space weather, WSPR archive, OpenSky,
                 SatNOGS, SondeHub, aprs.fi, APRS-IS) -> normalised records
    sinks.py     uploads (WSPRnet, APRS-IS igate): opt-in, off by default,
                 dry run unless the config enables them and --send is given
    records.py   one record shape for everything, JSON lines / GeoJSON / CSV
    config.py    /etc/sdrbox/sharing.toml (callsign, locator, switches)

See docs/data-sharing.md. Nothing here runs by itself: every network
access is a command you type (or a timer you set up).
"""
