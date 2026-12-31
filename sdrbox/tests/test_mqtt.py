"""What the box says by MQTT, what Home Assistant gets, and what comes in from OpenWebRX+."""

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mqttbroker import Broker, until
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.mqttclient import Message
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import mqtt, sensors

REPORTS = json.loads((Path(__file__).parent / "data/openwebrx-mqtt.json").read_text())
STATIONS = {
    "stations": [
        {"name": "adsb", "state": "running", "device": "stick", "freq": 1090e6, "decoder": "readsb"},
        {"name": "Wetter 868", "state": "stopped", "device": "stick", "freq": 868.3e6,
         "decoder": "rtl_433"},
    ],
    "devices": [
        {"name": "stick", "present": True, "driver": "rtlsdr", "active": "adsb", "trouble": None,
         "problem": None},
    ],
}  # fmt: skip
THERMO = {"model": "Acurite-606TX", "id": 7, "temperature_C": 4.5, "battery_ok": 1}


def settings(**more) -> mqtt.Settings:
    return mqtt.parse({"host": "192.0.2.1", "name": "attic", **more})


class Said(list):
    def topics(self) -> list[str]:
        return [m.topic for m in self]

    def last(self, topic: str):
        payload = next(m.payload for m in reversed(self) if m.topic == topic)
        return json.loads(payload) if payload else None


def teller(now=1000.0, names=dict, **more):
    said, clock = Said(), SimpleNamespace(now=now)
    snap = json.loads(json.dumps(STATIONS))
    t = mqtt.Teller(settings(**more), said.append, lambda: snap, names, lambda: clock.now)
    return t, said, clock, snap


# -- the section -----------------------------------------------------------------------


def test_the_section_is_checked():
    assert mqtt.parse(None) is None and mqtt.parse({}) is None
    s = mqtt.parse({"host": "broker.local"})
    assert (s.port, s.topic, s.home_assistant, s.openwebrx) == (1883, "sdrbox", True, None)
    assert mqtt.parse({"host": "b", "tls": True}).port == 8883
    assert settings(topic="home/radio").base == "home/radio/attic"


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        ([], None),
        ("x", "mapping"),
        ({"port": 1}, "mqtt.host"),
        ({"host": "mqtt://b"}, "mqtt.host"),
        ({"host": "b:1883"}, "mqtt.host"),
        ({"host": "b", "port": "1883"}, "mqtt.port"),
        ({"host": "b", "port": True}, "mqtt.port"),
        ({"host": "b", "password": "x"}, "password_file"),
        ({"host": "b", "password_file": "/x"}, "mqtt.user"),
        ({"host": "b", "ca_file": "/x"}, "mqtt.tls"),
        ({"host": "b", "tls": "yes"}, "mqtt.tls"),
        ({"host": "b", "topic": "a/#"}, "mqtt.topic"),
        ({"host": "b", "topic": "/a"}, "mqtt.topic"),
        ({"host": "b", "topic": 5}, "mqtt.topic"),
        ({"host": "b", "openwebrx": "sdrbox"}, "must differ"),
        ({"host": "b", "decodes": ["pager"]}, "mqtt.decodes"),
        ({"host": "b", "decodes": "ism"}, "mqtt.decodes"),
        ({"host": "b", "topik": "x"}, "topik"),
    ],
)
def test_mistakes_are_named(raw, words):
    if words is None:
        assert mqtt.parse(raw) is None
        return
    with pytest.raises(mqtt.MqttConfigError, match=words.replace(".", r"\.")):
        mqtt.parse(raw)


def test_a_mistake_is_found_when_the_stations_file_is_read():
    with pytest.raises(cfg.ConfigError, match=r"mqtt\.host"):
        cfg.parse({"mqtt": {"port": 1883}})


def test_names_become_topics_that_never_clash():
    assert mqtt.slug("adsb") == "adsb"
    odd = ["Wetter 868", "wetter-868", "Wetter-868", "wetter/868", "Küche", "kche", "+/#", "雨"]
    slugs = [mqtt.slug(x) for x in odd]
    assert len(set(slugs)) == len(odd)
    assert all(__import__("re").fullmatch(r"[a-z0-9_-]+", x) for x in slugs)


# -- the box -----------------------------------------------------------------------------


def test_stations_and_radios_are_told_once_and_again_when_they_change():
    t, said, _, snap = teller()
    t.look()
    base = "sdrbox/attic"
    assert said.last(f"{base}/station/adsb") == {
        "name": "adsb", "state": "running", "radio": "stick", "frequency_hz": 1090e6,
        "decoder": "readsb",
    }  # fmt: skip
    assert said.last(f"{base}/radio/stick")["connected"] is True
    assert all(m.retain for m in said if m.topic.startswith(base))
    n = len(said)
    t.look()
    assert len(said) == n  # nothing new, nothing said
    snap["devices"][0].update(present=False, active=None)
    snap["stations"][0]["state"] = "failed"
    t.look()
    assert sorted(said.topics()[n:]) == [f"{base}/radio/stick", f"{base}/station/adsb"]


def test_a_station_that_was_removed_is_forgotten():
    t, said, _, snap = teller()
    t.look()
    gone = mqtt.slug("Wetter 868")
    snap["stations"].pop()
    t.look()
    assert said[-1] == Message(f"sdrbox/attic/station/{gone}", b"", True)
    parts = said.last(mqtt.discovery_topic("sdrbox-attic"))["components"]
    assert parts[f"station-{gone}"] == {"p": "binary_sensor"}  # Home Assistant drops it then
    assert not any(gone in m.topic for m in t.greet())


def test_problems_come_as_events_and_as_a_state():
    t, said, _, _ = teller()
    bad = {"device": "stick", "check": "usb", "status": "FAIL", "detail": "gone"}
    old = {"device": "box", "check": "disk", "status": "WARN", "detail": "90 %"}
    t.health([old, {"device": "a", "check": "b", "status": "PASS", "detail": ""}])
    topic = "sdrbox/attic/"
    assert said.topics() == [topic + "health"]  # there at the start: no event
    assert said.last(topic + "health") == {
        "problem": False, "failed": 0, "warnings": 1, "list": [old],
    }  # fmt: skip
    t.health([old, bad])
    event = said.last(topic + "event")
    assert (event["event_type"], event["device"], event["detail"]) == ("problem", "stick", "gone")
    assert said.last(topic + "health")["problem"] is True
    n = len(said)
    t.health([old, bad])
    assert len(said) == n
    t.health([old])
    assert said.last(topic + "event")["event_type"] == "solved"
    assert not any(m.retain for m in said if m.topic.endswith("event"))


def test_the_missing_broker_is_no_problem_to_tell_it():
    t, said, _, _ = teller()
    t.health([{"device": "sdrbox", "check": "mqtt", "status": "WARN", "detail": "away"}])
    assert said.last("sdrbox/attic/health")["warnings"] == 0


# -- sensors -------------------------------------------------------------------------------


def hear(t, clock, data, times=1, step=50.0):
    for _ in range(times):
        clock.now += step
        t.decoded({"station": "ism", "received": clock.now, "data": data, "meta": {"kind": "ism"}})


def test_a_sensor_is_shown_after_it_was_heard_a_few_times():
    t, said, clock, _ = teller()
    hear(t, clock, THERMO, 2)
    assert not said
    hear(t, clock, THERMO)
    name = mqtt.slug("Acurite-606TX/7")
    config = said.last(mqtt.discovery_topic(f"sdrbox-attic-{name}"))
    assert config["device"]["via_device"] == "sdrbox-attic"
    temp = config["components"]["temp"]
    assert (temp["device_class"], temp["unit_of_measurement"], temp["p"]) == (
        "temperature", "°C", "sensor",
    )  # fmt: skip
    assert config["components"]["battery"]["p"] == "binary_sensor"
    assert config["state_topic"] == f"sdrbox/attic/sensor/{name}"
    said_now = said.last(config["state_topic"])
    assert (said_now["temp"], said_now["battery"], said_now["id"]) == (4.5, "ok", 7)
    assert not said[-1].retain  # an old reading must not come back as a new one


def test_the_repeats_of_a_burst_count_once():
    t, said, clock, _ = teller()
    hear(t, clock, THERMO, 5, step=0.3)
    assert not said


def test_the_same_reading_is_said_once_a_minute():
    t, said, clock, _ = teller()
    hear(t, clock, THERMO, 3)
    n = len(said)
    hear(t, clock, THERMO, 1, step=20)
    assert len(said) == n
    hear(t, clock, THERMO, 1, step=45)
    assert len(said) == n + 1
    hear(t, clock, {**THERMO, "temperature_C": 5.0}, 1, step=20)
    assert said.last(said[-1].topic)["temp"] == 5.0 and len(said) == n + 2


def test_names_and_hidden_sensors_are_those_of_the_panel():
    names = {"Acurite-606TX/7": {"name": "Garden"}}
    t, said, clock, _ = teller(names=lambda: dict(names))
    t.look()
    hear(t, clock, THERMO)  # named: no need to hear it three times
    device = f"sdrbox-attic-{mqtt.slug('Acurite-606TX/7')}"
    assert said.last(mqtt.discovery_topic(device))["device"]["name"] == "Garden"
    names["Acurite-606TX/7"] = {"name": "Garden", "hidden": True}
    t.look()
    assert said[-1] == Message(mqtt.discovery_topic(device), b"", False)  # taken away
    n = len(said)
    hear(t, clock, THERMO, 4)
    assert len(said) == n


def test_tyres_of_other_cars_stay_out():
    t, said, clock, _ = teller()
    hear(t, clock, {"model": "Toyota", "type": "TPMS", "id": "a1", "pressure_PSI": 33}, 6)
    assert not said


def test_a_sensor_that_sends_half_each_time_is_shown_whole():
    t, said, clock, _ = teller()
    hear(t, clock, {"model": "Acurite-5n1", "id": 1, "wind_avg_km_h": 12}, 3, step=20)
    hear(t, clock, {"model": "Acurite-5n1", "id": 1, "temperature_C": 9.0}, 1, step=20)
    topic = f"sdrbox/attic/sensor/{mqtt.slug('Acurite-5n1/1')}"
    assert (said.last(topic)["wind"], said.last(topic)["temp"]) == (12, 9.0)
    hear(t, clock, {"model": "Acurite-5n1", "id": 1, "temperature_C": 9.0}, 1, step=4000)
    assert "wind" not in said.last(topic)  # too old


def test_every_metric_of_the_panel_has_a_class():
    assert set(mqtt.CLASSES) == set(sensors.METRICS)


def test_there_is_an_end_to_sensors():
    t, _, clock, _ = teller()
    for i in range(mqtt.MAX_SENSORS + 100):
        hear(t, clock, {"model": "X", "id": i, "temperature_C": 1.0}, 3, step=3)
    assert len(t.sensors) == mqtt.MAX_SENSORS
    assert len(t._parts) <= mqtt.MAX_ANNOUNCED + 1
    # One that was forgotten is taken from Home Assistant as well.
    t2, said2, clock2, _ = teller()
    hear(t2, clock2, THERMO, 3)
    for i in range(mqtt.MAX_SENSORS):
        hear(t2, clock2, {"model": "X", "id": i, "temperature_C": 1.0}, 1, step=3)
    topic = mqtt.discovery_topic(f"sdrbox-attic-{mqtt.slug('Acurite-606TX/7')}")
    assert said2.last(topic) is None


def test_without_home_assistant_nothing_is_announced():
    t, said, clock, _ = teller(home_assistant=False)
    t.look()
    hear(t, clock, THERMO, 3)
    assert not any(x.startswith("homeassistant") for x in said.topics())
    assert any("/sensor/" in x for x in said.topics())


def test_decodes_are_sent_only_when_asked_and_with_an_end():
    t, said, _, _ = teller(decodes=["aprs"])
    item = {"station": "aprs", "received": 1.0, "data": {"info": "x"},
            "meta": {"kind": "aprs", "ident": "HB9ABC"}}  # fmt: skip
    t.decoded(item)
    assert said.last("sdrbox/attic/decode/aprs")["ident"] == "HB9ABC"
    t.decoded({**item, "meta": {"kind": "pager"}})
    assert len(said) == 1
    for _ in range(2000):
        t.decoded(item)
    assert len(said) < 400
    t.tell_traffic()
    assert said.last("sdrbox/attic/traffic")["messages"] == 2002


def test_a_new_connection_hears_all_that_was_said():
    t, _, clock, _ = teller()
    t.look()
    t.health([])
    hear(t, clock, THERMO, 3)
    got = t.greet()
    assert got[0] == Message("sdrbox/attic/online", b"online", True)
    topics = [m.topic for m in got]
    assert len([x for x in topics if x.startswith("homeassistant/device/")]) == 2
    assert "sdrbox/attic/health" in topics and any("/sensor/" in x for x in topics)
    # Home Assistant that has just started needs the devices first, then the readings.
    born = [m.topic.split("/")[0] for m in t.born()]
    assert born == ["homeassistant", "homeassistant", "sdrbox"]
    clock.now += 3000
    assert not any("/sensor/" in m.topic for m in t.greet())  # too old to be said again


# -- OpenWebRX+ --------------------------------------------------------------------------


def test_what_openwebrx_decodes_comes_into_the_feed():
    got = []
    ear = mqtt.Listener("openwebrx", lambda *x: got.append(x), clock=lambda: 1798655010.0)
    for r in REPORTS:
        ear.take(Message(f"openwebrx/{r['mode']}", json.dumps(r).encode()))
    ear.take(Message("openwebrx/CLIENT", b'{"mode": "CLIENT", "ip": "192.0.2.7"}'))
    ear.take(Message("openwebrx/FT8", b'{"mode": "FT8", "callsign": "<...>"}'))
    ear.take(Message("openwebrx/FT8", json.dumps(REPORTS[-2]).encode(), True))  # an old one
    assert len(got) == len(REPORTS)
    assert {x[0] for x in got} == {"OpenWebRX+"}
    assert got[0][2] == 1798655000.0
    status = ear.status()
    assert status["modes"]["VDL2"]["count"] == 2 and status["odd"] == 1
    assert "CLIENT" not in status["modes"]


def test_an_aircraft_is_kept_once_a_minute_and_a_flood_has_an_end():
    got, clock = [], SimpleNamespace(now=0.0)
    ear = mqtt.Listener("o", lambda *x: got.append(x), tick=lambda: clock.now)
    plane = json.dumps(next(r for r in REPORTS if r["mode"] == "ADSB")).encode()
    for second in range(0, 121):
        clock.now = float(second)
        ear.take(Message("o/ADSB", plane))
    assert len(got) == 3
    got.clear()
    spot = json.dumps(REPORTS[-2]).encode()
    for _ in range(5000):
        ear.take(Message("o/FT8", spot))
    assert len(got) <= mqtt.OWRX_BURST
    assert ear.status()["too_many"] == 5000 - len(got)


# -- all together ----------------------------------------------------------------------------


@pytest.fixture
def box(example_config_path, tmp_path):
    manager = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    with Broker() as broker:
        manager.message_store = Store(tmp_path / "m.db")
        manager.health_checks = []
        now = time.time()
        for i in range(3):
            manager.message_store.add("ism", THERMO, now - 100 + i * 30, "rtl_433")
        s = mqtt.parse({"host": "127.0.0.1", "port": broker.port, "name": "attic",
                        "openwebrx": "openwebrx"})  # fmt: skip
        service = mqtt.Service(s, manager, waits=(0.05,))
        service.attach()
        service.start()
        until(lambda: service.client.connected)
        yield SimpleNamespace(broker=broker, service=service, manager=manager)
        service.stop()


def test_the_service_with_a_broker(box):
    b, m = box.broker, box.manager
    until(lambda: "sdrbox/attic/traffic" in b.topics())
    assert b.kept["sdrbox/attic/online"] == b"online"
    # The sensors of the last day are there although none was heard since the start.
    device = f"sdrbox-attic-{mqtt.slug('Acurite-606TX/7')}"
    until(lambda: mqtt.discovery_topic(device) in b.topics())
    # Home Assistant starts and says so.
    n = len(b.got)
    b.publish(Message("homeassistant/status", b"online"))
    until(lambda: mqtt.discovery_topic(device) in b.topics()[n:])
    # A station of the box changes.
    name = next(iter(m.config.stations))
    topic = f"sdrbox/attic/station/{mqtt.slug(name)}"
    assert json.loads(b.last(topic))["state"] == "stopped"
    # OpenWebRX+ reports.
    b.publish(Message("openwebrx/FT8", json.dumps(REPORTS[-2]).encode()))
    until(lambda: any(i["station"] == "OpenWebRX+" for i in m.feed))
    # The broker is started again: everything is said again.
    n = len(b.got)
    b.hang_up()
    until(lambda: topic in b.topics()[n:])
    status = box.service.status()
    assert status["connected"] and status["openwebrx"]["modes"]["FT8"]["count"] == 1
    assert status["sensors"] == 1
    box.service.stop()
    until(lambda: b.last("sdrbox/attic/online") == b"offline")  # the broker reads it a moment later


def test_a_lost_broker_is_a_warning_after_a_while(box):
    c = box.service.client
    assert box.service.check() == []
    c.connected, c.error, c.since = False, "192.0.2.1:1883: no answer", time.time() - 30
    assert box.service.check() == []
    c.since -= 200
    (r,) = box.service.check()
    assert (r.status, r.check) == ("WARN", "mqtt") and "no answer" in r.detail


# -- commands --------------------------------------------------------------------------------


def run(cmd, tmp_path, section: str, **args) -> tuple[int, str]:
    path = tmp_path / "stations.yaml"
    path.write_text(
        "devices:\n  stick: {match: {driver: rtlsdr}}\nstations:\n"
        "  adsb: {device: stick, run: decoder, decoder: readsb, freq: 1090M}\n" + section
    )
    out = io.StringIO()
    code = cmd(SimpleNamespace(config=str(path), **args), out)
    return code, out.getvalue()


def test_the_test_command(tmp_path):
    with Broker("me", "pw") as b:
        secret = tmp_path / "pw"
        secret.write_text("pw\n")
        section = f"mqtt: {{host: 127.0.0.1, port: {b.port}, user: me, name: attic, "
        code, text = run(mqtt.cmd_test, tmp_path, section + f"password_file: {secret}}}\n",
                         listen=0)  # fmt: skip
        assert code == 0, text
        assert "came back" in text and "pw" not in text
        secret.write_text("wrong")
        code, text = run(mqtt.cmd_test, tmp_path, section + f"password_file: {secret}}}\n",
                         listen=0)  # fmt: skip
        assert code == 1 and "does not allow" in text and "wrong" not in text
        code, text = run(mqtt.cmd_test, tmp_path, section + "password_file: /nonexistent}\n",
                         listen=0)  # fmt: skip
        assert code == 1 and "nonexistent" in text  # Windows has another folder in front
    assert run(mqtt.cmd_test, tmp_path, "", listen=0)[0] == 2
    assert run(mqtt.cmd_test, tmp_path, "mqtt: {host: b}\n", listen=5)[0] == 2


def test_the_show_command(tmp_path):
    code, text = run(mqtt.cmd_show, tmp_path, "mqtt: {host: b, name: attic, openwebrx: owrx}\n")
    assert code == 0
    assert "sdrbox/attic/station/adsb (kept)" in text
    assert "homeassistant/device/sdrbox-attic/config" in text and "owrx/+" in text
