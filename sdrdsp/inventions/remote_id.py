"""Drone Remote ID: decode the public broadcast every new drone must send.

Since 2024 drones of EU classes C1-C3 (and others flying in the Specific
category) broadcast "Direct Remote ID": serial number, position, altitude,
speed and the operator's position, over Bluetooth advertising or WiFi
beacons, in the ASTM F3411 / ASD-STAN EN 4709-002 format (the same 25-byte
messages as the open-source opendroneid project). It is meant to be read
by anyone, so receiving it is legal and exactly its purpose.

This module decodes the messages from hex: BLE service data for UUID
0xFFFA (application code 0x0D, a counter, one message) or the WiFi beacon
vendor element (OUI FA:0B:BC, type 0x0D, a counter, a message pack).
Captures come from a BLE sniffer (an nRF52 dongle, or `btmon` on the Pi)
or a monitor-mode WiFi card. Near an airport the control zone covers
most of the area: seeing who flies, where, is genuinely useful.
"""

from __future__ import annotations

import struct

from ._common import bearing_deg, haversine_m

META = {
    "name": "remote-id",
    "title": "Drone Remote ID decoder (BLE/WiFi)",
    "hardware": "BLE sniffer (nRF52840 dongle) or the Pi's Bluetooth; a monitor-mode WiFi card; HackRF spectrum watch as a cue",
    "input": "hex payloads, one per line (BLE service data or WiFi vendor element)",
    "inventiveness": 4,
    "usefulness": 5,
    "difficulty": 2,
    "summary": "Serial, position, height, speed and pilot position of drones nearby, from their public broadcast",
    "references": [
        ("opendroneid-core-c", "https://github.com/opendroneid/opendroneid-core-c"),
        ("EASA: civil drones", "https://www.easa.europa.eu/en/domains/civil-drones"),
    ],
}

MSG_LEN = 25
TYPES = {0: "basic_id", 1: "location", 2: "auth", 3: "self_id", 4: "system", 5: "operator_id"}
ID_TYPES = {0: "none", 1: "serial", 2: "caa_registration", 3: "utm_uuid", 4: "specific_session"}
UA_TYPES = {0: "none", 1: "aeroplane", 2: "multirotor", 3: "gyroplane", 4: "vtol",
            5: "ornithopter", 6: "glider", 7: "kite", 8: "balloon", 9: "airship",
            10: "parachute", 11: "rocket", 12: "tethered", 13: "ground_obstacle", 15: "other"}  # fmt: skip
STATUS = {0: "undeclared", 1: "ground", 2: "airborne", 3: "emergency", 4: "system_failure"}


def _alt(raw: int) -> float | None:
    return None if raw == 0 else raw * 0.5 - 1000


def _text(b: bytes) -> str:
    return b.split(b"\0")[0].decode("ascii", "replace").strip()


def decode_message(m: bytes) -> dict:
    """One 25-byte message (or a message pack, type 0xF)."""
    kind = m[0] >> 4
    if kind == 0xF:
        size, count = m[1], m[2]
        msgs = [decode_message(m[3 + i * size : 3 + (i + 1) * size]) for i in range(count)]
        return {"type": "pack", "messages": msgs}
    out: dict = {"type": TYPES.get(kind, f"type_{kind}")}
    if kind == 0:
        out["id_type"] = ID_TYPES.get(m[1] >> 4, str(m[1] >> 4))
        out["ua_type"] = UA_TYPES.get(m[1] & 0x0F, str(m[1] & 0x0F))
        out["uas_id"] = _text(m[2:22])
    elif kind == 1:
        flags = m[1]
        direction = m[2] + (180 if flags & 0x02 else 0)
        speed = m[3] * 0.75 + 255 * 0.25 if flags & 0x01 else m[3] * 0.25
        lat, lon = struct.unpack_from("<ii", m, 5)
        baro, geo, height = struct.unpack_from("<HHH", m, 13)
        ts = struct.unpack_from("<H", m, 21)[0]
        out.update(
            status=STATUS.get(flags >> 4, str(flags >> 4)),
            direction_deg=direction if direction <= 360 else None,
            speed_ms=speed,
            vertical_speed_ms=struct.unpack_from("<b", m, 4)[0] * 0.5,
            lat=lat * 1e-7 if lat else None,
            lon=lon * 1e-7 if lon else None,
            altitude_baro_m=_alt(baro),
            altitude_geo_m=_alt(geo),
            height_m=_alt(height),
            height_ref="ground" if flags & 0x04 else "takeoff",
            seconds_after_hour=ts / 10 if ts != 0xFFFF else None,
        )
    elif kind == 3:
        out["description"] = _text(m[2:25])
    elif kind == 4:
        lat, lon = struct.unpack_from("<ii", m, 2)
        out.update(
            operator_lat=lat * 1e-7 if lat else None,
            operator_lon=lon * 1e-7 if lon else None,
            operator_altitude_m=_alt(struct.unpack_from("<H", m, 18)[0]),
        )
    elif kind == 5:
        out["operator_id"] = _text(m[2:22])
    return out


def decode_payload(hexstr: str) -> dict | None:
    """BLE service data (FA FF 0D cnt msg / 0D cnt msg) or WiFi vendor element (FA0BBC 0D ...)."""
    b = bytes.fromhex("".join(hexstr.split()).replace(":", ""))
    if b[:2] == b"\xfa\xff":  # UUID 0xFFFA little endian in front
        b = b[2:]
    if b[:3] == b"\xfa\x0b\xbc":  # WiFi vendor OUI
        b = b[3:]
    if len(b) < 2 + MSG_LEN or b[0] != 0x0D:
        return None
    try:
        return {"counter": b[1], **decode_message(b[2:])}
    except (IndexError, struct.error):  # a message cut short, or a pack claiming more than it holds
        return None


def track(lines: list[str], home: tuple[float, float] | None = None) -> dict:
    """Merge decoded messages per drone (by the latest Basic ID seen in the stream)."""
    drones: dict[str, dict] = {}
    current = "unknown"

    def flat(msg):
        return msg["messages"] if msg.get("type") == "pack" else [msg]

    for line in lines:
        if not line.strip():
            continue
        try:
            msg = decode_payload(line)
        except ValueError:
            continue
        if not msg:
            continue
        for m in flat(msg):
            if m["type"] == "basic_id":
                current = m["uas_id"] or current
                drones.setdefault(current, {"uas_id": current, "positions": 0})
                drones[current].update(ua_type=m["ua_type"], id_type=m["id_type"])
            d = drones.setdefault(current, {"uas_id": current, "positions": 0})
            if m["type"] == "location" and m.get("lat") is not None:
                d["positions"] += 1
                d["last"] = {k: m[k] for k in ("lat", "lon", "height_m", "speed_ms", "status")}
                if home:
                    d["distance_m"] = haversine_m(*home, m["lat"], m["lon"])
                    d["bearing_deg"] = bearing_deg(*home, m["lat"], m["lon"])
            if m["type"] == "system" and m.get("operator_lat") is not None:
                d["operator"] = {"lat": m["operator_lat"], "lon": m["operator_lon"]}
            if m["type"] == "operator_id":
                d["operator_id"] = m["operator_id"]
            if m["type"] == "self_id":
                d["description"] = m["description"]
    return {"drones": list(drones.values())}


# ----------------------------------------------------------- encoder (simulation)


def _pad(text: str, n: int) -> bytes:
    return text.encode()[:n].ljust(n, b"\0")


def encode_basic(uas_id: str, ua_type: int = 2, id_type: int = 1) -> bytes:
    return bytes([0x02, (id_type << 4) | ua_type]) + _pad(uas_id, 20) + b"\0" * 3


def encode_location(lat, lon, height_m, speed_ms, direction, status=2, ts=0) -> bytes:
    ew = direction >= 180
    mult = speed_ms > 255 * 0.25
    s = round((speed_ms - 255 * 0.25) / 0.75) if mult else round(speed_ms / 0.25)
    flags = (status << 4) | (0x02 if ew else 0) | (0x01 if mult else 0)

    def alt(v):
        return round((v + 1000) / 0.5)

    return (
        bytes([0x12, flags, int(direction - (180 if ew else 0)), s, 0])
        + struct.pack(
            "<iiHHH", round(lat * 1e7), round(lon * 1e7), alt(height_m + 420), 0, alt(height_m)
        )
        + bytes([0, 0])
        + struct.pack("<H", ts)
        + b"\0\0"
    )


def encode_system(op_lat, op_lon) -> bytes:
    return (
        bytes([0x42, 0]) + struct.pack("<ii", round(op_lat * 1e7), round(op_lon * 1e7)) + b"\0" * 15
    )


def encode_operator(op_id: str) -> bytes:
    return bytes([0x52, 0]) + _pad(op_id, 20) + b"\0" * 3


def ble(msg: bytes, counter: int) -> str:
    return (b"\xfa\xff\x0d" + bytes([counter & 0xFF]) + msg).hex()


def wifi_pack(msgs: list[bytes], counter: int) -> str:
    pack = bytes([0xF2, MSG_LEN, len(msgs)]) + b"".join(msgs)
    return (b"\xfa\x0b\xbc\x0d" + bytes([counter & 0xFF]) + pack).hex()


def simulate() -> tuple[list[str], dict]:
    from ._common import offset_latlon

    home = (46.5, 7.0)
    lines, truth = [], {}
    for k, (uid, e, n, h) in enumerate(
        [("1581F5FKD229400A01", 400, 250, 85.0), ("CHEdrone0000042", -900, -300, 30.0)]
    ):
        lat, lon = offset_latlon(*home, e, n)
        truth[uid] = {"lat": lat, "lon": lon, "height_m": h}
        if k == 0:  # BLE: one message per advert
            lines += [ble(encode_basic(uid), 1), ble(encode_location(lat, lon, h, 7.5, 225), 2)]
            lines.append(ble(encode_system(lat - 0.001, lon), 3))
        else:  # WiFi beacon with a message pack
            msgs = [encode_basic(uid, ua_type=2), encode_location(lat, lon, h, 70.0, 90)]
            lines.append(wifi_pack([*msgs, encode_operator("CHE87ab-OPERATOR")], 7))
    lines.append("not hex at all")
    return lines, {"home": home, "drones": truth}


def demo(seed: int = 1) -> dict:
    lines, truth = simulate()
    res = track(lines, truth["home"])
    ok = len(res["drones"]) == 2
    for d in res["drones"]:
        t = truth["drones"].get(d["uas_id"])
        ok = ok and t is not None and abs(d["last"]["lat"] - t["lat"]) < 1e-6
        ok = ok and abs(d["last"]["height_m"] - t["height_m"]) <= 0.5
    res["ok"] = bool(ok)
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    home = None
    if opts.get("home"):
        lat, lon = str(opts["home"]).split(":")
        home = (float(lat), float(lon))
    return track(Path(path).read_text().splitlines(), home)
