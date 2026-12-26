"""Pictures of recorded satellite passes on the Decoders page (made-up passes)."""

import json
import re
import shutil
import struct
import zlib

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401
from test_dashboard_polish import PHONE, browser_page, no_sideways_scroll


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
    add("20261225T034010Z_meteor-m2-3", "METEOR-M2-3", "empty", 0)
    add("20261226T034010Z_meteor-m2-4", "METEOR-M2-4", "done", 753, ["MCIR corrected map", "MSA"])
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
    expect(rows.nth(2)).to_contain_text("no picture, 0 frames: the signal was probably too weak")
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
        no_sideways_scroll(pg)
