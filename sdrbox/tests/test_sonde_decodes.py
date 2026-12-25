"""A weather balloon heard by the radiosonde experiment, on its way to the map and the feed."""

from sdrbox.store import Store

from sdrbox import tracks, trafficmap

LINE = {
    "event": "radiosonde", "type": "radiosonde", "serial": "S1234567", "model": "RS41-SGP",
    "lat": 46.7, "lon": 7.2, "alt": 12_370, "heading": 120.0, "vel_h": 13.0, "vel_v": 5.2,
    "temperature_c": -51.5, "freq": 403_100_000, "satellites": 9,
}  # fmt: skip


def test_two_balloons_on_one_station_are_two_tracks(tmp_path):
    store = Store(tmp_path / "messages.db")
    for i in range(3):
        store.add("balloons", {**LINE, "alt": 12_000 + i}, 1000.0 + i)
        store.add("balloons", {**LINE, "serial": "T7654321", "lat": 46.2}, 1000.0 + i)
    found = trafficmap.build_tracks(store.search(kind="other", since=0)["items"])["other"]
    assert {t["ident"]: t["count"] for t in found} == {"S1234567": 3, "T7654321": 3}
    first = next(t for t in found if t["ident"] == "S1234567")
    assert first["label"] == "RS41-SGP" and first["points"][-1][3] == 12_002
    store.close()


def test_the_feed_shows_height_climb_wind_and_temperature():
    seen = tracks.Live().add("balloons", 1000.0, LINE)
    assert seen["kind"] == "other" and seen["ident"] == "S1234567"
    assert seen["pos"] == {"lat": 46.7, "lon": 7.2}
    assert seen["freq"] == 403_100_000
    assert dict(seen["facts"]) == {
        "height": "12370 m", "climb": "5.2 m/s", "wind": "13.0 m/s from 300°", "temp": "-51.5 °C",
    }  # fmt: skip


def test_other_messages_with_a_serial_number_stay_as_they_are():
    seen = tracks.Live().add("rx", 1000.0, {"event": "bench", "serial": "00000001"})
    assert "ident" not in seen and seen["facts"] == []
