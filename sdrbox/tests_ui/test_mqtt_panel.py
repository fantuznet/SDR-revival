"""The MQTT panel on the System page. The test server's radios are simulated, and then no
MQTT runs, so the panel gets its status from here."""

from playwright.sync_api import expect
from test_dashboard import go, log_in, page, server  # noqa: F401

STATUS = {
    "broker": "192.0.2.5:8883",
    "tls": True,
    "connected": True,
    "since": 1798655000,
    "error": None,
    "topic": "sdrbox/attic",
    "sent": 1234,
    "dropped": 5,
    "home_assistant": True,
    "sensors": 1,
    "decodes": ["ism"],
    "openwebrx": {
        "topic": "openwebrx",
        "modes": {"FT8": {"count": 1500, "last": 1798655100}, "<b>": {"count": 1, "last": 0}},
        "odd": 0,
        "too_many": 0,
    },
}


def test_the_panel(page):  # noqa: F811
    log_in(page)
    go(page, "system")
    expect(page.locator("#p-online")).to_be_visible()
    page.add_script_tag(url="/static/mqtt.js")
    draw = "(m) => sdrbox.panels[sdrbox.panels.length - 1].render({mqtt: m})"
    panel = page.locator("#p-mqtt")
    page.evaluate(draw, STATUS)
    expect(panel).to_contain_text("Connected to 192.0.2.5:8883 (encrypted) since")
    expect(panel).to_contain_text("finds this box and 1 sensor by itself")
    expect(panel).to_contain_text("FT8 1,500, <b> 1")  # text from outside stays text
    away = {**STATUS, "connected": False, "error": "192.0.2.5:8883: no answer", "openwebrx": None}
    page.evaluate(draw, away)
    expect(panel).to_contain_text("Not connected")
    expect(panel).to_contain_text("no answer")
    expect(panel).not_to_contain_text("From OpenWebRX+")
