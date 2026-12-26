"""A made-up day of reception for the demo website's dashboard.

`sdrbox serve --simulate demo` starts empty: the panels that look back over
hours (Tracks, Sensors, Pagers, TETRA, DMR, FM, GPS interference, Gadgets,
the traffic map) would have nothing to show in a recording of a minute.
`seed()` fills the message store and the decoders' logs before
tools/make_site.py starts the server, in the shapes the decoders write.

Nothing here was received. Names cannot be mistaken for real ones: aircraft
fly as DMO..., hex addresses start with f0 (not given to any country), call
signs start with Q (never allocated), the TETRA networks have the test
country code 901, places are around the box's made-up position. The TETRA,
DMR, FM and balloon results are what the experiments decode from their own
synthetic signals (`sdrdsp invent demo NAME`); the networks heard by two radios
together are the made-up ones of the demo mode (sdrbox/netdemo.py).
"""

from __future__ import annotations

import json
import math
import random
import time
from pathlib import Path

HOME = (47.006, 8.005)  # made up, like every place on the site
LOCATOR = "JN47AA"
HOUR = 3600.0
# Where and when GPS is poor in the made-up sky: km east and north, radius,
# hours before the recording.
JAMMER = (95.0, 45.0, 60.0, 4.0, 2.0)

# model, id, channel, fields: every ten minutes for a day, as rtl_433 prints them.
SENSORS = [
    ("Bresser-5in1", 113, None, "garden"),
    ("Nexus-TH", 41, 1, "room"),
    ("Nexus-TH", 77, 2, "cellar"),
    ("Fineoffset-WH51", "0d1e2f", None, "soil"),
    ("Fineoffset-WH0290", 88, None, "air"),
    ("LaCrosse-TX141THBv2", 201, 0, "greenhouse"),
    ("Efergy-e2CT", 5120, None, "power"),
]
SENSOR_NAMES = {
    "garden": "Garden mast",
    "room": "Workshop",
    "cellar": "Cellar",
    "soil": "Vegetable bed",
    "air": "Air quality",
    "greenhouse": "Greenhouse",
    "power": "Workshop power",
}
# Now and then: buttons, meters and the like, for the gadget collection.
ONCE_IN_A_WHILE = [
    ({"model": "Honeywell-ActivLink", "id": 70001, "subtype": "doorbell", "freq": 868.3}, 3),
    ({"model": "Smoke-GS558", "id": 1207, "learn": 0, "freq": 433.92}, 2),
    ({"model": "Generic-Motion", "id": 20481, "freq": 433.92}, 9),
    ({"model": "Generic-Remote", "id": 60017, "cmd": 63, "freq": 433.92}, 6),
    ({"model": "ERT-SCM", "id": 900042, "consumption_data": 55321, "freq": 868.95}, 12),
    ({"model": "Oregon-THGR122N", "id": 163, "channel": 1, "temperature_C": 4.1,
      "humidity": 81, "battery_ok": 1, "freq": 433.92}, 20),
    ({"model": "Ambientweather-F007TH", "id": 151, "channel": 3, "temperature_F": 40.6,
      "humidity": 78, "battery_ok": 1, "freq": 433.92}, 16),
]  # fmt: skip
# Q0xxx and friends: ITU never allocates call signs that start with Q.
WSPR = [
    ("Q0AAA", "JN58", 14.0971, 500, -9),
    ("Q1BBB", "IO91", 14.0970, 5000, -14),
    ("Q2CCC", "KP20", 14.0972, 1000, -17),
    ("Q3DDD", "FN31", 14.0971, 5000, -22),
    ("Q4EEE", "PM95", 14.0970, 5000, -26),
    ("Q5FFF", "IM58", 7.0400, 200, -11),
    ("Q6GGG", "JO65", 7.0401, 1000, -8),
    ("Q7HHH", "KM17", 10.1402, 200, -19),
    ("Q8JJJ", "GG87", 10.1401, 5000, -24),
]


def offset(east_km: float, north_km: float, home=HOME) -> tuple[float, float]:
    lat = home[0] + north_km / 111.2
    return round(lat, 5), round(home[1] + east_km / (111.2 * math.cos(math.radians(lat))), 5)


def aircraft(now: float, r: random.Random, flights: int = 52) -> list[tuple]:
    """Flights crossing the area over the last six hours, some heard by two radios."""
    rows = []
    for n in range(flights):
        ident = f"f0{0x1000 + 37 * n:04x}"
        flight = f"DMO{100 + 7 * n}"
        start = now - 6 * HOUR + (6 * HOUR - 300) * (n + r.random() * 0.8) / flights
        course = math.radians(r.choice((35, 80, 100, 140, 215, 260, 280, 320)) + r.uniform(-12, 12))
        speed = r.uniform(190, 250)  # m/s
        near = r.uniform(-110, 110)  # km from the box at the closest point
        level = r.choice((4500, 7600, 9800, 10700, 11300, 11900))
        climb = r.choice((0, 0, 0, 7, -7))
        t = start
        while t < min(now, start + 2400):
            along = speed * (t - start) / 1000 - 230
            east = along * math.sin(course) + near * math.cos(course)
            north = along * math.cos(course) - near * math.sin(course)
            km = math.hypot(east, north)
            alt = min(12200, max(1500, level + climb * (t - start - 1100)))
            if km < min(265, 4.12 * math.sqrt(alt)) * r.uniform(0.6, 1.0):
                x, y, radius, begin, end = JAMMER
                poor = (
                    now - begin * HOUR < t < now - end * HOUR
                    and math.hypot(east - x, north - y) < radius
                )
                lat, lon = offset(east, north)
                data = {
                    "hex": ident, "type": "adsb_icao", "version": 2, "flight": flight,
                    "lat": lat, "lon": lon, "alt_baro": round(alt / 0.3048 / 25) * 25,
                    "gs": round(speed * 1.944), "track": round(math.degrees(course) % 360),
                    "nac_p": 0 if poor else 10, "nic": 0 if poor else 8,
                    "rssi": round(-6 - 0.07 * km - r.uniform(0, 4), 1),
                }  # fmt: skip
                rows.append(("adsb", data, t, "readsb"))
                if n % 3 == 0 and km < 170:
                    second = {**data, "rssi": round(data["rssi"] + r.uniform(1, 4), 1)}
                    rows.append(("adsb-airspy", second, t + 0.4, "readsb"))
            t += 30
        if n % 5 == 0:  # the same flights say something by ACARS too
            when = min(now - 5, start + r.uniform(300, 1500))
            rows.append(("acars", {
                "freq": 131.725, "level": -21.4, "mode": "2", "label": r.choice(("H1", "5Z", "Q0")),
                "tail": f"XX-DM{chr(65 + n // 5)}", "flight": flight, "icao": ident,
                "text": r.choice(("DEMO POSITION REPORT", "DEMO ETA 1412", "DEMO WX REQUEST")),
            }, when, "acarsdec"))  # fmt: skip
    return rows


def ships(now: float, r: random.Random) -> list[tuple]:
    rows = []
    for mmsi, name, east, north, de in (
        (269990001, "DEMO FERRY", 24, 6, 0.004),
        (269990002, "DEMO BARGE", 31, 2, -0.002),
    ):
        for k in range(0, 3 * 60, 3):
            t = now - 3 * HOUR + k * 60 + r.uniform(0, 20)
            lat, lon = offset(east + de * k * 10, north + 0.6 * math.sin(k / 25))
            rows.append(("ais", {
                "mmsi": mmsi, "shipname": name, "lat": lat, "lon": lon, "speed": 9.5,
                "heading": 90 if de > 0 else 270, "signalpower": round(r.uniform(-22, -12), 1),
            }, t, "ais-catcher"))  # fmt: skip
    return rows


def _sensor(kind: str, hour: float, r: random.Random) -> dict:
    day = math.sin((hour - 9) / 24 * 2 * math.pi)  # warmest at 15:00
    noise = r.gauss(0, 0.15)
    if kind == "garden":
        return {"temperature_C": round(5 + 4 * day + noise, 1), "humidity": round(74 - 14 * day),
                "wind_avg_m_s": round(max(0, 2.5 + 1.5 * day + r.gauss(0, 0.6)), 1),
                "wind_max_m_s": round(max(0, 5 + 2 * day + r.gauss(0, 1)), 1),
                "wind_dir_deg": round((240 + r.gauss(0, 15)) % 360), "rain_mm": 12.4}  # fmt: skip
    if kind == "room":
        return {
            "temperature_C": round(20.5 + 0.8 * day + noise, 1),
            "humidity": round(42 - 3 * day),
        }
    if kind == "cellar":
        return {"temperature_C": round(12.6 + 0.1 * day + noise / 3, 1), "humidity": 66}
    if kind == "soil":
        return {"moisture": round(38 - 0.12 * hour), "battery_mV": 1500}
    if kind == "air":
        return {"pm2_5_ug_m3": round(8 + 4 * abs(day) + abs(r.gauss(0, 1))),
                "pm10_0_ug_m3": round(13 + 5 * abs(day) + abs(r.gauss(0, 1)))}  # fmt: skip
    if kind == "greenhouse":
        return {
            "temperature_C": round(9 + 7 * max(0, day) + noise, 1),
            "humidity": round(80 - 9 * day),
        }
    return {"power_W": round((90 if not 8 < hour % 24 < 18 else 640) + r.uniform(-30, 60))}


def sensors(now: float, r: random.Random) -> list[tuple]:
    rows = []
    for model, ident, channel, kind in SENSORS:
        shift = r.uniform(0, 500)
        for k in range(24 * 6):
            t = now - 24 * HOUR + k * 600 + shift
            data = {
                "model": model,
                "id": ident,
                **({} if channel is None else {"channel": channel}),
            }
            data |= {"battery_ok": 1, **_sensor(kind, (t / HOUR) % 24, r)}
            data |= {"freq": 433.92 if channel is not None else 868.3}
            data |= {"rssi": round(r.uniform(-9, -4), 1), "snr": round(r.uniform(14, 24), 1)}
            rows.append(("ism", data, t, "rtl_433"))
    for data, times in ONCE_IN_A_WHILE:
        for _ in range(times):
            rows.append(("ism", dict(data), now - r.uniform(0.1, 23) * HOUR, "rtl_433"))
    return rows


def pages(now: float) -> list[tuple]:
    """Amateur paging (DAPNET style): made-up addresses, test texts."""
    texts = [
        (8, "3", "Demo: time 20{:02d}-01-01 00:00", 60),
        (1000042, "3", "DEMO club evening moved to 19:30", 400),
        (1000042, "3", "DEMO repeater test tonight", 1300),
        (1000099, "0", "0791234 DEMO", 700),
        (1000007, "3", "DEMO weather: wind 24 km/h, no rain", 200),
    ]
    return [
        ("pagers", {
            "protocol": "POCSAG1200", "address": ric, "function": function,
            "type": "Alpha" if function == "3" else "Numeric",
            "message": text.format(int(time.strftime("%y", time.gmtime(now)))),
            "freq": 439.9875, "level_db": -31.2,
        }, now - (k + 1) * minutes * 60 / 2, "multimon")
        for ric, function, text, minutes in texts
        for k in range(3)
    ]  # fmt: skip


def monitors(now: float) -> list[tuple]:
    """What the band monitors stored: the experiments' own synthetic signals, decoded."""
    from sdrdsp.inventions import dmr_monitor, fm_stations, radiosonde, tetra_monitor

    rows = []
    for name, module, station, freq, rate, times in (
        ("tetra", tetra_monitor, "invent-tetra@hackrf", 420e6, 2.4e6, 14),
        ("dmr", dmr_monitor, "invent-dmr@bladerf", 438.8e6, 2.4e6, 14),
        ("fm-stations", fm_stations, "invent-fm-stations@airspy", 98e6, 1.024e6, 10),
        ("radiosonde", radiosonde, "invent-radiosonde@rtl-3", 403e6, 1.024e6, 3),
    ):
        result = module.demo()
        for extra in ("ok", "checks"):
            result.pop(extra, None)
        for k in range(times):
            t = now - 1200 - k * 1700
            rows.append((station, {
                "event": "invent", "name": name, "block": times - k, "t": t,
                "freq": freq, "rate": rate, "result": result,
            }, t, None))  # fmt: skip
    # The balloon's climb, minute by minute, for the map and the Tracks panel.
    for k in range(75):
        t = now - 5000 + k * 60
        lat, lon = offset(-38 + 0.9 * k, 14 + 0.12 * k + 3 * math.sin(k / 12))
        rows.append(("invent-radiosonde@rtl-3", {
            "event": "radiosonde", "type": "radiosonde", "serial": "X0000001", "model": "RS41-SGP",
            "lat": lat, "lon": lon, "alt": 500 + 300 * k, "heading": 82, "vel_h": 15.0, "vel_v": 5.0,
            "temperature_c": round(8 - 1.6 * min(k, 37), 1), "satellites": 9, "battery_v": 2.8,
            "freq": 402700000,
        }, t, None))  # fmt: skip
    return rows


def networks(now: float) -> list[tuple]:
    """Two radios that watched the demo's DMR and TETRA networks together in the last hours."""
    from sdrbox import netdemo

    slices = ["tetra:420M", "tetra:422.5M", "tetra:425M", "tetra:428M", "dmr:438.8M"]
    rows = []
    for device in ("nesdr", "hackrf"):
        heard = (line for line in netdemo.lines(device, {"slices": slices, "dwell": 2.5}) if line)
        for k in range(8 * len(slices)):
            t = now - 900 - k * 600
            rows.append((f"netwatch@{device}", {**next(heard), "t": t}, t, None))
    # One stayed on the DMR site for five minutes: long enough to see on which
    # frequency the calls begin that the site hands out.
    at = now - 600
    stayed = netdemo.lines("nesdr", {"slices": ["dmr:438.8M"], "dwell": 2.5}, clock=lambda: at)
    while at < now - 300:
        at += netdemo.BLOCK_S
        rows += [("netwatch@nesdr", line, at, None) for line in iter(stayed.__next__, {})]
    return rows


def _wspr_log(now: float, r: random.Random) -> str:
    lines = []
    for k in range(40):
        t = now - now % 120 - k * 480
        for call, grid, mhz, mw, snr in r.sample(WSPR, 4):
            stamp = time.strftime("%y%m%d %H%M", time.gmtime(t))
            dbm = round(10 * math.log10(mw))
            lines.append(
                f"{stamp} {snr + r.randint(-3, 3):3d} {r.uniform(-0.5, 0.9):4.1f} "
                f"{mhz + r.uniform(-7e-5, 7e-5):.7f} {call} {grid} {dbm} 0 1 0 1"
            )
    return "\n".join(reversed(lines)) + "\n"


def _aprs_pos(lat: float, lon: float, symbol: str) -> str:
    """An uncompressed APRS position, symbol table and code around the longitude."""
    return f"{int(lat):02d}{lat % 1 * 60:05.2f}N{symbol[0]}{int(lon):03d}{lon % 1 * 60:05.2f}E{symbol[1]}"


def _aprs_log(r: random.Random) -> str:
    fixed = [
        ("Q1WX", 12, 9, "/_", "220/004g010t041r000p012h85b10132"),
        ("Q2DIG", -18, 22, "/#", "Demo digipeater"),
        ("Q3GATE", 8, -14, "/&", "Demo gateway"),
    ]
    lines = []
    for k in range(24):
        for call, east, north, symbol, text in fixed:
            pos = _aprs_pos(*offset(east, north), symbol)
            lines.append(f"[0.{r.randint(2, 6)}] {call}>APRS,WIDE2-1:!{pos}{text}")
        a = k / 24 * 2 * math.pi
        pos = _aprs_pos(*offset(7 * math.cos(a), 5 * math.sin(a)), "/>")
        lines.append(f"[0.4] Q4CAR-9>APRS,Q2DIG*,WIDE2-1:!{pos}088/036Demo car")
    return "\n".join(lines) + "\n"


def _catches(now: float, rows: list[tuple]) -> str:
    """The signal hunter saw some of the sensors' bursts, and some it cannot name."""
    lines = []
    shape = {"offset": 41000, "cut": False}
    bursts = [x for x in rows if x[0] == "ism" and now - x[2] < 5 * HOUR][::9][:14]
    for k, (_, data, t, _) in enumerate(bursts):
        lines.append({
            **shape, "time": round(t + 0.2, 3), "freq": round(data["freq"] * 1e6) + 12000,
            "duration_ms": 61.0 + 7 * (k % 4), "peak_db": -21.0 - k % 5, "snr_db": 24.0 - k % 7,
            "summary": "on-off keying, short 0.50 ms, long 1.00 ms",
        })  # fmt: skip
    for k, (mhz, ms, text) in enumerate((
        (868.4210, 12.4, "2-FSK, deviation 25 kHz, 50 kBd"),
        (433.7750, 210.0, "chirps, 125 kHz wide"),
        (869.5250, 96.0, "2-FSK, deviation 5 kHz, 2.4 kBd"),
    )):  # fmt: skip
        lines.append({
            **shape, "time": round(now - 700 - 2600 * k, 3), "freq": round(mhz * 1e6),
            "duration_ms": ms, "peak_db": -33.5, "snr_db": 17.0, "summary": text,
        })  # fmt: skip
    lines.sort(key=lambda c: c["time"])
    return "".join(json.dumps(c) + "\n" for c in lines)


def calibrations(now: float, r: random.Random) -> list[dict]:
    """Two weeks of clock checks against DAB+, as `sdrbox calibrate ppm` logs them:
    two radios on the box's 10 MHz reference, the others on their own crystals."""
    rows = []
    for device, driver, method, reference, ppm, swing in (
        ("airspy", "airspy", "dab", "10B", 0.0, 0.003),
        ("hackrf", "hackrf", "dab", "10B", 0.0, 0.004),
        ("nesdr", "rtlsdr", "dab", "10B", 0.4, 0.12),
        ("rtl-v3", "rtlsdr", "dab", "10B", -1.3, 0.35),
        ("bladerf", "bladerf", "carrier", 1_090_000_000, 1.1, 0.2),
    ):
        for day in range(14):
            # A crystal follows the room: cooler nights in the second week.
            value = ppm + swing * (math.sin(day / 2.2) + 0.03 * day) + r.gauss(0, swing / 6)
            row = {
                "kind": "ppm", "time": round(now - (13.6 - day) * 86400, 1), "device": device,
                "driver": driver, "method": method, "reference": reference,
                "ppm": round(value, 3), "bias_tee": False, "simulated": True,
            }  # fmt: skip
            if method == "dab":
                row["detail"] = {
                    "quality": round(r.uniform(0.84, 0.96), 2), "frames": 19,
                    "ppm_timing": round(value + r.gauss(0, 0.004), 3), "ppm_timing_err": 0.015,
                    "ppm_carrier": round(value, 3), "agree": True,
                }  # fmt: skip
            else:
                row["detail"] = {"carrier_snr_db": round(r.uniform(22, 31), 1)}
            rows.append(row)
    return sorted(rows, key=lambda x: x["time"])


def noise_log(rows: list[dict]) -> list[dict]:
    """The dashboard's simulated sweep, as kept for two antennas: the lower
    one stands in more local noise and hears less."""
    out = []
    for label, days, noisier in (("Attic whip", 9, 7.5), ("Roof discone", 2, 0.0)):
        for row in rows:
            out.append({
                **row, "antenna": label, "time": row["time"] - days * 86400,
                "floor_db": round(row["floor_db"] + noisier, 1),
                "floor_dbfs_hz": round(row["floor_dbfs_hz"] + noisier, 1),
                "signals": max(0, row["signals"] - (2 if noisier else 0)),
            })  # fmt: skip
    return out


def fox_readings(now: float) -> list[dict]:
    """A hunt on foot round a hidden transmitter: bearings and levels that fit one place."""
    fox = (3.1, 1.7)  # km east, north of the box
    out = []
    for k, (east, north, error) in enumerate(
        ((0.2, 0.1, 5), (1.2, 2.6, -4), (2.4, 0.4, 6), (3.6, 2.7, -5), (2.8, 1.5, 3))
    ):
        de, dn = fox[0] - east, fox[1] - north
        lat, lon = offset(east, north)
        level = -52 - 28 * math.log10(max(0.05, math.hypot(de, dn)))
        out.append({
            "hunt": "demo-fox", "time": now - 2400 + 480 * k, "freq": 145_500_000,
            "bandwidth_hz": 12_500, "radio": "nesdr", "level": round(level, 1), "floor": -104.0,
            "peak": round(level + 2.5, 1), "bearing": round(math.degrees(math.atan2(de, dn)) + error),
            "lat": lat, "lon": lon, "where": "map",
        })  # fmt: skip
    return out


def sweeps() -> list[dict]:
    """The same made-up Yagi in two places: the wall behind the first one reflects."""
    from sdrbox.pointing import DEMO_BEARING, demo_yagi

    r = random.Random(7)
    out = []
    for name, top, wall in (("Yagi on the balcony", -71.0, 0.16), ("Yagi on the mast", -66.0, 0.0)):
        samples = []
        for k in range(361):  # once around in 72 s
            off = k - DEMO_BEARING
            power = 10 ** (demo_yagi(off) / 10) + wall * 10 ** (demo_yagi(off - 118) / 10)
            level = top + 10 * math.log10(power) + r.gauss(0, 0.25)
            samples.append([k % 360, round(level, 1), -104.0, round(k * 0.2, 1)])
        out.append({
            "name": name, "samples": samples, "freq": 145_500_000, "bandwidth_hz": 12_500,
            "gain": 30, "by": "compass", "radio": "nesdr", "lat": HOME[0], "lon": HOME[1],
        })  # fmt: skip
    return out


def pointing_checks(now: float) -> list[dict]:
    """The phone on that Yagi's boom, against directions that are known."""
    read = (("The sun", 151.4, 157), ("Repeater, north", 12.0, 16), ("Beacon, west", 262.5, 271))
    return [
        {"label": label, "true": true, "measured": got, "by": "compass-top",
         "key": f"demo-check-{i}", "time": now - 3600 + 300 * i}
        for i, (label, true, got) in enumerate(read)
    ]  # fmt: skip


def satellite_pass(satellites: Path, elements: Path, now: float) -> str:
    """The best pass of LASARSAT in the last hours as the box keeps it, returns its id.

    Its bursts and those of a second satellite that is up are drawn into noise with the
    Doppler shift of the saved orbits, then measured and compared as after a real pass."""
    from datetime import UTC, datetime, timedelta

    import numpy as np

    from sdrbox import satcatalog, satdoppler, satpass
    from sdrdsp import doppler

    place = satpass.Location(*HOME, 450)
    source = satpass.ElementSource(file=elements)
    catalog = satcatalog.builtin()
    own = catalog.find("LASARSAT")
    orbit = source.orbits([own.name])[own.name]
    end = datetime.fromtimestamp(now, UTC) - timedelta(minutes=20)
    before = satpass.passes(orbit, place, end - timedelta(days=2), end, 5)
    best = max((p for p in before if p.los < end), key=lambda p: p.max_elevation)
    start = best.aos.replace(microsecond=0)
    seconds = (best.los - start).total_seconds()
    orbits = satdoppler.gather(source, catalog, place, start, seconds, own)
    curves = satdoppler.from_doc(orbits)
    listed = own.downlinks[0].freq
    # Sent a little beside the list; and a second one where nobody expected it.
    signals = [(curves[0], listed + 640, 30, 1500.0)]
    others = [c for c in curves[1:] if c.nearest() and 0.2 < c.nearest() / seconds < 0.8]
    signals += [(others[0], listed - 21_000, 20, 900.0)] if others else []

    dice = np.random.default_rng(26)
    rows, bins, row_s, looks = round(seconds / 0.26), 4001, 0.26, 7.0
    power = dice.gamma(looks, 1 / looks, (rows, bins)).astype(np.float32) - 1
    hz = (np.arange(bins) - bins // 2) * doppler.BIN_HZ
    for curve, sent, every, width in signals:
        for t in np.arange(7.0, seconds, every):
            for row in range(int(t / row_s), min(rows, int((t + 2.5) / row_s))):
                at = sent * (1 + curve.at(row * row_s)) - listed
                near = 1 - abs(row * row_s / seconds - 0.5)  # stronger while it is near
                power[row] += 1.6 * near**3 * np.exp(-(((hz - at) / width) ** 2))
    s = doppler.Spectrum(power, row_s, doppler.BIN_HZ, looks, listed, seconds, np.zeros(0, bool))

    folder = satellites / f"{start:%Y%m%dT%H%M%SZ}_lasarsat"
    (folder / "signals").mkdir(parents=True)
    measured = doppler.tell(s, "made up", folder / "signals" / "doppler.png")
    doc = satdoppler.report(measured, orbits)
    (folder / "signals" / "doppler.json").write_text(satdoppler.dumps(doc))
    (folder / "orbits.json").write_text(satdoppler.dumps(orbits))
    note = {
        "id": folder.name, "satellite": own.name, "time": start.isoformat(), "kind": "signals",
        "schedule": "amateur-satellites", "max_elevation": round(best.max_elevation, 1),
        "recording": "recordings/lasarsat/made-up.sigmf-meta", "state": "done", "heard": True,
        "how": {"keep": "heard", "norad": own.norad}, "drop": False, "frames": None,
        "pictures": [], "seconds": round(seconds, 1), "packets": 2, "senders": [["Q0SAT", 2]],
        "texts": [
            {"at": (start + timedelta(seconds=x)).isoformat(), "src": "Q0SAT", "text": f"UBAT 8.{k} V"}
            for k, x in enumerate((187.2, 367.2), 1)
        ],
        "beacons": [], "doppler": satdoppler.brief(doc),
        "downlinks": [{"freq": listed, "modes": ["fsk", "cw"], "signal_s": 25.0, "peak_db": 14.0, "offset_hz": 640}],
    }  # fmt: skip
    (folder / "pass.json").write_text(json.dumps(note, indent=1))
    return folder.name


def seed(folder: Path, data_dir: Path, now: float | None = None) -> dict:
    """Fill `folder`/messages.db and the decoders' logs; returns the serve options for them."""
    from sdrbox.sensors import sensor_key
    from sdrbox.store import Store

    now = time.time() if now is None else now
    r = random.Random(20)
    rows = aircraft(now, r) + ships(now, r) + sensors(now, r) + pages(now) + monitors(now)
    rows += networks(now)
    rows.sort(key=lambda x: x[2])
    store = Store(folder / "messages.db")
    try:
        store.add_many(rows)
    finally:
        store.close()
    (folder / "wspr.txt").write_text(_wspr_log(now, r))
    (folder / "aprs.log").write_text(_aprs_log(r))
    names = {}
    for model, ident, channel, kind in SENSORS:
        data = {"model": model, "id": ident, **({} if channel is None else {"channel": channel})}
        names[sensor_key(data)] = {"name": SENSOR_NAMES[kind]}
    (folder / "sensors.json").write_text(json.dumps(names))
    (folder / "calibration").write_text(
        "".join(json.dumps(row) + "\n" for row in calibrations(now, r))
    )
    hunt = data_dir / "hunt"
    hunt.mkdir(parents=True, exist_ok=True)
    (hunt / "hunt.jsonl").write_text(_catches(now, rows))
    return {
        "--wspr-log": folder / "wspr.txt",
        "--aprs-log": folder / "aprs.log",
        "--wspr-locator": LOCATOR,
        "--radio-home": f"{HOME[0]}:{HOME[1]}",
        "--sensor-names": folder / "sensors.json",
        "--hunt-dir": hunt,
    }
