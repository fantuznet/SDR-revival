"""Unattended station controls in the Overview and the decoded feed."""

from test_dashboard import expect, log_in, page, server  # noqa: F401


def test_unattended_station_controls(page):  # noqa: F811
    log_in(page)
    expect(page.locator("#live")).to_have_text("live", timeout=15000)
    # The stream marks itself live before the next animation frame sets lastStatus.
    expect(page.locator('#stations button[data-station="watch-2m"]').first).to_be_visible(
        timeout=15000
    )
    # Render the hardware-only status as one update before the simulated
    # dashboard supplies the next sample.
    row, edge, feed = page.evaluate("""() => {
        const status = structuredClone(lastStatus);
        const s = status.stations.find(x => x.name === "watch-2m");
        s.extra = {command: "multi", channels: [{name:"beacon"}, {name:"local"}]};
        s.job = {stall_timeout: 30, stalls: 2};
        const e = status.stations.find(x => x.name === "airband");
        e.run = "sdrdsp";
        e.extra = {command: "edge-iq", seconds: 60};
        render(status);
        const find = name => document.querySelector('#stations button[data-station="'+name+'"]').closest("tr");
        return [find(s.name).textContent, find(e.name).textContent,
                sdrboxFeedRow({station: s.name, received: 1,
                               data: {event: "morse", channel: "beacon", text: "CQ"}})];
    }""")
    assert "2 channels (beacon, local)" in row
    assert "Stall timeout 30 s" in row and "2 stalls" in row
    assert "Receive-only IQ" in edge and "Edit" not in edge
    assert 'title="Shared receiver channel">beacon<' in feed

    def config(route):
        response = route.fetch()
        data = response.json()
        data["stations"]["watch-2m"].update(limits={"cpu_percent": 100}, stall_timeout=30)
        route.fulfill(response=response, json=data)

    page.route("**/api/config", config)
    page.evaluate("() => editStation('watch-2m')")
    expect(page.locator("#f-name")).not_to_be_editable()
    expect(page.locator("#edit-delete")).to_be_hidden()
    expect(page.locator("#edit-note")).to_contain_text("limits, stall_timeout")
    more = page.locator("#f-more").input_value()
    assert "mode: nbfm" in more and "limits" not in more and "stall_timeout" not in more
    page.get_by_role("button", name="Cancel").click()
    page.click("#add-station")
    expect(page.locator("#f-name")).to_be_editable()
