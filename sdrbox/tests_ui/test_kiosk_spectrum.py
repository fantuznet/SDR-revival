"""Touch, mouse and keyboard measurements on the live kiosk trace."""

from test_dashboard import expect, open_kiosk, page, server  # noqa: F401


def test_kiosk_waits_for_recording_scan(page, server):  # noqa: F811
    page.add_init_script(
        """const originalFetch = window.fetch;
        window.reads = 0;
        window.fetch = async (url, options) => {
          if (url === "/api/status") {
            await new Promise(resolve => { window.finishScan = resolve; });
            const status = await (await originalFetch(url, options)).json();
            status.workbench = {captures: 0, capture_catalog_partial: false};
            return Response.json(status);
          }
          if (url === "/api/captures") {
            window.reads++;
            return new Response(null, {status: 429, headers: {"Retry-After": "1"}});
          }
          return originalFetch(url, options);
        };"""
    )
    open_kiosk(page, server, cards=False)
    page.wait_for_function("() => !!window.finishScan")
    assert page.evaluate("live === null && window.reads === 0")
    page.evaluate("window.finishScan()")
    page.wait_for_function("() => !!live")
    assert page.evaluate("window.reads") == 0  # A complete, empty catalogue needs no second scan.
    # A later refresh still checks for new recordings. Concurrent callers
    # share one retry budget, and a busy response cannot wedge the next poll.
    page.evaluate("Promise.all([loadWaterfall(), loadWaterfall()])")
    assert page.evaluate("window.reads") == 3
    assert page.evaluate("!waterfallBusy")


def test_kiosk_tracks_spectrum_levels(page, server):  # noqa: F811
    open_kiosk(page, server)
    page.click("#tabs button[data-tab=spectrum]")
    page.locator("#lv-radios button", has_text="rtl-3").click()
    trace = page.locator("#lv-trace")
    cursor = page.locator("#lv-cursor")
    expect(cursor).to_contain_text("dBFS", timeout=15000)
    # Freeze the demo. Inject known levels on its 2.4 MS/s, 512-bin axis.
    page.evaluate(
        """() => {
          LV.es.close();
          liveRow({data: btoa("U".repeat(512)), min_db: -90, max_db: -30, floor_dbfs_hz: -110.25});
        }"""
    )
    expect(page.locator("#lv-min")).to_have_text("-90.0 dBFS")
    expect(page.locator("#lv-max")).to_have_text("-30.0 dBFS")
    expect(page.locator("#lv-floor")).to_have_text("Floor -110.3 dBFS/Hz")
    expect(cursor).to_have_text("144.800000 MHz · -70.0 dBFS")
    trace.hover(position={"x": 1, "y": 10})
    expect(cursor).to_have_text("143.600000 MHz · -70.0 dBFS")
    trace.evaluate(
        """el => {
          const r = el.getBoundingClientRect();
          el.dispatchEvent(new PointerEvent("pointerdown",
            {clientX: r.left + r.width * 128.5 / 512, pointerType: "touch"}));
        }"""
    )
    expect(cursor).to_have_text("144.200000 MHz · -70.0 dBFS")
    # A new row may change its colour range or lack the density field.
    page.evaluate(
        """() => liveRow({data: btoa("U".repeat(128) + "\\xaa" + "U".repeat(383)),
                           min_db: -120, max_db: -30})"""
    )
    expect(cursor).to_have_text("144.200000 MHz · -60.0 dBFS")
    expect(page.locator("#lv-floor")).to_be_empty()
    trace.press("ArrowRight")
    expect(cursor).to_have_text("144.204688 MHz · -90.0 dBFS")
    trace.press("End")
    expect(trace).to_have_attribute("aria-valuenow", "511")
    page.click("#lv-stop")
    expect(cursor).to_be_empty()
    expect(page.locator("#lv-marker")).to_be_hidden()
