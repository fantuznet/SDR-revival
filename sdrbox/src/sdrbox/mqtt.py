"""MQTT: the box tells a broker what it does and hears, and Home Assistant shows it.

Most programs for a home speak MQTT: Home Assistant, Node-RED, openHAB, Grafana (through
Telegraf). Each connects to one broker, often Mosquitto. In the stations file::

    mqtt:
      host: 192.168.1.10                          # the broker
      port: 1883                                  # 8883 with tls
      user: sdrbox
      password_file: /etc/sdrbox/mqtt-password    # the password alone, in one line
      tls: false                                  # true: encrypted, certificate checked
      ca_file: /etc/sdrbox/broker-ca.pem          # for a certificate of your own
      topic: sdrbox                               # the first part of every topic
      name: attic                                 # of this box; its host name otherwise
      home_assistant: true                        # let Home Assistant find it by itself
      decodes: [ism, aprs]                        # live decodes too: ism adsb ais aprs ham
      openwebrx: openwebrx                        # read what OpenWebRX+ decodes, see below

What the box sends, with `sdrbox/attic` in front:

    online              online or offline (the broker says offline when the box is gone)
    station/<name>      {"state": "running", "radio": ..., "frequency_hz": ...}
    radio/<name>        {"connected": true, "station": ..., "trouble": ...}
    health              {"problem": false, "failed": 0, "warnings": 1, "list": [...]}
    traffic             {"messages": 1234, "stations": {...}} since the start
    sensor/<name>       the readings of a wireless sensor (rtl_433), in the panel's units
    event               a new problem, one that is solved, a rule of the station that fired
    decode/<kind>       each decode of the kinds in `decodes`

The box only tells. Nothing that arrives by MQTT starts, stops or changes anything here.

`openwebrx:` is the topic that OpenWebRX+ reports its decodes on (its Settings, "Spotting
and reporting"). They come into the message log as if a decoder of the box had made them,
of a station named OpenWebRX+ (owrxdecodes.py).

    sdrbox mqtt test     connect, send a test message, say what OpenWebRX+ reports
    sdrbox mqtt show     every topic and what it would hold, without a connection
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import secrets
import ssl
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__, owrxdecodes, sensors
from .mqttclient import Client, Message, check_topic
from .paths import native

KEYS = {
    "host", "port", "user", "password_file", "tls", "ca_file", "topic", "name",
    "home_assistant", "decodes", "openwebrx",
}  # fmt: skip
# Pagers and calls are other people's words: they stay on the box.
LIVE_KINDS = ("ism", "adsb", "ais", "aprs", "ham")
OWRX_STATION = "OpenWebRX+"
DISCOVERY = "homeassistant"
LOOK_S = 15.0  # between two looks at the stations and radios
TRAFFIC_S = 60.0
SENSOR_S = 60.0  # the same readings again after this long, so that they do not expire
SENSOR_GONE_S = 3600  # Home Assistant shows a sensor as unavailable then
SENSOR_FRESH_S = 900.0  # younger readings are sent again to one that just connected
MIN_HEARD = 3  # a sensor without a name is announced from here on
MAX_SENSORS = 500  # remembered
MAX_ANNOUNCED = 200  # in Home Assistant
MAX_LIST = 50  # problems in the health message
MAX_SENDERS = 20_000
LATE_S = 120.0  # without a connection, until the health check says so
OWRX_RATE, OWRX_BURST = 50.0, 1000.0  # decodes a second that are kept
LIVE_RATE, LIVE_BURST = 20.0, 200.0
URL = "https://github.com/fantuznet/sdr-revival"


class MqttConfigError(ValueError):
    pass


@dataclass
class Settings:
    host: str
    port: int = 1883
    user: str | None = None
    password_file: str | None = None
    tls: bool = False
    ca_file: str | None = None
    topic: str = "sdrbox"
    name: str = ""
    home_assistant: bool = True
    decodes: list[str] = field(default_factory=list)
    openwebrx: str | None = None

    @property
    def box(self) -> str:
        return slug(self.name)

    @property
    def base(self) -> str:
        return f"{self.topic}/{self.box}"

    def password(self) -> str | None:
        if not self.password_file:
            return None
        return native(self.password_file).read_text(encoding="utf-8").strip()

    def context(self) -> ssl.SSLContext | None:
        if not self.tls:
            return None
        return ssl.create_default_context(
            cafile=str(native(self.ca_file)) if self.ca_file else None
        )


def slug(text: str) -> str:
    """A name as part of a topic and of an id in Home Assistant: the same name always gives
    the same one, and two names never share one."""
    plain = re.sub(r"[^a-z0-9_]+", "-", text.lower()).strip("-")[:40]
    if plain == text:
        return plain
    mark = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:5]
    return f"{plain}-{mark}" if plain else mark


def _word(raw: dict, key: str, default: str | None = None) -> str | None:
    value = raw.get(key, default)
    if value is None or (isinstance(value, str) and value.strip()):
        return value.strip() if value else None
    raise MqttConfigError(f"mqtt.{key}: a text")


def _topic(raw: dict, key: str, default: str | None = None) -> str | None:
    topic = _word(raw, key, default)
    if topic is None:
        return None
    try:
        check_topic(topic)
    except ValueError as exc:
        raise MqttConfigError(f"mqtt.{key}: {exc}") from None
    if topic.startswith(("/", "$")) or topic.endswith("/") or "//" in topic or len(topic) > 100:
        raise MqttConfigError(f"mqtt.{key}: a topic like sdrbox or home/radio")
    return topic


def _is_host(text: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9._-]{1,253}", text):
        return True
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def parse(raw: Any) -> Settings | None:
    """The `mqtt:` section, or None when it is absent or empty."""
    import platform

    if not raw:
        return None
    if not isinstance(raw, dict):
        raise MqttConfigError("mqtt: must be a mapping with at least `host`")
    if "password" in raw:
        raise MqttConfigError("mqtt: put the password into a file and name it in password_file")
    if unknown := sorted(map(str, set(raw) - KEYS)):
        raise MqttConfigError(f"mqtt: unknown key(s) {', '.join(unknown)}")
    host = _word(raw, "host")
    if host is None or not _is_host(host):
        raise MqttConfigError(
            "mqtt.host: the broker's name or address alone, such as 192.168.1.10 (the port "
            "goes into `port`)"
        )
    for key in ("tls", "home_assistant"):
        if not isinstance(raw.get(key, False), bool):
            raise MqttConfigError(f"mqtt.{key}: true or false")
    tls = raw.get("tls", False)
    port = raw.get("port", 8883 if tls else 1883)
    if type(port) is not int or not 0 < port < 65536:
        raise MqttConfigError("mqtt.port: a number from 1 to 65535")
    if raw.get("ca_file") and not tls:
        raise MqttConfigError("mqtt.ca_file needs mqtt.tls: true")
    if raw.get("password_file") and not raw.get("user"):
        raise MqttConfigError("mqtt.password_file needs mqtt.user")
    decodes = raw.get("decodes") or []
    if not isinstance(decodes, list) or any(k not in LIVE_KINDS for k in decodes):
        raise MqttConfigError(f"mqtt.decodes: a list of {', '.join(LIVE_KINDS)}")
    s = Settings(
        host=host,
        port=port,
        user=_word(raw, "user"),
        password_file=_word(raw, "password_file"),
        tls=tls,
        ca_file=_word(raw, "ca_file"),
        topic=_topic(raw, "topic", "sdrbox") or "sdrbox",
        name=(_word(raw, "name") or platform.node() or "sdrbox")[:60],
        home_assistant=raw.get("home_assistant", True),
        decodes=list(dict.fromkeys(decodes)),
        openwebrx=_topic(raw, "openwebrx"),
    )
    if s.openwebrx in (s.topic, s.base):
        raise MqttConfigError("mqtt.openwebrx and mqtt.topic must differ")
    return s


class Budget:
    """So many in a second, a few more at once."""

    def __init__(self, rate: float, burst: float, tick: Callable[[], float] = time.monotonic):
        self.rate, self.burst, self.tick = rate, burst, tick
        self.left, self.at = burst, tick()
        self.refused = 0

    def take(self) -> bool:
        now = self.tick()
        self.left = min(self.burst, self.left + (now - self.at) * self.rate)
        self.at = now
        if self.left < 1:
            self.refused += 1
            return False
        self.left -= 1
        return True


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# -- Home Assistant ------------------------------------------------------------------

# metric of the Sensors panel -> (device class, unit, state class), the words of Home
# Assistant's sensor integration.
CLASSES: dict[str, tuple[str | None, str | None, str | None]] = {
    "temp": ("temperature", "°C", "measurement"),
    "temp2": ("temperature", "°C", "measurement"),
    "humidity": ("humidity", "%", "measurement"),
    "pressure": ("atmospheric_pressure", "hPa", "measurement"),
    "wind": ("wind_speed", "km/h", "measurement"),
    "gust": ("wind_speed", "km/h", "measurement"),
    "wind_dir": (None, "°", None),  # the average of two directions means nothing
    "rain": ("precipitation", "mm", "total_increasing"),
    "rain_rate": ("precipitation_intensity", "mm/h", "measurement"),
    "uv": (None, None, "measurement"),
    "light": ("illuminance", "lx", "measurement"),
    "moisture": ("moisture", "%", "measurement"),
    "power": ("power", "W", "measurement"),
    "energy": ("energy", "kWh", "total_increasing"),
    "current": ("current", "A", "measurement"),
    "voltage": ("voltage", "V", "measurement"),
    "co2": ("carbon_dioxide", "ppm", "measurement"),
    "pm25": ("pm25", "µg/m³", "measurement"),
    "pm10": ("pm10", "µg/m³", "measurement"),
    "depth": ("distance", "cm", "measurement"),
    "battery_v": ("voltage", "V", "measurement"),
    "rssi": ("signal_strength", "dB", "measurement"),
    "snr": (None, "dB", "measurement"),
}
DIAGNOSTIC = {"battery_v", "rssi", "snr"}


def _some(**fields: Any) -> dict:
    return {k: v for k, v in fields.items() if v is not None}


def discovery_topic(device: str) -> str:
    return f"{DISCOVERY}/device/{device}/config"


def _origin() -> dict:
    return {"name": "sdrbox", "sw": __version__, "url": URL}


def box_id(s: Settings) -> str:
    return f"sdrbox-{s.box}"


def box_parts(s: Settings, stations: Iterable[str], radios: Iterable[str]) -> dict[str, dict]:
    """What Home Assistant shows of the box itself."""
    me, base = box_id(s), s.base
    parts: dict[str, dict] = {
        "problem": {
            "p": "binary_sensor",
            "name": "Problem",
            "device_class": "problem",
            "state_topic": f"{base}/health",
            "value_template": "{{ 'ON' if value_json.problem else 'OFF' }}",
            "json_attributes_topic": f"{base}/health",
        },
        "messages": {
            "p": "sensor",
            "name": "Messages",
            "icon": "mdi:radio-tower",
            "state_class": "total_increasing",
            "state_topic": f"{base}/traffic",
            "value_template": "{{ value_json.messages }}",
            "json_attributes_topic": f"{base}/traffic",
        },
        "event": {
            "p": "event",
            "name": "Event",
            "icon": "mdi:bell-outline",
            "event_types": ["problem", "solved", "rule"],
            "state_topic": f"{base}/event",
        },
    }
    for name in stations:
        topic = f"{base}/station/{slug(name)}"
        parts[f"station-{slug(name)}"] = {
            "p": "binary_sensor",
            "name": f"Station {name}",
            "device_class": "running",
            "state_topic": topic,
            "value_template": "{{ 'ON' if value_json.state == 'running' else 'OFF' }}",
            "json_attributes_topic": topic,
        }
    for name in radios:
        topic = f"{base}/radio/{slug(name)}"
        parts[f"radio-{slug(name)}"] = {
            "p": "binary_sensor",
            "name": f"Radio {name}",
            "device_class": "connectivity",
            "entity_category": "diagnostic",
            "state_topic": topic,
            "value_template": "{{ 'ON' if value_json.connected else 'OFF' }}",
            "json_attributes_topic": topic,
        }
    for key, part in parts.items():
        part["unique_id"] = f"{me}-{key}"
    return parts


def sensor_parts(s: Settings, sensor: Sensor) -> dict[str, dict]:
    device = f"{box_id(s)}-{sensor.slug}"
    parts: dict[str, dict] = {}
    for metric in sensors.METRICS:
        if metric not in sensor.values:
            continue
        kind, unit, state = CLASSES[metric]
        parts[metric] = {
            "p": "sensor",
            "unique_id": f"{device}-{metric}",
            "value_template": f"{{{{ value_json.{metric} | default('None') }}}}",
            "expire_after": SENSOR_GONE_S,
            **_some(
                name=sensors.METRICS[metric][0],
                device_class=kind,
                unit_of_measurement=unit,
                state_class=state,
                entity_category="diagnostic" if metric in DIAGNOSTIC else None,
                enabled_by_default=False if metric in ("rssi", "snr") else None,
            ),
        }
    if sensor.battery is not None:
        parts["battery"] = {
            "p": "binary_sensor",
            "unique_id": f"{device}-battery",
            "name": "Battery",
            "device_class": "battery",
            "entity_category": "diagnostic",
            "value_template": "{{ 'ON' if value_json.battery == 'low' else 'OFF' }}",
            "expire_after": SENSOR_GONE_S,
        }
    return parts


def discovery(s: Settings, device: dict, parts: dict[str, dict], gone: Iterable[tuple] = (),
              **shared: Any) -> dict:  # fmt: skip
    """The message that makes Home Assistant (2024.11 or newer) show a device. A part in
    `gone` was there before: with nothing but its platform, it is taken away."""
    return {
        "device": device,
        "origin": _origin(),
        "components": {**parts, **{key: {"p": platform} for key, platform in gone}},
        "availability_topic": f"{s.base}/online",
        **shared,
    }


# -- what the box says ---------------------------------------------------------------


@dataclass
class Sensor:
    """One wireless sensor, as in the Sensors panel."""

    key: str
    slug: str
    model: str
    heard: int = 0
    last: float = 0.0
    values: dict[str, tuple[float, float]] = field(default_factory=dict)  # metric: (value, when)
    battery: str | None = None
    id: Any = None
    channel: Any = None
    tpms: bool = False
    sent: float = 0.0
    said: dict | None = None

    def add(self, data: dict, at: float) -> bool:
        """False for a repeat of the same burst."""
        if at - self.last < sensors.REPEAT_S and self.heard:
            return False
        self.heard += 1
        self.last = max(self.last, at)
        for metric, value in sensors.readings(data).items():
            self.values[metric] = (value, at)
        battery = sensors.battery(data)
        self.battery = battery if battery is not None else self.battery
        self.tpms = sensors.is_tpms(data)
        return True

    def readings(self, now: float) -> dict[str, float]:
        """Some sensors send half of their readings in every other message."""
        return {m: v for m, (v, at) in self.values.items() if now - at < SENSOR_GONE_S}


class Teller:
    """Knows what was said last and says what changed. `say` takes a Message."""

    def __init__(
        self,
        s: Settings,
        say: Callable[[Message], None],
        snapshot: Callable[[], dict],
        names: Callable[[], dict] = dict,
        clock: Callable[[], float] = time.time,
    ):
        self.s, self.say, self.snapshot, self.names, self.clock = s, say, snapshot, names, clock
        self._lock = threading.RLock()
        self._kept: dict[str, str] = {}  # retained topic -> what it holds
        self._open: dict[tuple[str, str], dict] | None = None  # problems, None: not looked yet
        self._parts: dict[str, dict[str, str]] = {}  # device -> its parts -> their platform
        self._announced: dict[str, str] = {}  # device -> the message that announced it
        self.sensors: OrderedDict[str, Sensor] = OrderedDict()
        self.traffic: dict[str, int] = {}
        self._names: dict[str, dict] = {}
        self._live = Budget(LIVE_RATE, LIVE_BURST)

    # -- small steps ---------------------------------------------------------------
    def _keep(self, topic: str, value: Any) -> None:
        text = value if isinstance(value, str) else _json(value)
        if self._kept.get(topic) != text:
            self._kept[topic] = text
            self.say(Message(f"{self.s.base}/{topic}", text.encode(), True))

    def _forget(self, topic: str) -> None:
        """An empty retained message makes the broker forget the topic."""
        self._kept.pop(topic, None)
        self.say(Message(f"{self.s.base}/{topic}", b"", True))

    def _event(self, kind: str, **more: Any) -> None:
        body = _json({"event_type": kind, "time": _iso(self.clock()), **more})
        self.say(Message(f"{self.s.base}/event", body.encode()))

    def _announce(self, device: str, body: dict | None) -> None:
        if not self.s.home_assistant:
            return
        text = "" if body is None else _json(body)
        if self._announced.get(device, "") != text:
            self._announced[device] = text
            self.say(Message(discovery_topic(device), text.encode()))

    # -- stations and radios -----------------------------------------------------------
    def look(self) -> None:
        """The stations and radios as they are now."""
        snap = self.snapshot()
        topics: dict[str, dict] = {}
        for st in snap["stations"]:
            topics[f"station/{slug(st['name'])}"] = {
                "name": st["name"],
                "state": st["state"],
                "radio": st["device"],
                "frequency_hz": st["freq"],
                "decoder": st["decoder"],
            }
        for d in snap["devices"]:
            topics[f"radio/{slug(d['name'])}"] = {
                "name": d["name"],
                "connected": bool(d["present"]),
                "driver": d["driver"],
                "station": d["active"],
                "trouble": d["trouble"] or d["problem"],
            }
        with self._lock:
            self._names = self.names()
            old = [
                t for t in self._kept if t.startswith(("station/", "radio/")) and t not in topics
            ]
            parts = box_parts(
                self.s,
                [x["name"] for x in snap["stations"]],
                [x["name"] for x in snap["devices"]],
            )
            me = box_id(self.s)
            device = {
                "identifiers": [me],
                "name": f"SDR box {self.s.name}",
                "manufacturer": "sdrbox",
                "model": "Radio receiver",
                "sw_version": __version__,
            }
            self._device(me, device, parts)
            for topic, body in topics.items():
                self._keep(topic, body)
            for topic in old:
                self._forget(topic)
            for sensor in list(self.sensors.values()):
                self._show(sensor)

    def _device(self, me: str, device: dict, parts: dict[str, dict], **shared: Any) -> None:
        before = self._parts.get(me, {})
        gone = [(k, p) for k, p in before.items() if k not in parts]
        self._parts[me] = {k: p["p"] for k, p in parts.items()} | dict(gone)
        self._announce(me, discovery(self.s, device, parts, gone, **shared))

    # -- health and rules ----------------------------------------------------------------
    def health(self, results: list[dict]) -> None:
        now = {
            (r["device"], r["check"]): r
            for r in results
            if r["status"] in ("WARN", "FAIL") and r["check"] != "mqtt"
        }
        with self._lock:
            before, self._open = self._open, now
            rows = [
                {k: r[k] for k in ("device", "check", "status", "detail")} for r in now.values()
            ]
            rows.sort(key=lambda r: (r["status"], r["device"], r["check"]))
            failed = sum(r["status"] == "FAIL" for r in rows)
            self._keep(
                "health",
                {
                    "problem": failed > 0,
                    "failed": failed,
                    "warnings": len(rows) - failed,
                    "list": rows[:MAX_LIST],
                },
            )
            if before is None:
                return  # what was there at the start is no news
            for key, r in now.items():
                if key not in before or before[key]["status"] != r["status"]:
                    self._event("problem", **{k: r[k] for k in ("device", "check", "status",
                                                                "detail")})  # fmt: skip
            for key in before:
                if key not in now:
                    self._event("solved", device=key[0], check=key[1])

    def rule(self, rule: str, station: str | None, ident: str, text: str) -> None:
        with self._lock:
            self._event("rule", rule=rule, station=station, ident=ident, text=text)

    # -- decodes -----------------------------------------------------------------------
    def decoded(self, item: dict) -> None:
        meta = item.get("meta") or {}
        kind, station = meta.get("kind"), item.get("station") or ""
        with self._lock:
            self.traffic[station] = self.traffic.get(station, 0) + 1
            if kind == "ism":
                self.heard(item["data"], item["received"])
            if kind in self.s.decodes and self._live.take():
                body = {
                    "time": _iso(item["received"]),
                    "station": station,
                    **_some(ident=meta.get("ident"), label=meta.get("label")),
                    "data": item["data"],
                }
                self.say(Message(f"{self.s.base}/decode/{kind}", _json(body).encode()))

    def tell_traffic(self) -> None:
        with self._lock:
            self._keep(
                "traffic",
                {"messages": sum(self.traffic.values()), "stations": dict(self.traffic)},
            )

    # -- sensors -----------------------------------------------------------------------
    def heard(self, data: dict, at: float, tell: bool = True) -> None:
        with self._lock:
            key = sensors.sensor_key(data)[:200]
            sensor = self.sensors.pop(key, None) or Sensor(
                key, slug(key), str(data.get("model") or "?"),
                id=data.get("id"), channel=data.get("channel"),
            )  # fmt: skip
            self.sensors[key] = sensor
            while len(self.sensors) > MAX_SENSORS:
                _, old = self.sensors.popitem(last=False)
                self._hide(old)
            if sensor.add(data, at) and tell:
                self._show(sensor)

    def _wanted(self, sensor: Sensor) -> bool:
        meta = self._names.get(sensor.key) or {}
        if meta.get("hidden") or not (sensor.values or sensor.battery):
            return False
        return bool(meta.get("name")) or (sensor.heard >= MIN_HEARD and not sensor.tpms)

    def _sensor_device(self, sensor: Sensor) -> str:
        return f"{box_id(self.s)}-{sensor.slug}"

    def _hide(self, sensor: Sensor) -> None:
        me = self._sensor_device(sensor)
        if me in self._parts:
            del self._parts[me]
            self._announce(me, None)
            self._announced.pop(me, None)
        sensor.said = None

    def _show(self, sensor: Sensor) -> None:
        me = self._sensor_device(sensor)
        if not self._wanted(sensor) or (me not in self._parts and len(self._parts) > MAX_ANNOUNCED):
            self._hide(sensor)
            return
        now = self.clock()
        name = (self._names.get(sensor.key) or {}).get("name") or sensor.key.replace("/", " ")
        device = {
            "identifiers": [me],
            "name": name,
            "model": sensor.model,
            "via_device": box_id(self.s),
        }
        topic = f"{self.s.base}/sensor/{sensor.slug}"
        self._device(me, device, sensor_parts(self.s, sensor), state_topic=topic)
        values = {"name": name, "battery": sensor.battery, **sensor.readings(now)}
        fresh = now - sensor.last < SENSOR_S
        if not fresh or (sensor.said == values and now - sensor.sent < SENSOR_S):
            return
        self._say_sensor(sensor, values, now)

    def _say_sensor(self, sensor: Sensor, values: dict, now: float) -> None:
        sensor.said, sensor.sent = values, now
        body = {
            **values,
            "model": sensor.model,
            **_some(id=sensor.id, channel=sensor.channel),
            "time": _iso(sensor.last),
        }
        self.say(Message(f"{self.s.base}/sensor/{sensor.slug}", _json(body).encode()))

    # -- a new connection ----------------------------------------------------------------
    def greet(self) -> list[Message]:
        """All that the broker and Home Assistant should know, from what was said before."""
        with self._lock:
            out = [Message(f"{self.s.base}/online", b"online", True)]
            out += self.introduce()
            out += [
                Message(f"{self.s.base}/{t}", text.encode(), True) for t, text in self._kept.items()
            ]
            return out + self._recent()

    def introduce(self) -> list[Message]:
        """The devices again, for a Home Assistant that has just started."""
        with self._lock:
            return [
                Message(discovery_topic(d), text.encode())
                for d, text in self._announced.items()
                if text
            ]

    def _recent(self) -> list[Message]:
        out: list[Message] = []
        now, say = self.clock(), self.say
        self.say = out.append
        try:
            for sensor in self.sensors.values():
                if sensor.said and now - sensor.last < SENSOR_FRESH_S:
                    self._say_sensor(sensor, sensor.said, now)
        finally:
            self.say = say
        return out

    def born(self) -> list[Message]:
        """Home Assistant started: it asks for the devices, and kept no reading."""
        with self._lock:
            return self.introduce() + self._recent()


# -- what OpenWebRX+ says ------------------------------------------------------------


class Listener:
    """Puts what OpenWebRX+ reports into the feed and the message log of this box."""

    def __init__(
        self,
        topic: str,
        publish: Callable[..., None],
        clock: Callable[[], float] = time.time,
        tick: Callable[[], float] = time.monotonic,
    ):
        self.topic, self.publish, self.clock, self.tick = topic, publish, clock, tick
        self.modes: dict[str, dict] = {}  # mode -> how many, and when the last one came
        self.odd = 0  # of a known mode, but not to be understood
        self._budget = Budget(OWRX_RATE, OWRX_BURST, tick)
        self._last: OrderedDict[tuple[str, str], float] = OrderedDict()

    def take(self, m: Message) -> None:
        got = owrxdecodes.parse(m.topic, self.topic, m.payload)
        if got is None or m.retain:  # a kept message is an old one
            return
        mode, report = got
        data = owrxdecodes.convert(mode, report)
        if data is None:
            self.odd += 1
            return
        now = self.clock()
        count = self.modes.setdefault(mode, {"count": 0, "last": 0.0})
        count["count"] += 1
        count["last"] = now
        if self._too_soon(mode, data) or not self._budget.take():
            return
        self.publish(OWRX_STATION, data, owrxdecodes.when(mode, report, now))

    def _too_soon(self, mode: str, data: dict) -> bool:
        gap, who = owrxdecodes.EVERY_S.get(mode), owrxdecodes.who(data)
        if gap is None or not who:
            return False
        key, now = (mode, who), self.tick()
        if key in self._last and now - self._last[key] < gap:
            return True
        self._last.pop(key, None)
        self._last[key] = now
        while len(self._last) > MAX_SENDERS:
            self._last.popitem(last=False)
        return False

    def status(self) -> dict:
        return {
            "topic": self.topic,
            "modes": dict(sorted(self.modes.items())),
            "odd": self.odd,
            "too_many": self._budget.refused,
        }


# -- putting it together -------------------------------------------------------------


def connect(
    s: Settings,
    on_message: Callable[[Message], Any] | None,
    greet: Callable[[], Iterable[Message]] | None = None,
    subscribe: Iterable[str] = (),
    will: bool = True,
    **more: Any,
) -> Client:
    return Client(
        s.host,
        s.port,
        client_id=f"sdrbox-{s.box}"[:50] + "-" + secrets.token_hex(3),
        user=s.user,
        password=s.password(),
        tls=s.context(),
        will=Message(f"{s.base}/online", b"offline", True) if will else None,
        subscribe=subscribe,
        on_message=on_message,
        greet=greet,
        **more,
    )


class Service:
    """The client, the two that use it, and the thread that looks at the box."""

    def __init__(self, s: Settings, manager: Any, names: Callable[[], dict] = dict, **more: Any):
        self.s, self.manager = s, manager
        self.listener = Listener(s.openwebrx, manager.publish) if s.openwebrx else None
        self.birth = f"{DISCOVERY}/status"
        topics = [f"{s.openwebrx}/+"] if s.openwebrx else []
        if s.home_assistant:
            topics.append(self.birth)
        self.teller = Teller(s, self._say, manager.snapshot, names)
        self.client = connect(s, self._message, self.teller.greet, topics, **more)
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def _say(self, m: Message) -> None:
        self.client.publish(*m)

    def _message(self, m: Message) -> None:
        if m.topic == self.birth:
            if m.payload == b"online" and not m.retain:
                for x in self.teller.born():
                    self._say(x)
        elif self.listener is not None:
            self.listener.take(m)

    def attach(self) -> None:
        for event in ("started", "stopped", "reloaded"):
            self.manager.subscribe(event, lambda **_: self._wake.set())
        self.manager.subscribe("health", self.teller.health)
        self.manager.subscribe("rule", self.teller.rule)
        self.manager.subscribe("decoded", self.teller.decoded)
        self.manager.health_checks.append(self.check)

    def start(self) -> None:
        self.client.start()
        self._thread = threading.Thread(target=self._run, name="mqtt-state", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self.client.stop([Message(f"{self.s.base}/online", b"offline", True)])
        if self._thread:
            self._thread.join(3)

    def _run(self) -> None:
        self._remember()
        told = 0.0
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.teller.look()
                if time.monotonic() - told > TRAFFIC_S or not told:
                    self.teller.tell_traffic()
                    told = time.monotonic()
                self._over()
            except Exception as exc:  # one bad look must not end the reports
                self._fault(exc)
            self._wake.wait(LOOK_S)

    def _fault(self, exc: Exception) -> None:
        if (faults := getattr(self.manager, "faults", None)) is not None:
            faults.add("mqtt", "the state of the box cannot be read", exc)

    def _over(self) -> None:
        if (faults := getattr(self.manager, "faults", None)) is not None:
            faults.over("mqtt")

    def _remember(self) -> None:
        """The sensors of the last day, so that a restart does not lose them."""
        store = getattr(self.manager, "message_store", None)
        if store is None:
            return
        try:
            rows = store.rows("ism", time.time() - 86400, newest=True, limit=20_000)
            for ts, _station, _ident, _label, raw in reversed(rows):
                self.teller.heard(json.loads(raw), ts, tell=False)
        except Exception as exc:
            self._fault(exc)

    def check(self) -> list:
        from .health import Result

        c = self.client
        if c.connected or time.time() - c.since < LATE_S:
            return []
        return [Result("sdrbox", "mqtt", "WARN", f"no connection to the MQTT broker: {c.error}")]

    def status(self) -> dict:
        c, t = self.client, self.teller
        return {
            "broker": f"{c.host}:{c.port}",
            "tls": self.s.tls,
            "connected": c.connected,
            "since": c.since,
            "error": c.error,
            "topic": self.s.base,
            "sent": c.sent,
            "dropped": c.dropped,
            "home_assistant": self.s.home_assistant,
            "sensors": max(0, len(t._parts) - (box_id(self.s) in t._parts)),
            "decodes": self.s.decodes,
            "openwebrx": self.listener.status() if self.listener else None,
        }


def make_extension(args, config, manager):
    from .extensions import Extension
    from .userdata import JsonFile, default_file

    s = parse((getattr(config, "sections", None) or {}).get("mqtt"))
    if s is None or getattr(getattr(manager, "settings", None), "demo", False):
        return None
    names = JsonFile(default_file("sensors.json", getattr(args, "sensor_names", None)))
    service = Service(s, manager, names.load)

    class Mqtt(Extension):
        name = "mqtt"
        script = "mqtt.js"
        page = "system"

        def attach(self, manager: Any) -> None:
            service.attach()

        def start(self) -> None:
            service.start()

        def stop(self) -> None:
            service.stop()

        def status(self) -> dict | None:
            return service.status()

    return Mqtt()


# -- commands ------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("mqtt", help="MQTT and Home Assistant: test the broker, show the topics")
    psub = p.add_subparsers(dest="mqtt_cmd", required=True)
    t = psub.add_parser("test", help="connect to the broker and send a test message")
    t.add_argument(
        "--listen",
        type=float,
        default=0,
        metavar="SECONDS",
        help="then say what OpenWebRX+ reports for so long (up to 600)",
    )
    t.set_defaults(func=cmd_test)
    w = psub.add_parser("show", help="every topic and what it would hold, without a connection")
    w.set_defaults(func=cmd_show)


def _settings(args, out) -> tuple[Any, Settings] | None:
    from . import config as cfg

    try:
        conf = cfg.load(Path(args.config))
        s = parse(conf.sections.get("mqtt"))
    except (OSError, cfg.ConfigError, MqttConfigError) as exc:
        out.write(f"error: {exc}\n")
        return None
    if s is None:
        out.write(f"no `mqtt:` section in {args.config} (see docs/home-assistant.md)\n")
        return None
    return conf, s


def cmd_test(args, out=sys.stdout) -> int:
    if (got := _settings(args, out)) is None:
        return 2
    s = got[1]
    listen = min(600.0, max(0.0, args.listen))
    if listen and not s.openwebrx:
        out.write("error: --listen needs `openwebrx:` in the mqtt: section\n")
        return 2
    said, echo = threading.Event(), threading.Event()
    ear = Listener(s.openwebrx or "-", lambda *_: None)

    def greet() -> list[Message]:
        said.set()
        return [
            Message(f"{s.base}/test", _json({"text": "test", "time": _iso(time.time())}).encode())
        ]

    def on_message(m: Message) -> None:
        if m.topic == f"{s.base}/test":
            echo.set()
        else:
            ear.take(m)

    topics = [f"{s.base}/test", *([f"{s.openwebrx}/+"] if s.openwebrx else [])]
    try:
        client = connect(s, on_message, greet, topics, will=False, waits=(30.0,))
    except (OSError, ValueError) as exc:  # the password or the certificate file
        out.write(f"error: {exc}\n")
        return 1
    client.start()
    try:
        end = time.monotonic() + 12
        while not said.is_set() and not client.error and time.monotonic() < end:
            said.wait(0.1)
        if not said.is_set():
            out.write(f"error: {client.error or 'no answer from the broker'}\n")
            return 1
        out.write(f"connected to {s.host}:{s.port}{' (encrypted)' if s.tls else ''}\n")
        if not echo.wait(5):
            why = client.error or "the broker's rules may not let this user write or read there"
            out.write(f"error: the test message on {s.base}/test did not come back: {why}\n")
            return 1
        out.write(f"the test message on {s.base}/test came back\n")
        if listen:
            out.write(f"listening on {s.openwebrx}/+ for {listen:.0f} s ...\n")
            said.clear()
            end = time.monotonic() + listen
            while client.connected and time.monotonic() < end:
                said.wait(0.2)
            for mode, n in sorted(ear.modes.items()):
                out.write(f"  {mode}: {n['count']}\n")
            if not ear.modes:
                out.write("  nothing. OpenWebRX+ reports only while it decodes something.\n")
    finally:
        client.stop()
    return 0


def cmd_show(args, out=sys.stdout) -> int:
    from .userdata import JsonFile, box_file

    if (got := _settings(args, out)) is None:
        return 2
    conf, s = got
    said: list[Message] = [Message(f"{s.base}/online", b"online", True)]

    def snapshot() -> dict:
        return {
            "stations": [
                {"name": x.name, "state": "stopped", "device": x.device, "freq": x.freq,
                 "decoder": x.decoder}
                for x in conf.stations.values()
            ],
            "devices": [
                {"name": n, "present": False, "driver": d.match.get("driver") or "",
                 "active": None, "trouble": None, "problem": None}
                for n, d in conf.devices.items()
            ],
        }  # fmt: skip

    teller = Teller(s, said.append, snapshot, JsonFile(box_file("sensors.json")).load)
    teller.look()
    teller.health([])
    teller.tell_traffic()
    for m in said:
        out.write(f"{m.topic}{' (kept)' if m.retain else ''}\n    {m.payload.decode()}\n")
    out.write(
        f"\nWhile sdrbox runs also: {s.base}/sensor/<name>, {s.base}/event"
        + "".join(f", {s.base}/decode/{k}" for k in s.decodes)
        + f"\nIt reads: {', '.join(t for t in (s.openwebrx and s.openwebrx + '/+', s.home_assistant and DISCOVERY + '/status') if t) or 'nothing'}\n"
    )
    return 0
