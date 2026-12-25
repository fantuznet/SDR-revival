"""The OpenWebRX+ bridge panel (static/openwebrx.js) in a real browser."""

from test_dashboard import log_in, page, server  # noqa: F401

# Drawn and read in one go, so that a live update cannot come between.
DRAW = """gains => {
  const panel = sdrbox.panels.find(p => String(p.render).includes("owrx-bridge"));
  panel.render({openwebrx: {devices: [], errors: [], warnings: [], settings: "s", hold: 600,
    held: null, live_removal: false, last_live: null, last_restart: null, ...gains}});
  return document.getElementById("owrx-bridge").textContent;
}"""


def test_bridge_panel_names_waiting_gains_and_those_set_by_hand(page):  # noqa: F811
    log_in(page)
    page.wait_for_function("sdrbox.panels.some(p => String(p.render).includes('owrx-bridge'))")
    text = page.evaluate(DRAW, {"gains_waiting": True, "gains_by_hand": ["airspy: <2 m>"]})
    assert "New gains wait until nobody is listening" in text
    assert "Gain set in OpenWebRX+, left alone: airspy: <2 m>" in text
    text = page.evaluate(DRAW, {"gains_waiting": False, "gains_by_hand": []})
    assert "New gains" not in text and "left alone" not in text
