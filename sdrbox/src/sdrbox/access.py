"""What each address of the dashboard needs, in one list (docs/accounts.md).

This counts only on a box with accounts (accounts.py). web.py looks up every request
here, before the address itself sees it. An address that is not in the list is for
admins only, and tests/test_access.py fails until it is: so a new panel says what it
needs, and a forgotten one is closed rather than open.

- LOOK      everybody who is logged in
- OPERATE   uses a radio or this computer for a while, or shows what is not for everybody
            (pagers, recorded calls, the raw output of a decoder)
- MANAGE    changes how the box is set up, deletes for good, or shows how it is set up
- TRANSMIT  not a role: a right of one person, given with `sudo sdrbox user transmit`

Stopping a transmission takes no more than a login.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any

from .accounts import OPEN, Person

LOOK, OPERATE, MANAGE, TRANSMIT = "look", "operate", "manage", "transmit"
ROLE_MAY = {
    "viewer": frozenset({LOOK}),
    "operator": frozenset({LOOK, OPERATE}),
    "admin": frozenset({LOOK, OPERATE, MANAGE}),
}
NEEDS = {
    OPERATE: "This needs the operator role. An admin of this box can give it to you.",
    MANAGE: "This needs the admin role.",
    TRANSMIT: (
        "This needs a person with the right to transmit: log in with your own name. "
        "It is given on the box: sudo sdrbox user transmit <name> --callsign <call>"
    ),
}

# Method and path as the route has it. One line, one address.
_LISTS = {
    LOOK: """
        GET /
        GET /decode
        GET /docs
        GET /docs/oauth2-redirect
        GET /fleet
        GET /guide
        GET /ham
        GET /kiosk
        GET /lab
        GET /map
        GET /metrics
        GET /openapi.json
        GET /point
        GET /redoc
        GET /spectrum
        GET /system
        GET /track
        GET /tx
        GET /api/adsb/compare
        GET /api/adsb/meter
        GET /api/adsb/online
        GET /api/auth
        GET /api/basemap
        GET /api/basemap/{z}/{x}/{y}
        GET /api/calibration
        GET /api/calibration/history.json
        GET /api/calibration/report.md
        GET /api/callsigns
        GET /api/callsigns/export.csv
        GET /api/callsigns/{call:path}
        GET /api/captures
        GET /api/captures/{cid}/waterfall
        GET /api/checkup
        GET /api/clock
        GET /api/decodertest
        GET /api/dmr
        GET /api/dmr/files
        GET /api/events
        GET /api/features
        GET /api/feed
        GET /api/fieldtests
        GET /api/fieldtests/report
        GET /api/firstrun
        GET /api/fleet
        GET /api/fleet/box/places
        GET /api/fleet/nearby
        GET /api/fm
        GET /api/fox
        GET /api/fox/export
        GET /api/fox/layer
        GET /api/gadgets
        GET /api/gain
        GET /api/gps
        GET /api/gpswatch
        GET /api/guide
        GET /api/hamwx
        GET /api/hamwx/repeaters.csv
        GET /api/health
        GET /api/invent
        GET /api/invent/files
        GET /api/kiosk
        GET /api/location
        GET /api/map/digital
        GET /api/map/satellites
        GET /api/map/traffic
        GET /api/messages
        GET /api/messages/export.csv
        GET /api/messages/stats
        GET /api/moving
        GET /api/netwatch
        GET /api/netwatch/history
        GET /api/occupancy
        GET /api/online
        GET /api/openwebrx/continuity.json
        GET /api/perf
        GET /api/perf/compare
        GET /api/perf/{report_id}
        GET /api/point
        GET /api/point/aims
        GET /api/point/pass
        GET /api/point/passes
        GET /api/point/sweep/{sid}
        GET /api/point/sweep/{sid}.csv
        GET /api/radiohistory
        GET /api/radiolog
        GET /api/radioplan
        GET /api/reception
        GET /api/reception/balloon
        GET /api/reception/balloons
        GET /api/reception/bands
        GET /api/reception/count
        GET /api/reception/day
        GET /api/reception/fixed
        GET /api/reception/hours
        GET /api/reception/kml
        GET /api/reception/land
        GET /api/reception/layer
        GET /api/reception/live
        GET /api/reception/never
        GET /api/reception/path
        GET /api/reception/plan
        GET /api/reception/site
        GET /api/reception/solid
        GET /api/reception/space
        GET /api/reception/spots
        GET /api/reception/trend
        GET /api/reception/two
        GET /api/recordings
        GET /api/recordings/items
        GET /api/regions
        GET /api/report
        GET /api/rfmap
        GET /api/rfmap/data
        GET /api/rfmap/hearham
        GET /api/rfmap/measurements.csv
        GET /api/rfmap/query
        GET /api/rfmap/radios
        GET /api/rfmap/oevsv
        GET /api/rfmap/terrain
        GET /api/rfmap/wifi
        GET /api/rfmap/wigle
        GET /api/rules
        GET /api/satpictures
        GET /api/satpictures/{rid}/doppler
        GET /api/satpictures/{rid}/doppler.png
        GET /api/satpictures/{rid}/{number}
        GET /api/satplan
        GET /api/satplan/pass
        GET /api/schedule
        GET /api/sensors
        GET /api/spectrum
        GET /api/spectrum/sources
        GET /api/stationwatch
        GET /api/status
        GET /api/suite
        GET /api/survey
        GET /api/survey/layer
        GET /api/survey/{sid}
        GET /api/system/biastee
        GET /api/system/host
        GET /api/system/receivers
        GET /api/system/storage
        GET /api/tdoa
        GET /api/tdoa/nodes
        GET /api/tetra
        GET /api/tetra/files
        GET /api/tracks
        GET /api/tracks/find
        GET /api/tracks/history
        GET /api/tracks/one
        GET /api/tx
        GET /api/tx/console
        GET /api/weathersats
        POST /api/account/password
        POST /api/bearing/plan
        POST /api/login
        POST /api/logout
        POST /api/tx/disarm
        POST /api/tx/stop
    """,
    OPERATE: """
        GET /api/autopilot
        GET /api/calls
        GET /api/calls/sound/{day}/{name}
        GET /api/captures/{cid}
        GET /api/config
        GET /api/fleet/box
        GET /api/fleet/box/messages
        GET /api/pagers
        GET /api/pagers/files
        GET /api/runs
        GET /api/runs/compare
        GET /api/runs/{run_id}
        GET /api/spectrum/stream
        GET /api/stations/{name:path}/log
        GET /api/tdoa-node
        GET /api/tdoa-node/record/{rid}
        GET /api/tdoa-node/record/{rid}/{name}
        GET /api/tx/audit
        POST /api/adsb/online
        POST /api/adsb/online/stop
        POST /api/autopilot/recover/{station:path}
        POST /api/calibration/measure
        POST /api/calibration/noise
        POST /api/calls/check
        POST /api/calls/sound/{day}/{name}
        POST /api/calls/start
        POST /api/calls/test/stop
        POST /api/callsigns/note
        POST /api/captures/{cid}/annotate
        POST /api/captures/{cid}/replay
        POST /api/checkup/cancel
        POST /api/checkup/run
        POST /api/clock/probe
        POST /api/decodertest/cancel
        POST /api/decodertest/demo
        POST /api/decodertest/run
        POST /api/decodertest/save
        POST /api/devices/{device:path}/features/{feature}/start
        POST /api/devices/{name:path}/free
        POST /api/devices/{name:path}/power-cycle
        POST /api/devices/{name:path}/usb-reset
        POST /api/dmr/demo
        POST /api/dmr/listen
        POST /api/dmr/networks
        POST /api/dmr/networks/demo
        POST /api/dmr/scan
        POST /api/fieldtests/result
        POST /api/fleet/box/stations/{name}/{verb}
        POST /api/fleet/boxes/{name:path}/stations/{station:path}/{verb}
        POST /api/fm/listen
        POST /api/fox/auto
        POST /api/fox/bearing
        POST /api/fox/forget
        POST /api/fox/reading
        POST /api/gain/amp
        POST /api/gain/calibrate
        POST /api/gain/cancel
        POST /api/gain/pin
        POST /api/gain/tune
        POST /api/gain/unpin
        POST /api/gps/cancel
        POST /api/gps/capture
        POST /api/gpsdo/identify
        POST /api/guide/done
        POST /api/hamwx/downlinks/{norad}
        POST /api/hamwx/refresh
        POST /api/health
        POST /api/invent/cancel
        POST /api/invent/{name}/demo
        POST /api/invent/{name}/run
        POST /api/netwatch/plan
        POST /api/netwatch/start
        POST /api/netwatch/stop
        POST /api/occupancy/start
        POST /api/pagers/cancel
        POST /api/pagers/decode
        POST /api/pagers/demo
        POST /api/pagers/start
        POST /api/point/check
        POST /api/point/sweep
        DELETE /api/point/check/{cid}
        DELETE /api/point/sweep/{sid}
        POST /api/radioplan/book
        POST /api/radioplan/book/{ident}
        DELETE /api/radioplan/book/{ident}
        POST /api/recordings/keep
        POST /api/refresh
        POST /api/rfmap/cancel
        POST /api/rfmap/fetch
        POST /api/rfmap/measure
        POST /api/rfmap/place
        POST /api/rfmap/register
        POST /api/rfmap/terrain
        POST /api/rfmap/terrain/cancel
        POST /api/rfmap/wifi
        POST /api/rfmap/wigle
        POST /api/runs/{run_id}/stop
        POST /api/satpictures/{rid}/decode
        POST /api/satplan/choose
        POST /api/schedule/{name:path}/run-now
        POST /api/sensors/name
        POST /api/stations/{name:path}/start
        POST /api/stations/{name:path}/stop
        POST /api/stationwatch/add
        POST /api/stationwatch/remove
        POST /api/survey/abandon
        POST /api/survey/finish
        POST /api/survey/start
        POST /api/tdoa-node/record
        DELETE /api/tdoa-node/record/{rid}
        POST /api/tdoa/hunt
        POST /api/tdoa/run
        POST /api/tetra/cancel
        POST /api/tetra/demo
        POST /api/tetra/listen
        POST /api/tetra/scan
        POST /api/tx/begin
        POST /api/tx/end
        POST /api/weathersats/choose
    """,
    MANAGE: """
        GET /api/openwebrx/render
        GET /api/people
        GET /api/system/alerts
        GET /api/system/backups
        GET /api/system/backups/plan
        GET /api/system/qualification.json
        GET /api/system/report
        POST /api/adsb/compare/reset
        POST /api/adsb/meter/zero
        POST /api/alerts/test
        POST /api/autopilot
        POST /api/autopilot/rules/{name}
        POST /api/calibration/apply
        POST /api/calls/delete
        POST /api/calls/test
        POST /api/clock/expectation
        DELETE /api/fieldtests/result/{rid}
        POST /api/firstrun/find
        POST /api/fleet/boxes/{name:path}/messages/{choice}
        POST /api/gain/forget
        POST /api/gain/policy
        POST /api/gps/apply-ppm
        POST /api/gpsdo/settings
        POST /api/gpsdo/telemetry
        PUT /api/location
        DELETE /api/location
        PUT /api/moving
        POST /api/online
        POST /api/openwebrx/sync
        POST /api/people
        POST /api/people/{name}/{what}
        DELETE /api/people/{name}
        POST /api/reception/restart
        POST /api/reception/setup
        POST /api/recordings/delete
        POST /api/recordings/preview
        DELETE /api/rfmap/data/{name}
        POST /api/rfmap/hearham
        POST /api/rfmap/import
        POST /api/rfmap/oevsv
        DELETE /api/rfmap/terrain
        DELETE /api/rfmap/wigle
        PUT /api/stations/{name:path}
        DELETE /api/stations/{name:path}
        POST /api/suite/restart
        DELETE /api/survey/{sid}
        POST /api/system/alerts/test
        POST /api/system/backups
        POST /api/system/backups/verify
        POST /api/system/report
    """,
    TRANSMIT: """
        POST /api/tx/arm
        POST /api/tx/fire
        POST /api/tx/gps/dismiss
        POST /api/tx/preview
    """,
}


def _read() -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    for right, text in _LISTS.items():
        for line in text.split("\n"):
            if line := line.strip():
                method, path = line.split(" ", 1)
                if (method, path) in out:
                    raise ValueError(f"twice in the list: {line}")
                out[method, path] = right
    return out


RIGHTS = _read()

# Panels and parts of the live status that show what is not for everybody. The panels
# would only say that they may not.
NOT_FOR_VIEWERS = {"pagers", "calls", "autopilot"}


def needed(routes: Any, scope: dict) -> str | None:
    """The right that this request takes, None when no address answers to it.

    The router's own routes in its own order: what is looked up is what will answer."""
    from starlette.routing import Match

    # web.py answers HEAD like GET, only without the body: it needs the same.
    method = "GET" if scope["method"] == "HEAD" else scope["method"]
    scope = {**scope, "method": method}
    other_method = False
    for route in routes:
        match, _ = route.matches(scope)
        if match is Match.FULL:
            path = getattr(route, "path", "")
            return LOOK if path == "/static" else RIGHTS.get((method, path), MANAGE)
        other_method = other_method or match is Match.PARTIAL
    return LOOK if other_method else None  # the router answers "method not allowed"


def rights(person: Person, transmits: bool = False) -> frozenset[str]:
    if person.everything:
        return frozenset({LOOK, OPERATE, MANAGE, TRANSMIT})
    may = ROLE_MAY.get(person.role, frozenset())
    return may | {TRANSMIT} if transmits else may


# -- who asks, for the code behind an address ------------------------------------------------

_asking: ContextVar[Person] = ContextVar("sdrbox-asking", default=OPEN)


def asking() -> Person:
    return _asking.get()


@contextlib.contextmanager
def asks(person: Person) -> Iterator[None]:
    token = _asking.set(person)
    try:
        yield
    finally:
        _asking.reset(token)


def sees_private(person: Person | None = None) -> bool:
    """May this person read pagers and recorded calls?"""
    return OPERATE in rights(asking() if person is None else person)


def private(item: dict) -> bool:
    """Is this decode of the feed one of those? Calls come without their text, but say
    who called whom."""
    data = item.get("data")
    return (item.get("meta") or {}).get("kind") == "pager" or (
        isinstance(data, dict) and (data.get("event") == "call" or is_page(data))
    )


def is_page(data: dict) -> bool:
    """As store.classify() tells a pager, for a feed item without its kind."""
    return "address" in data and ("message" in data or "protocol" in data)
