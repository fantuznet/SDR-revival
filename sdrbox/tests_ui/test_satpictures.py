"""Pictures of recorded satellite passes on the Decoders page (made-up passes)."""

import json
import re
import shutil
import struct
import sys
import zlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll

ROOT = Path(__file__).resolve().parents[2]


def png(width, height, seed):
    """A grey picture with a slope that tells one from the other."""

    def chunk(kind, body):
        end = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + end

    rows = b"".join(
        b"\0" + bytes((x * seed + y) % 256 for x in range(width)) for y in range(height)
    )
    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    )  # fmt: skip


@pytest.fixture
def passes(server):  # noqa: F811
    root = server["stations"].parent / "data" / "satellites"
    shutil.rmtree(root, ignore_errors=True)  # the server is shared: what a test before left

    def add(rid, satellite, state, count, pictures=(), **more):
        folder = root / rid
        (folder / "satdump").mkdir(parents=True, exist_ok=True)
        listed = []
        for i, title in enumerate(pictures):
            (folder / "satdump" / f"{i}.png").write_bytes(png(784, 300, i + 1))
            listed.append(
                {"file": f"{i}.png", "title": title, "width": 784, "height": 300, "bytes": 1}
            )
        note = {
            "id": rid, "satellite": satellite, "time": f"{rid[:4]}-{rid[4:6]}-{rid[6:8]}T03:40:10+00:00",
            "schedule": "passes", "max_elevation": 29.3, "recording": "iq/gone.sigmf-meta",
            "how": {"pipeline": "meteor_m2-x_lrpt", "freq": None, "width": 120000.0, "keep": "full"},
            "state": state, "frames": count, "pictures": listed, **more,
        }  # fmt: skip
        (folder / "pass.json").write_text(json.dumps(note))

    add("20261224T034010Z_meteor-m2-3", "METEOR-M2-3", "done", 210, ["MSA", "MSU-MR-1"])
    add(
        "20261225T034010Z_meteor-m2-3",
        "METEOR-M2-3",
        "empty",
        0,
        seconds=110,
        capture={
            "start": "2026-12-25T03:40:10+00:00",
            "receiver": "airspy",
            "planned_s": 780,
            "recovered": True,
        },
    )
    add(
        "20261226T034010Z_meteor-m2-4",
        "METEOR-M2-4",
        "done",
        753,
        ["MCIR corrected map", "MSA"],
        capture={"start": "2026-12-26T03:40:10+00:00", "receiver": "airspy", "run_overflows": 3},
    )
    return add


def test_pictures_of_the_last_passes(page, server, passes):  # noqa: F811
    log_in(page)
    go(page, "decode")
    show(page, "#sp-card")
    rows = page.locator("#sp-list tr")
    expect(rows).to_have_count(4, timeout=15000)
    expect(rows.nth(1)).to_contain_text("METEOR-M2-4")
    expect(rows.nth(1)).to_contain_text("29°")
    expect(rows.nth(1)).to_contain_text("2 pictures, 753 frames")
    expect(rows.nth(2)).to_contain_text("no picture, 0 frames")
    page.locator("#sp-observations summary").click()
    report = page.locator("#sp-history")
    expect(report.locator("tr")).to_have_count(3)
    expect(report).to_contain_text("3 overflows in whole run")
    expect(report).to_contain_text("Check USB load")
    expect(report).to_contain_text("recovered, 110 s (780 s planned)")
    expect(report).to_contain_text("03:40:10 UTC")
    expect(report).to_contain_text("Unknown")
    expect(report).to_contain_text("SatDump log")
    # The newest pass with a picture is open, in its real size.
    img = page.locator("#sp-img")
    expect(img).to_have_attribute("src", "/api/satpictures/20261226T034010Z_meteor-m2-4/0")
    assert page.evaluate("document.getElementById('sp-img').decode().then(() => true)")
    assert page.evaluate("document.getElementById('sp-img').naturalWidth") == 784
    page.select_option("#sp-pick", "1")
    expect(img).to_have_attribute("src", "/api/satpictures/20261226T034010Z_meteor-m2-4/1")
    expect(img).to_have_attribute("alt", page.locator("#sp-title").inner_text() + ": MSA")
    page.get_by_role("button", name="Show the pictures of METEOR-M2-3").click()
    expect(img).to_have_attribute("src", "/api/satpictures/20261224T034010Z_meteor-m2-3/0")
    expect(page.locator("#sp-full")).to_have_attribute(
        "href", "/api/satpictures/20261224T034010Z_meteor-m2-3/0"
    )


def test_a_pass_towards_the_north_is_turned(page, server, passes):  # noqa: F811
    """SatDump's first line is the first one received, in the south then."""
    passes("20261227T134010Z_meteor-m2-4", "METEOR-M2-4", "done", 900, ["MCIR"], northbound=True)
    log_in(page)
    go(page, "decode")
    show(page, "#sp-card")
    img = page.locator("#sp-img")
    expect(img).to_have_attribute("src", re.compile("^blob:"), timeout=15000)
    # The first dot shown is the last one of the file, and the other way round.
    corners = """async () => {
      const dots = (b, w, h) => {
        const c = Object.assign(document.createElement("canvas"), {width: w, height: h});
        const g = c.getContext("2d");
        g.drawImage(b, 0, 0);
        const at = (x, y) => g.getImageData(x, y, 1, 1).data[0];
        return [w, h, at(0, 0), at(w - 1, h - 1)];
      };
      const r = await fetch("/api/satpictures/20261227T134010Z_meteor-m2-4/0");
      const file = await createImageBitmap(await r.blob()), img = document.getElementById("sp-img");
      await img.decode();
      return [dots(file, file.width, file.height), dots(img, img.naturalWidth, img.naturalHeight)];
    }"""
    (w, h, first, last), shown = page.evaluate(corners)
    assert first != last and shown == [w, h, last, first]
    assert page.locator("#sp-full").get_attribute("href") == img.get_attribute("src")
    # A pass towards the south, or of unknown direction, stays as it is.
    page.get_by_role("button", name="Show the pictures of METEOR-M2-3").click()
    expect(img).to_have_attribute("src", "/api/satpictures/20261224T034010Z_meteor-m2-3/0")


@pytest.fixture
def curves(server, passes, tmp_path):  # noqa: F811
    """A made-up pass of LASARSAT with CO-66 in it (tools/site_day.py)."""
    sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
    try:
        import site_day
        import site_record
    finally:
        del sys.path[:2]
    # Always the same evening: which satellites were up must not depend on the clock.
    path, now = site_record._elements(tmp_path), datetime(2026, 12, 26, 22, 10, tzinfo=UTC)
    rows = [{**r, "EPOCH": f"{now:%Y-%m-%dT%H:%M:%S}.000000"} for r in json.loads(path.read_text())]
    path.write_text(json.dumps(rows))
    root = server["stations"].parent / "data" / "satellites"
    return site_day.satellite_pass(root, path, now.timestamp())


def test_the_doppler_shift_of_a_pass(server, curves):  # noqa: F811
    for size in ({"width": 1300, "height": 1000}, PHONE):
        with browser_page(server, viewport=size) as pg:
            log_in(pg)
            go(pg, "decode")
            show(pg, "#sp-card")
            row = pg.locator("#sp-list tr", has_text="LASARSAT")
            expect(row).to_contain_text("2 packets; also CO-66", timeout=15000)
            row.get_by_role("button", name=re.compile("^Show what came from")).click()
            said = pg.locator("#sp-said")
            expect(said).to_contain_text("LASARSAT, by its curve and its frequency")
            expect(said).to_contain_text("CO-66, by its curve")
            expect(said).to_contain_text(re.compile(r"nearest at \d+:\d\d:\d\d"))
            expect(said).not_to_contain_text("{")
            fall = pg.locator("#sp-fall")
            # The picture, two curves, one line from the orbit, and what was measured.
            assert dark_share(pg) > 0.002
            expect(fall.locator("polyline")).to_have_count(3)
            assert fall.locator("circle").count() > 20
            slope = drop(pg)
            # With its shift taken off the first one is level, the second one is not.
            pg.locator("#sp-level").select_option(label="LASARSAT")
            assert drop(pg) < 0.2 * slope
            pg.locator("#sp-level").select_option("")
            pg.locator("#sp-zoom").select_option("all")
            assert drop(pg) < slope  # more of the frequencies in the same height
            fall.hover(position={"x": 150, "y": 100})
            expect(fall).to_contain_text(re.compile(r"(CO-66|LASARSAT): 436\.\d{4} MHz, shift"))
            pg.locator("#sp-doppler summary").click()
            expect(pg.locator("#sp-looks")).to_contain_text("436.9")
            no_sideways_scroll(pg)


def drop(pg):
    """How far the first satellite's curve goes down, in dots."""
    line = pg.locator("#sp-fall polyline").nth(1).get_attribute("points")
    y = [float(p.split(",")[1]) for p in line.split()]
    return max(y) - min(y)


def dark_share(pg):
    """The part of the picture that is not the card's colour."""
    return pg.evaluate("""() => {
      const c = document.querySelector("#sp-fall canvas");
      const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) n += Math.abs(d[i] - d[0]) + Math.abs(d[i + 1] - d[1]) > 60;
      return n / (d.length / 4);
    }""")


def test_decoding_again_says_why_it_cannot(server, passes):  # noqa: F811
    with browser_page(server, allowed=("status of 409",)) as pg:
        log_in(pg)
        go(pg, "decode")
        show(pg, "#sp-card")
        pg.get_by_role("button", name="again").first.click(timeout=15000)
        expect(pg.locator("#sp-error")).to_contain_text("the recording is gone")


def test_on_a_phone(server, passes):  # noqa: F811
    with browser_page(server, viewport=PHONE) as pg:
        log_in(pg)
        go(pg, "decode")
        show(pg, "#sp-card")
        expect(pg.locator("#sp-list tr")).to_have_count(4, timeout=15000)
        pg.locator("#sp-observations summary").click()
        expect(pg.locator("#sp-history")).to_contain_text("SatDump log")
        no_sideways_scroll(pg)


def test_the_frequency_over_the_weeks(server, page):  # noqa: F811
    """One satellite's passes as points, in the sun and in the shadow; the curve of a
    weather satellite in words."""
    root = server["stations"].parent / "data" / "satellites"
    shutil.rmtree(root, ignore_errors=True)
    for day in range(1, 8):
        rid = f"202612{day * 3:02d}T190500Z_meteor-m2-4"
        (root / rid / "satdump").mkdir(parents=True)
        (root / rid / "satdump" / "0.png").write_bytes(png(784, 300, day))
        row = {"satellite": "METEOR-M2-4", "expected": True, "sure": True, "freq": 137_900_300 + day,
               "offset_hz": 300 + 40 * day, "ppm": round((300 + 40 * day) / 137.9, 2), "rms_hz": 8,
               "sunlit": float(day % 2), "moments": 40, "others": []}  # fmt: skip
        picture = {"file": "0.png", "title": "MSU-MR-1", "width": 784, "height": 300, "bytes": 1}
        note = {"id": rid, "satellite": "METEOR-M2-4", "time": f"2026-12-{day * 3:02d}T19:05:00+00:00",
                "how": {"pipeline": "meteor_m2-x_lrpt"}, "state": "done", "frames": 9,
                "recording": "iq/gone.sigmf-meta", "pictures": [picture], "doppler": [row]}  # fmt: skip
        (root / rid / "pass.json").write_text(json.dumps(note))
    log_in(page)
    go(page, "decode")
    show(page, "#sp-list")
    expect(page.locator("#sp-heard")).to_contain_text("Doppler curve: 137.9003 MHz: METEOR-M2-4")
    page.locator("#sp-weeks summary").click()
    expect(page.locator("#sp-moves")).to_contain_text("7 passes, +460 Hz from its frequency")
    expect(page.locator("#sp-moves")).to_contain_text("Hz a week")
    expect(page.locator("#sp-line circle")).to_have_count(7)
    expect(page.locator("#sp-who")).to_have_value("METEOR-M2-4")
    shutil.rmtree(root)
