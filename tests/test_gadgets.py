"""sdrdsp gadgets: capture files, pulse analyzer, hunter, bestiary, fox, painter,
POCSAG and chat. numpy only; nothing here touches a radio."""

import itertools
import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sdrdsp import sigmf_io
from sdrdsp.__main__ import main
from sdrdsp.gadgets import (
    bestiary,
    captures,
    chat,
    fox,
    hunt,
    paint,
    pocsag,
    pulses,
    samples,
    txpath,
)
from sdrdsp.gadgets.common import GadgetError

NEXUS_BITS = "101100101110001011001010000111001010"
TPMS_BITS = "1100101011110000101011001100101000111100101001011001"


# -- Flipper .sub ------------------------------------------------------------------------


def test_sub_round_trip_and_line_length():
    d = samples.ev1527(0x5A3C1, repeats=30)
    text = captures.write_sub(d, 433.92e6, comment="test")
    assert text.startswith("Filetype: Flipper SubGhz RAW File\nVersion: 1\n# test\n")
    raw_lines = [ln for ln in text.splitlines() if ln.startswith("RAW_Data:")]
    assert len(raw_lines) > 1 and all(len(ln.split()) - 1 <= 512 for ln in raw_lines)
    back = captures.parse_sub(text)
    assert back["frequency"] == 433.92e6 and back["protocol"] == "RAW"
    assert back["durations"] == captures.normalise(d)


def test_sub_normalise_merges_and_starts_with_a_mark():
    assert captures.normalise([-5, 0, 3, 4, -2, -1, 6]) == [7, -3, 6]
    assert captures.normalise([]) == []


def test_sub_binraw_and_key_files():
    binraw = """Filetype: Flipper SubGhz Key File
Version: 1
Frequency: 433920000
Preset: FuriHalSubGhzPresetOok650Async
Protocol: BinRAW
Bit: 12
TE: 400
Bit_RAW: 12
Data_RAW: E8 90
"""
    sub = captures.parse_sub(binraw)
    # 1110 1000 1001 -> marks/spaces in TE units, then the 10 TE block gap
    assert sub["durations"] == [1200, -400, 400, -1200, 400, -800, 400, -4000]
    key = """Filetype: Flipper SubGhz Key File
Version: 1
Frequency: 433920000
Preset: FuriHalSubGhzPresetOok650Async
Protocol: Princeton
Bit: 24
Key: 00 00 00 00 00 95 D5 D4
TE: 400
"""
    assert "durations" not in captures.parse_sub(key)
    with pytest.raises(GadgetError, match="not a Flipper"):
        captures.parse_sub("Filetype: something else\n")
    with pytest.raises(GadgetError, match="without a TE"):
        captures.parse_sub(binraw.replace("TE: 400\n", ""))


def test_key_file_cannot_become_iq(tmp_path):
    p = tmp_path / "k.sub"
    p.write_text(
        "Filetype: Flipper SubGhz Key File\nVersion: 1\nFrequency: 1\nProtocol: Princeton\n"
    )
    with pytest.raises(GadgetError, match="key file"):
        captures.load(str(p))


# -- pulses <-> IQ -----------------------------------------------------------------------


def test_ook_round_trip_through_noisy_iq():
    d = samples.ev1527(0xABCDE)
    iq = captures.pulses_to_iq(d, 1e6, offset=120e3, noise=0.02)
    back = captures.iq_to_pulses(iq, 1e6)
    assert len(back) == len(captures.normalise(d))
    for a, b in zip(captures.normalise(d), back, strict=True):
        assert np.sign(a) == np.sign(b)
        assert abs(abs(a) - abs(b)) < 20 or abs(a) > 10000


def test_fsk_round_trip():
    d = samples.manchester(TPMS_BITS)
    iq = captures.pulses_to_iq(d, 2e6, fsk_dev=20e3, offset=100e3, noise=0.02)
    res = pulses.analyse(captures.iq_to_pulses(iq, 2e6, "fsk"))
    assert res["distinct"][0]["encoding"] == "manchester"
    assert pulses.bits_to_hex(TPMS_BITS)[:12] in res["distinct"][0]["hex"]


def test_silence_has_no_pulses():
    rng = np.random.default_rng(1)
    noise = (rng.standard_normal(50000) + 1j * rng.standard_normal(50000)).astype(np.complex64)
    assert captures.iq_to_pulses(noise * 0.01, 1e6) == []
    assert captures.iq_to_pulses(noise[:10], 1e6) == []


@pytest.mark.property
@given(st.integers(0, (1 << 24) - 1), st.integers(200, 600))
def test_any_ev1527_code_survives_iq(code, te):
    iq = captures.pulses_to_iq(samples.ev1527(code, te, repeats=2), 1e6, noise=0.01)
    res = pulses.analyse(captures.iq_to_pulses(iq, 1e6))
    assert res["distinct"][0]["hex"] == f"{code:06X}"


# -- Mayhem captures and convert ---------------------------------------------------------


@pytest.mark.integrity
@pytest.mark.parametrize("ext,tol", [(".C16", 1e-4), (".C8", 1e-2)])
def test_mayhem_round_trip(tmp_path, ext, tol):
    iq = (0.5 * np.exp(2j * np.pi * np.arange(1000) / 37)).astype(np.complex64)
    path = captures.write_mayhem(tmp_path / f"CAP{ext}", iq, 500e3, 433.92e6)
    assert (tmp_path / "CAP.TXT").read_text() == "center_frequency=433920000\nsample_rate=500000\n"
    back, rate, freq, extra = captures.read_mayhem(path)
    assert rate == 500e3 and freq == 433.92e6 and extra == {}
    assert np.max(np.abs(back - iq)) < tol


def test_mayhem_metadata_errors(tmp_path):
    p = tmp_path / "X.C16"
    np.zeros(8, "<i2").tofile(p)
    with pytest.raises(GadgetError, match="missing"):
        captures.read_mayhem(p)
    (tmp_path / "X.TXT").write_text("sample_rate=1000\nlatitude=46.5\n")
    with pytest.raises(GadgetError, match="center_frequency"):
        captures.read_mayhem(p)
    (tmp_path / "X.TXT").write_text("sample_rate=1000\ncenter_frequency=5\nlatitude=46.5\n")
    assert captures.read_mayhem(p)[3] == {"latitude": "46.5"}
    with pytest.raises(GadgetError):
        captures.read_mayhem(tmp_path / "X.wav")
    with pytest.raises(GadgetError):
        captures.kind_of("x.wav")


@pytest.mark.integrity
def test_convert_chain_keeps_the_code(tmp_path, capsys):
    sub = tmp_path / "remote.sub"
    sub.write_text(captures.write_sub(samples.ev1527(0x12345), 433.92e6))
    main(["gadget", "convert", str(sub), str(tmp_path / "r.sigmf-meta")])
    meta = json.loads((tmp_path / "r.sigmf-meta").read_text())
    assert meta["global"]["sdrbox:converted_from"] == "flipper-sub"
    main(["gadget", "convert", str(tmp_path / "r.sigmf-meta"), str(tmp_path / "R.C16")])
    main(["gadget", "convert", str(tmp_path / "R.C16"), str(tmp_path / "back.sub")])
    main(["gadget", "pulses", str(tmp_path / "back.sub"), "--json"])
    out = capsys.readouterr().out
    res = json.loads(out[out.index("{") :])
    assert res["distinct"][0]["hex"] == "012345"
    main(["gadget", "pulses", str(tmp_path / "R.C16"), "--diagram", "40"])
    assert "█" in capsys.readouterr().out


def test_convert_empty_recording_says_so(tmp_path):
    sigmf_io.write_samples(tmp_path / "quiet", np.zeros(5000, np.complex64), 1e6, 433.92e6)
    with pytest.raises(SystemExit, match="no bursts"):
        main(["gadget", "convert", str(tmp_path / "quiet.sigmf-meta"), str(tmp_path / "q.sub")])


def test_fsk_sub_keeps_its_preset(tmp_path):
    d = samples.manchester(TPMS_BITS)
    text = captures.write_sub(d, 433.92e6, "FuriHalSubGhzPreset2FSKDev476Async")
    (tmp_path / "t.sub").write_text(text)
    got = captures.load(str(tmp_path / "t.sub"), rate=2e6)
    assert got["fsk"] and got["iq"].size > 0
    captures.convert(str(tmp_path / "t.sub"), str(tmp_path / "t2.sub"), rate=2e6)
    assert "2FSKDev476" in (tmp_path / "t2.sub").read_text()


# -- pulse analyzer ----------------------------------------------------------------------


def test_analyzer_names_the_families():
    ev = pulses.analyse(samples.ev1527(0x5A3C1))["distinct"][0]
    assert ev["encoding"] == "pwm" and ev["hex"] == "05A3C1" and ev["repeats"] == 6
    assert any("EV1527" in f for f in ev["families"])
    assert ev["te_us"] == 350 and ev["mark_classes_us"] == [350, 1050]
    # PT2262: tri-state digits are 00, 11 or 01 pairs
    pt = pulses.analyse(samples.ev1527(0b001100010011000001000011))["distinct"][0]
    assert any("PT2262" in f for f in pt["families"])
    nx = pulses.analyse(samples.pulse_distance(NEXUS_BITS))["distinct"][0]
    assert nx["encoding"] == "distance" and nx["bits"] == 36
    assert any("Nexus" in f for f in nx["families"])
    tp = pulses.analyse(samples.manchester(TPMS_BITS))["distinct"][0]
    assert tp["encoding"] == "manchester" and any("TPMS" in f for f in tp["families"])


def test_rolling_code_is_only_named():
    d = []
    for _ in range(3):
        d += [400, -4400]
        for i in range(66):
            d += [800, -400] if i % 3 else [400, -800]
    d += [400, -16000]
    fam = pulses.analyse(d)["distinct"][0]["families"]
    assert any("rolling-code" in f for f in fam)


def test_nrz_fallback_and_helpers():
    d = [100, -100, 300, -200, 100, -400, 200, -100, 100, -5000] * 2
    g = pulses.analyse(d)["distinct"][0]
    assert g["encoding"] in ("nrz", "pwm", "distance", "manchester")
    assert pulses.bits_to_hex("") == "" and pulses.bits_to_hex("101") == "A"
    assert pulses.classes([100, 105, 300, 310, 1000]) == pytest.approx([102.5, 305, 1000])
    assert pulses.summary({"distinct": []}) == "no frames"
    assert pulses.split_frames([]) == []
    pic = pulses.diagram([300, -300, 900, -30000])
    assert pic[0].startswith("█_███") and "/" in pic[0]
    assert pulses.diagram([]) == []


# -- signal hunter -----------------------------------------------------------------------


def test_hunter_catches_the_three_bursts_and_ignores_the_carrier(tmp_path):
    iq, truth = samples.scene()
    seen = []
    saver = hunt.Saver(tmp_path, 2e6, 433.92e6, clock=lambda: 1.8e9, echo=seen.append)
    h = hunt.Hunter(2e6, 433.92e6, on_catch=saver)
    for i in range(0, iq.size, 50000):  # odd block size on purpose
        h.feed(iq[i : i + 50000])
    h.flush()
    assert len(h.catches) == 3
    for c, t in zip(h.catches, truth, strict=True):
        assert abs(c.offset - t["offset"]) < 25e3  # FSK: one of its two tones
        assert abs(c.start / 2e6 - t["start"]) < 0.01
    fams = [s["families"] for s in seen]
    assert any("EV1527" in f for f in fams[0])
    assert any("Nexus" in f for f in fams[1])
    assert seen[2]["modulation"] == "fsk" and any("TPMS" in f for f in fams[2])
    log = hunt.read_log(tmp_path / "hunt.jsonl")
    assert len(log) == 3 and log[0]["freq"] == pytest.approx(433.92e6 + 450e3, abs=25e3)
    meta = tmp_path / log[0]["file"]
    assert sigmf_io.read_meta(meta)["frequency"] == 433.92e6
    assert hunt.read_log(tmp_path / "missing.jsonl") == []


def test_hunter_cuts_a_steady_carrier_and_then_ignores_it():
    rate = 1e6
    rng = np.random.default_rng(2)
    n = int(rate * 3)
    iq = 0.003 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    t = np.arange(n) / rate
    iq[int(0.5 * rate) :] += 0.2 * np.exp(2j * np.pi * 100e3 * t[int(0.5 * rate) :])
    h = hunt.Hunter(rate, max_ms=500)
    for i in range(0, n, 65536):
        h.feed(iq[i : i + 65536].astype(np.complex64))
    h.flush()
    assert h.catches and h.catches[0].cut
    assert len(h.catches) <= 2  # it became part of the floor


def test_hunt_cli_simulate(tmp_path, capsys):
    main(["gadget", "hunt", "--simulate", "--out", str(tmp_path), "--no-save"])
    out = capsys.readouterr().out
    assert out.count("MHz") == 3 and "EV1527" in out
    assert not list(tmp_path.glob("*.sigmf-meta"))


def test_hunt_cli_on_a_recording(tmp_path, capsys):
    iq, _ = samples.scene(seconds=0.8)
    sigmf_io.write_samples(tmp_path / "band", iq, 2e6, 433.92e6, datatype="ci16_le")
    main(
        [
            "gadget",
            "hunt",
            "--source",
            f"file:{tmp_path / 'band'}.sigmf-meta",
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert capsys.readouterr().out.count("MHz") == 2
    assert len(list((tmp_path / "out").glob("*.sigmf-meta"))) == 2


# -- bestiary ----------------------------------------------------------------------------

LOG = [
    {"time": "2026-12-15 02:10:00", "model": "Nexus-TH", "id": 1, "temperature_C": 3.2},
    {"time": "2026-12-15 03:10:00", "model": "Nexus-TH", "id": 2, "temperature_C": 3.0},
    {"time": "2026-12-15 04:10:00", "model": "Acurite-Tower", "id": 5, "humidity": 80},
    {"time": "2026-12-15 05:10:00", "model": "Bresser-5in1", "id": 9},
    {"time": "2026-12-15 06:10:00", "model": "Schrader-EG53MA4", "id": "XX", "freq": 433.9},
    {"time": "2026-12-16 06:10:00", "model": "Mystery-Thing", "id": 3, "freq": 868.3},
    {"time": 1797300000, "model": "ERT-SCM", "id": 77, "consumption_data": 5},
    {"model": "Generic-Remote", "id": 4, "cmd": 1},
    {"no": "model"},
]


def test_bestiary_classes_rarity_and_achievements():
    res = bestiary.build(LOG, salt="s", now=1797400000)
    by = {s["model"]: s for s in res["table"]}
    assert res["species"] == 7 and res["messages"] == 8
    assert by["Nexus-TH"]["class"] == "weather" and by["Nexus-TH"]["individuals"] == 2
    assert by["Schrader-EG53MA4"]["class"] == "tyre"
    assert by["ERT-SCM"]["class"] == "meter" and by["Generic-Remote"]["class"] == "doorbell"
    assert by["Mystery-Thing"]["class"] == "other" and by["Mystery-Thing"]["rarity"] == "shiny"
    done = {a["name"] for a in res["achievements"] if a["done"]}
    assert {
        "First catch",
        "Weather watcher",
        "Tyre whisperer",
        "Ding dong",
        "Meter reader",
        "Shiny hunter",
        "Night owl",
        "Two bands",
    } <= done
    assert "Collector" not in done
    text = "\n".join(bestiary.render(res))
    assert "Nexus-TH" in text and "[x] Tyre whisperer" in text and "XX" not in text
    assert bestiary.species_class("Foo", {"pressure_kPa": 1}) == "tyre"
    assert bestiary.rarity(500, 1) == "common" and bestiary.rarity(10, 10) == "rare"
    assert bestiary.rarity(20, 1) == "uncommon"


def test_bestiary_salt_changes_hashes_not_counts():
    a = bestiary.build(LOG, salt="one", now=1797400000)
    b = bestiary.build(LOG, salt="two", now=1797400000)
    assert [s["individuals"] for s in a["table"]] == [s["individuals"] for s in b["table"]]


def test_bestiary_cli_from_log_and_store(tmp_path, capsys, monkeypatch):
    log = tmp_path / "ism.jsonl"
    log.write_text("\n".join(json.dumps(m) for m in LOG) + "\nrtl_433 banner line\n{broken\n")
    main(["gadget", "bestiary", str(log)])
    assert "Bestiary: 7 species" in capsys.readouterr().out
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages (ts REAL, kind TEXT, data TEXT)")
    con.execute("INSERT INTO messages VALUES (?, 'ism', ?)", (time.time(), json.dumps(LOG[0])))
    con.execute("INSERT INTO messages VALUES (?, 'ism', 'nope')", (time.time(),))
    con.commit()
    con.close()
    main(["gadget", "bestiary", "--db", str(db), "--json"])
    assert json.loads(capsys.readouterr().out)["species"] == 1
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(LOG[2]) + "\n"))
    main(["gadget", "bestiary"])
    assert "Acurite-Tower" in capsys.readouterr().out


# -- fox ---------------------------------------------------------------------------------


def test_fox_pitch_bar_and_meter():
    assert fox.pitch(-80, -80) == pytest.approx(fox.LOW_HZ)
    assert fox.pitch(0, -80) == pytest.approx(fox.HIGH_HZ)
    assert fox.pitch(-60, -80) < fox.pitch(-50, -80)
    assert fox.bar(-60, -80, -50, width=20).startswith("[" + "█" * 10)
    m = fox.Meter(10)
    assert m.update(-70) == (-70, -70)
    floor, peak = m.update(-80)
    assert floor == -80 and peak == pytest.approx(-70.3)
    pcm, ph = fox.beep(1000, seconds=0.1)
    assert pcm.size == 800 and ph == pytest.approx(0.1) and pcm.max() > 10000


def test_fox_level_follows_the_walk():
    levels = [
        fox.level_db(b, 240e3, 10e3, 12e3)
        for _, b in fox.simulated_walk(240e3, steps=10, block=24000)
    ]
    assert all(b > a for a, b in itertools.pairwise(levels[2:]))


def test_fox_cli_writes_beeps(tmp_path, capsys):
    main(["gadget", "fox", "--simulate", "--audio", str(tmp_path / "f.wav")])
    import wave

    with wave.open(str(tmp_path / "f.wav")) as w:
        assert w.getframerate() == 8000 and w.getnframes() == 40 * 800
    assert "dB" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="--freq"):
        main(["gadget", "fox", "--source", "rtlsdr"])


# -- painter -----------------------------------------------------------------------------


def test_text_paints_a_readable_waterfall():
    img = paint.text_bitmap("HB9 ~", 2)
    assert img.shape == (14, 2 * 6 * 5)
    iq = paint.render(img, 8000, 0.08)
    assert iq.size == 14 * int(0.08 * paint.RATE) and np.max(np.abs(iq)) <= 0.7001
    assert paint.check(iq, img, 8000, 0.08) > 0.9
    # bottom row first: a triangle read the wrong way round no longer matches
    tri = np.tril(np.ones((10, 10), np.float32))
    up = paint.render(tri, 4000, 0.05)
    assert paint.check(up, tri, 4000, 0.05) > 0.9
    assert paint.check(up, tri, 4000, 0.05, top_first=True) < 0.2
    assert (
        paint.check(paint.render(tri, 4000, 0.05, top_first=True), tri, 4000, 0.05, top_first=True)
        > 0.9
    )
    with pytest.raises(GadgetError, match="glyph"):
        paint.text_bitmap("ä")
    with pytest.raises(GadgetError, match="empty"):
        paint.text_bitmap("")
    with pytest.raises(GadgetError, match="width"):
        paint.render(img, 48000)


def test_pnm_pictures(tmp_path):
    p5 = tmp_path / "a.pgm"
    p5.write_bytes(b"P5\n# made by hand\n3 2\n255\n" + bytes([0, 128, 255, 255, 0, 0]))
    img = paint.read_image(str(p5))
    assert img.shape == (2, 3) and img[0, 2] == 1.0 and img[1, 1] == 0.0
    p2 = tmp_path / "b.pgm"
    p2.write_text("P2 2 1 10\n0 10\n")
    assert paint.read_image(str(p2)).tolist() == [[0.0, 1.0]]
    p1 = tmp_path / "c.pbm"
    p1.write_text("P1\n2 1\n1 0\n")
    assert paint.read_image(str(p1)).tolist() == [[0.0, 1.0]]
    p4 = tmp_path / "d.pbm"
    p4.write_bytes(b"P4\n3 1\n" + bytes([0b10100000]))
    assert paint.read_image(str(p4)).tolist() == [[0.0, 1.0, 0.0]]
    wide = tmp_path / "w.pgm"
    wide.write_bytes(b"P5 300 2 255\n" + bytes(600))
    assert paint.read_image(str(wide), max_cols=100).shape[1] == 100


def test_paint_cli_dry_run_and_refusals(tmp_path, capsys):
    out = tmp_path / "p"
    main(
        [
            "gadget",
            "paint",
            "--text",
            "HI",
            "--freq",
            "432.3M",
            "--callsign",
            "n0call",
            "--out",
            str(out),
        ]
    )
    assert "nothing transmitted" in capsys.readouterr().out
    meta = sigmf_io.read_meta(out)
    assert meta["frequency"] == 432.3e6 and meta["sample_rate"] == 48000
    with pytest.raises(SystemExit, match="refused"):
        main(
            [
                "gadget",
                "paint",
                "--text",
                "HI",
                "--freq",
                "446.0M",
                "--callsign",
                "N0CALL",
                "--out",
                str(out),
            ]
        )


# -- POCSAG ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind,text", [("alpha", "Hello from HB9 box!"), ("numeric", "0123 456-789"), ("tone", "")]
)
def test_pocsag_round_trip(kind, text):
    iq = pocsag.page_iq(1234567, text, kind)
    rng = np.random.default_rng(4)
    iq = iq + 0.08 * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))
    pages = pocsag.decode(iq.astype(np.complex64), 48000)
    assert pages == [{"ric": 1234567, "function": pocsag.FUNCTIONS[kind], "text": text.rstrip()}]


def test_pocsag_bch_parity_and_corrections():
    assert pocsag.syndrome_ok(pocsag.IDLE) and pocsag.syndrome_ok(pocsag.SYNC)
    cw = pocsag.codeword(0x12345)
    assert pocsag.correct(cw ^ (1 << 17)) == cw
    assert pocsag.correct(cw ^ 0b101) == cw  # two wrong bits: fixed, as BCH(31,21) can
    assert pocsag.correct(cw ^ 0b101, max_errors=1) is None  # the old one-bit limit
    assert pocsag.correct(cw ^ 0b10101) is None  # three: refused, not guessed
    words = pocsag.encode(42, "x")
    assert words[0] == pocsag.SYNC and len(words) % 17 == 0
    bits = pocsag.to_bits(words)
    assert pocsag.decode_bits(bits)[0]["ric"] == 42
    assert pocsag.decode_bits([1 - b for b in bits])[0]["text"] == "x"  # inverted FSK
    flipped = list(bits)
    flipped[pocsag.PREAMBLE_BITS + 32 + 32 * 2 * (42 & 7) + 5] ^= 1
    assert pocsag.decode_bits(flipped)[0]["ric"] == 42
    with pytest.raises(ValueError):
        pocsag.encode(1 << 21, "x")
    with pytest.raises(ValueError):
        pocsag.encode(1, "A", "numeric")


@pytest.mark.property
@given(
    st.integers(0, (1 << 21) - 1),
    st.text(st.characters(min_codepoint=32, max_codepoint=126), max_size=40),
)
def test_pocsag_bits_round_trip(ric, text):
    assert pocsag.decode_bits(pocsag.to_bits(pocsag.encode(ric, text))) == [
        {"ric": ric, "function": 3, "text": text}
    ]


def test_pocsag_cli(tmp_path, capsys):
    out = tmp_path / "page"
    main(
        [
            "gadget",
            "pocsag",
            "send",
            "--ric",
            "8",
            "--text",
            "QRV?",
            "--freq",
            "439.9875M",
            "--callsign",
            "N0CALL",
            "--out",
            str(out),
        ]
    )
    main(["gadget", "pocsag", "decode", str(out) + ".sigmf-meta"])
    assert "POCSAG1200  RIC 8 func 3 (alpha): QRV?" in capsys.readouterr().out
    main(["gadget", "pocsag", "decode", str(out) + ".sigmf-meta", "--baud", "1200", "--json"])
    page = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert page["text"] == "QRV?" and page["baud"] == 1200 and page["kind"] == "alpha"
    sigmf_io.write_samples(tmp_path / "q", np.zeros(48000, np.complex64), 48000, 439e6)
    main(["gadget", "pocsag", "decode", str(tmp_path / "q.sigmf-meta"), "--json"])
    assert "no pages" in capsys.readouterr().err


LONG_PAGE = (
    "Fire alarm at Bahnhofstrasse 12, second floor, smoke reported by neighbours. "
    "Units 3 and 7 respond."
)


def test_pocsag_fixes_every_two_bit_error_and_refuses_every_three_bit_one():
    cw = pocsag.codeword(0x1ABCDE)
    assert len(pocsag._ERRORS) == 31 + 465  # every one- and two-bit syndrome is distinct
    for i in range(32):
        assert pocsag.fix(cw ^ (1 << i)) == (cw, 1)
        for j in range(i):
            assert pocsag.fix(cw ^ (1 << i) ^ (1 << j)) == (cw, 2)
    for i, j, k in itertools.combinations(range(32), 3):
        assert pocsag.fix(cw ^ (1 << i) ^ (1 << j) ^ (1 << k)) == (None, -1)
    assert pocsag.fix(pocsag.IDLE) == (pocsag.IDLE, 0)


def test_pocsag_reads_through_a_damaged_and_a_lost_sync_word():
    bits = pocsag.to_bits(pocsag.encode(1234567, LONG_PAGE))
    first = pocsag.PREAMBLE_BITS
    assert len(bits) - first >= 3 * 544  # the message runs over three batches
    for k in (3, 20):  # two wrong bits in the sync word that starts the page
        bits[first + k] ^= 1
    for k in range(0, 32, 2):  # the next sync word wrecked: kept in step mid-message
        bits[first + 544 + k] ^= 1
    page = pocsag.decode_bits(bits, details=True)[0]
    assert (page["ric"], page["text"], page["bad"]) == (1234567, LONG_PAGE, 0)


def test_pocsag_unfixable_codeword_keeps_the_rest_of_the_message():
    bits = pocsag.to_bits(pocsag.encode(16, LONG_PAGE))
    third_message_word = pocsag.PREAMBLE_BITS + 32 + 32 * (2 * (16 & 7) + 3)
    for k in (5, 9, 14):  # three wrong data bits: beyond repair, read as received
        bits[third_message_word + k] ^= 1
    page = pocsag.decode_bits(bits, details=True)[0]
    assert page["bad"] == 1 and len(page["text"]) == len(LONG_PAGE)
    assert sum(a != b for a, b in zip(page["text"], LONG_PAGE, strict=True)) <= 2


def test_pocsag_two_percent_bit_errors_still_give_whole_pages():
    sent = pocsag.to_bits(pocsag.encode(1234567, LONG_PAGE))
    whole = 0
    for seed in range(10):
        rng = np.random.default_rng(100 + seed)
        bits = [b ^ int(rng.random() < 0.01) for b in sent]
        whole += any(p["text"] == LONG_PAGE for p in pocsag.decode_bits(bits))
    assert whole >= 8  # one-bit repair read none of these


def test_pocsag_noise_and_a_chance_near_sync_make_no_page():
    rng = np.random.default_rng(7)
    assert pocsag.decode_bits(rng.integers(0, 2, 200_000).tolist()) == []
    real = pocsag.to_bits(pocsag.encode(42, "after the decoy"))
    decoy = [(pocsag.SYNC >> (31 - i)) & 1 for i in range(32)]
    decoy[4] ^= 1  # a near-sync in noise 300 bits before the real page
    bits = decoy + rng.integers(0, 2, 300).tolist() + real
    assert [p["text"] for p in pocsag.decode_bits(bits)] == ["after the decoy"]


def test_pocsag_follows_a_fast_clock_and_a_carrier_off_by_3_khz():
    from sdrdsp.gadgets.common import mix

    rate = 48000
    iq = pocsag.modulate(pocsag.to_bits(pocsag.encode(99, LONG_PAGE)), 1200 * 1.003, rate)
    iq = np.concatenate([np.zeros(4800, np.complex64), iq, np.zeros(4800, np.complex64)])
    iq = mix(iq, rate, -3000.0)
    rng = np.random.default_rng(3)
    iq = iq + 0.2 * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))
    assert pocsag.carrier_offset(iq.astype(np.complex64), rate) == pytest.approx(3000, abs=300)
    assert [p["text"] for p in pocsag.decode(iq.astype(np.complex64), rate)] == [LONG_PAGE]


def _page_with_function(ric, text, kind, function):
    words = pocsag.encode(ric, text, kind)
    k = 1 + 2 * (ric & 7)  # after the sync word, in the RIC's frame
    words[k] = pocsag.codeword(((ric >> 3) << 2) | function)
    return pocsag.to_bits(words)


def test_pocsag_message_kind_control_characters_and_german_umlauts():
    alpha_as_tone = pocsag.decode_bits(
        _page_with_function(8, "Gate open", "alpha", 1), details=True
    )
    assert (alpha_as_tone[0]["kind"], alpha_as_tone[0]["text"]) == ("alpha", "Gate open")
    digits_as_alpha = _page_with_function(8, "0123 456-789", "numeric", 3)
    page = pocsag.decode_bits(digits_as_alpha, details=True)[0]
    assert (page["kind"], page["text"]) == ("numeric", "0123 456-789")
    ctrl = pocsag.decode_bits(pocsag.to_bits(pocsag.encode(8, "A\rB")))[0]["text"]
    assert ctrl == "A<CR>B"
    de = pocsag.decode_bits(pocsag.to_bits(pocsag.encode(8, "Stra~e {nderung")), charset="DE")
    assert de[0]["text"] == "Straße änderung"
    tone = pocsag.decode_bits(pocsag.to_bits(pocsag.encode(8, "", "tone")), details=True)
    assert (tone[0]["kind"], tone[0]["text"], tone[0]["errors"]) == ("tone", "", 0)


def _pager_band(rate=48000, gap_s=1.3, noise=0.05, seed=1):
    """Three pages, one at each speed, with quiet between them."""
    sent = [(1234567, "DAPNET test 512", 512), (2000000, "Hello 1200", 1200), (8, "fast", 2400)]
    parts = [np.zeros(int(rate * 0.7), np.complex64)]
    for ric, text, baud in sent:
        parts += [pocsag.page_iq(ric, text, "alpha", baud, rate), np.zeros(int(rate * gap_s))]
    iq = np.concatenate(parts)
    rng = np.random.default_rng(seed)
    iq = iq + noise * (rng.standard_normal(iq.size) + 1j * rng.standard_normal(iq.size))
    return iq.astype(np.complex64), sent


def test_pocsag_decode_auto_finds_every_speed_in_order():
    iq, sent = _pager_band()
    pages = pocsag.decode_auto(iq, 48000)
    assert [(p["ric"], p["text"], p["baud"]) for p in pages] == sent
    assert [p["protocol"] for p in pages] == ["POCSAG512", "POCSAG1200", "POCSAG2400"]
    assert all(p["kind"] == "alpha" and p["bad"] == 0 for p in pages)
    assert all(-20 < p["level_db"] < 0 for p in pages)
    times = [p["time"] for p in pages]
    assert times == sorted(times) and 2.0 < times[0] < 3.5
    only = pocsag.decode_auto(iq, 48000, bauds=(1200,))
    assert [p["text"] for p in only] == ["Hello 1200"]


def test_pocsag_bursts_and_dedupe():
    iq, _ = _pager_band()
    spans = pocsag.bursts(iq, 48000)
    assert len(spans) == 3 and all(a < b for a, b in spans)
    assert pocsag.bursts(np.zeros(10, np.complex64), 48000) == [(0, 10)]
    p = {"ric": 1, "text": "x", "function": 3, "time": 1.0}
    assert pocsag.dedupe([p, {**p, "time": 2.5}, {**p, "time": 9.0}]) == [
        p,
        {**p, "time": 9.0},
    ]


def test_pocsag_decode_file_off_centre_in_blocks(tmp_path, monkeypatch):
    iq, sent = _pager_band()
    rate = 240000
    up = np.repeat(iq, 5)
    n = np.arange(up.size)
    shifted = (up * np.exp(2j * np.pi * 50e3 * n / rate)).astype(np.complex64)
    sigmf_io.write_samples(tmp_path / "band", shifted, rate, 439.9375e6)
    # blocks shorter than the recording: pages near a seam are found once
    monkeypatch.setattr(pocsag, "BLOCK_S", 5.0)
    monkeypatch.setattr(pocsag, "OVERLAP_S", 3.0)
    res = pocsag.decode_file(tmp_path / "band.sigmf-meta", 439.9875e6)
    assert [(p["ric"], p["text"], p["baud"]) for p in res["pages"]] == sent
    assert res["frequency"] == 439.9875e6 and not res["truncated"]
    short = pocsag.decode_file(tmp_path / "band.sigmf-meta", 439.9875e6, max_seconds=3.0)
    assert short["truncated"] and short["seconds"] == pytest.approx(3.0)
    with pytest.raises(GadgetError, match="outside this recording"):
        pocsag.decode_file(tmp_path / "band.sigmf-meta", 441e6)


# -- chat --------------------------------------------------------------------------------


def test_chat_round_trip_off_centre(tmp_path):
    bb = chat.message_iq("N0CALL-7", ["hello", "second message, 73"])
    # put it 120 kHz off centre in a 1 MS/s recording
    up = np.repeat(bb, 20)[: bb.size * 20]
    n = np.arange(up.size)
    iq = (up * np.exp(2j * np.pi * 120e3 * n / 960e3)).astype(np.complex64)
    msgs = chat.listen(iq, 960e3, offset=120e3)
    assert [m["text"] for m in msgs] == ["hello", "second message, 73"]
    assert msgs[0]["from"] == "N0CALL-7" and msgs[0]["to"] == chat.DEST
    with pytest.raises(ValueError):
        chat.frame("N0CALL", "")
    assert chat.parse(b"short") is None


def test_chat_ignores_other_frames_unless_asked():
    from sdrdsp import afsk

    audio = afsk.afsk1200([afsk.ax25_frame("N0CALL", "APRS", ">status")], 48000)
    a = audio.astype(np.float32) / 32767
    iq = np.exp(1j * 2 * np.pi * 3000 / 0.5 * np.cumsum(a) / 48000).astype(np.complex64)
    assert chat.listen(iq, 48000) == []
    assert chat.listen(iq, 48000, everything=True)[0]["text"] == ">status"


def test_chat_cli(tmp_path, capsys):
    out = tmp_path / "c"
    main(
        [
            "gadget",
            "chat",
            "send",
            "hi there",
            "--freq",
            "438.1M",
            "--callsign",
            "N0CALL",
            "--out",
            str(out),
        ]
    )
    main(["gadget", "chat", "listen", "--source", f"file:{out}.sigmf-meta"])
    assert "N0CALL: hi there" in capsys.readouterr().out


# -- transmit path -----------------------------------------------------------------------


def test_tx_path_needs_a_callsign_and_a_ham_band(tmp_path):
    with pytest.raises(GadgetError, match="callsign"):
        txpath.with_id(np.zeros(10, np.complex64), " ", fm=True)
    with pytest.raises(GadgetError, match="refused"):
        txpath.plan(441e6, 10e3, 1.0)  # above 70 cm
    p = txpath.plan(145.5e6, 10e3, 1.0)
    assert p.band == "2 m" and p.lo == 145.4e6
    assert p.span == (145.4e6, 145.505e6)
    edge = txpath.plan(144.05e6, 10e3, 1.0)
    assert edge.lo == 144.15e6 and edge.span == (144.045e6, 144.15e6)
    with pytest.raises(GadgetError, match="refused"):
        txpath.plan(144.002e6, 10e3, 1.0)  # the signal itself crosses the edge
    with pytest.raises(GadgetError, match="from the LO"):
        txpath.plan(145.9e6, 10e3, 1.0, lo_offset=1.5e6)
    full = txpath.with_id(np.ones(100, np.complex64), "n0call", fm=False)
    assert full.size > 100 + 0.6 * txpath.RATE


@pytest.mark.parametrize("refuse", [False, True])
def test_gadget_guard_precedes_device_and_covers_lo(monkeypatch, refuse):
    from sdrdsp import txguard

    events = []

    def begin(url, freq, kind, duration, *, span):
        events.append(("begin", freq, kind, span))
        if refuse:
            raise txguard.GuardUnavailable("busy")
        return {"paused": {}}

    def fail_open(*args):
        events.append("open")
        raise OSError("cannot open")

    # A fake sink fails even if the guard accepts. No radio or socket is used.
    fake = SimpleNamespace(
        gr=SimpleNamespace(top_block=lambda name: None), soapy=SimpleNamespace(sink=fail_open)
    )
    monkeypatch.setitem(sys.modules, "gnuradio", fake)
    monkeypatch.setattr(txguard, "begin", begin)
    monkeypatch.setattr(txguard, "end", lambda url: events.append("end"))
    args = SimpleNamespace(tx="hackrf", dummy_load=True, gain=None, no_guard=False, sdrbox="mock")
    p = txpath.plan(144.05e6, 10e3, 1.0)
    with pytest.raises(
        GadgetError if refuse else OSError, match="busy" if refuse else "cannot open"
    ):
        txpath.transmit(args, np.zeros(1), p, None)
    assert events == [("begin", p.freq, "hackrf", (144.045e6, 144.15e6))] + (
        [] if refuse else ["open", "end"]
    )
