"""Property-based tests: the parsers and pure helpers hold their promises for
any input, not only for the examples someone thought of.

Hypothesis generates the inputs. In pull requests every run uses the same
fixed examples (profile "ci", see conftest.py), so a red build is never luck;
the nightly workflow runs the "nightly" profile with many more, random ones.
When it finds a failure it prints the smallest input that still fails: add
that input to the matching example-based test as a regression case.
"""

from __future__ import annotations

import math
import string

import pytest
import yaml
from hypothesis import assume, example, given
from hypothesis import strategies as st

from sdrbox import backup, store, units
from sdrbox import config as cfg

pytestmark = pytest.mark.property

# -- frequencies -------------------------------------------------------------

SUFFIXES = {"": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}


@given(st.integers(min_value=0, max_value=10**10))
def test_hz_round_trips_through_the_short_form(hz):
    """format_hz is for people, but what it prints must parse back closely."""
    text = units.format_hz(hz).replace(" ", "").removesuffix("Hz")
    back = units.parse_hz(text)
    # %g keeps six significant digits.
    assert math.isclose(back, hz, rel_tol=1e-5, abs_tol=1)


@given(
    st.decimals(min_value=0, max_value=10_000, places=4, allow_nan=False),
    st.sampled_from(sorted(SUFFIXES)),
    st.sampled_from(["", "Hz", "hz"]),
)
def test_hz_suffixes_scale(number, suffix, unit):
    assert units.parse_hz(f"{number}{suffix}{unit}") == round(float(number) * SUFFIXES[suffix])


@given(st.one_of(st.text(max_size=20), st.floats(), st.integers(), st.booleans()))
@example("inf")
@example("1e400M")
@example(float("nan"))
@example(float("-inf"))
def test_hz_never_raises_anything_but_valueerror(value):
    """A bad frequency in the stations file must be a clear message, never a crash."""
    try:
        hz = units.parse_hz(value)
    except ValueError:
        return
    assert isinstance(hz, int)


# -- the stations file -------------------------------------------------------

scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**12), max_value=10**12),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=8),
)
values = st.recursive(
    scalars,
    lambda inner: st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.text(max_size=6), inner, max_size=3)
    ),
    max_leaves=10,
)
KEYS = ["device", "run", "freq", "rate", "gain", "decoder", "profiles", "offset", "autostart"]


@st.composite
def stations_files(draw):
    """Mostly-plausible stations files with something wrong somewhere: the
    likeliest shape of a hand-edited file."""
    devices = draw(
        st.dictionaries(
            st.sampled_from(["rtl", "airspy", "hackrf"]),
            st.one_of(
                st.fixed_dictionaries(
                    {"match": st.one_of(st.just({"driver": "rtlsdr"}), values)},
                    optional={"ppm": values, "options": values, "power": values, "clock": values},
                ),
                values,
            ),
            max_size=3,
        )
    )
    station = st.fixed_dictionaries(
        {},
        optional={
            "device": st.one_of(st.sampled_from(["rtl", "airspy", "nope"]), values),
            "run": st.one_of(st.sampled_from(list(cfg.RUN_TYPES)), values),
            "freq": st.one_of(st.sampled_from(["145.5M", "1090M", "x"]), values),
            "rate": values,
            "gain": values,
            "decoder": values,
            "profiles": values,
            "offset": values,
            "autostart": values,
        },
    )
    stations = draw(st.dictionaries(st.text(max_size=6), st.one_of(station, values), max_size=3))
    data = {"devices": devices, "stations": stations}
    if draw(st.booleans()):
        data["remotes"] = draw(values)
    return draw(st.one_of(st.just(data), values))


@given(stations_files())
@example({"devices": [1, 2]})
@example({"devices": {"rtl": {"match": {"a": "b"}, "options": "x"}}})
@example({"devices": {"rtl": {"match": {"a": "b"}}}, "stations": {"s": {"device": []}}})
@example(
    {
        "devices": {"rtl": {"match": {"a": "b"}}},
        "stations": {"s": {"device": "rtl", "run": "free", "gain": "high"}},
    }
)
@example(
    {
        "devices": {"rtl": {"match": {"a": "b"}}},
        "stations": {"s": {"device": "rtl", "run": "free", "freq": float("inf")}},
    }
)
@example(
    {
        "devices": {"rtl": {"match": {"a": "b"}}},
        "stations": {"s": {"device": "rtl", "run": "openwebrx", "profiles": 5}},
    }
)
@example({"devices": {"rtl": {"match": {"a": "b"}}}, "stations": []})
def test_any_stations_file_is_accepted_or_refused_with_a_message(data):  # fmt: skip
    """`sdrbox check` must answer with a ConfigError, never a traceback."""
    try:
        conf = cfg.parse(data)
    except cfg.ConfigError as exc:
        assert str(exc)
        return
    # Whatever is accepted is well formed.
    for s in conf.stations.values():
        assert s.device in conf.devices and s.run in cfg.RUN_TYPES
        assert s.freq is None or isinstance(s.freq, int)
        assert s.gain is None or math.isfinite(s.gain)
        assert all(isinstance(p, str) for p in s.profiles)
    for d in conf.devices.values():
        assert d.match and math.isfinite(d.ppm)


@given(stations_files())
def test_load_matches_parse(tmp_path_factory, data):
    """Through a YAML file the answer is the same as for the parsed mapping."""
    try:
        text = yaml.safe_dump(data)
    except yaml.YAMLError:
        assume(False)
    path = tmp_path_factory.mktemp("cfg") / "stations.yaml"
    path.write_text(text)
    try:
        direct = cfg.parse(yaml.safe_load(text) or {})  # an empty file is an empty config
    except cfg.ConfigError:
        with pytest.raises(cfg.ConfigError):
            cfg.load(path)
        return
    assert cfg.load(path) == direct


# -- the message store's line parsers ------------------------------------------


@given(st.text(max_size=200))
@example("[0.4] N0CALL>APRS,WIDE1-1:")
@example("POCSAG1200: Address:")
@example("{")
def test_decoder_line_parsers_never_crash(line):
    for parse in (store.parse_direwolf, store.parse_multimon):
        out = parse(line)
        assert out is None or isinstance(out, dict)


@given(st.one_of(st.none(), st.floats(), st.text(max_size=40), st.integers()))
@example("2026-12-13T10:00:00Z")
@example("9999-99-99")
def test_parse_time_returns_a_finite_epoch_or_none(value):
    try:
        ts = store.parse_time(value, now=1_800_000_000.0)
    except ValueError as exc:  # the documented refusal, shown to the user
        assert "bad time" in str(exc)
        return
    assert ts is None or (isinstance(ts, float) and math.isfinite(ts))


json_values = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=12)),
    lambda inner: st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.text(max_size=8), inner, max_size=4)
    ),
    max_leaves=12,
)


@given(st.dictionaries(st.text(max_size=8), json_values, max_size=6), st.text(max_size=10))
def test_classify_and_search_text_accept_any_decode(data, station):
    kind, ident, label = store.classify(data)
    assert isinstance(kind, str) and kind
    assert ident is None or isinstance(ident, str)
    assert label is None or isinstance(label, str)
    assert isinstance(store._search_text(station or "s", kind, data), str)


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["aprs", "adsb", "ism"]),
            st.dictionaries(
                st.sampled_from(["text", "model", "hex", "flight", "src"]),
                st.text(alphabet=string.printable, max_size=20),
                max_size=4,
            ),
            st.floats(min_value=1e9, max_value=2e9),
        ),
        max_size=25,
    ),
    st.floats(min_value=1e9, max_value=2e9),
)
def test_store_keeps_messages_and_search_index_in_step(rows, cutoff):
    """After any mix of inserts and a purge, the full-text index holds exactly
    the rows the messages table holds, and nothing older than the cutoff."""
    s = store.Store(":memory:")
    try:
        s.add_many([(station, data, ts, None) for station, data, ts in rows])
        gone = s.purge(cutoff)
        assert gone == sum(1 for *_, ts in rows if ts < cutoff)
        ids = {r[0] for r in s._db.execute("SELECT id FROM messages")}
        if s.fts:
            assert {r[0] for r in s._db.execute("SELECT rowid FROM messages_fts")} == ids
        assert all(r[0] >= cutoff for r in s._db.execute("SELECT ts FROM messages"))
        assert s.count() == len(ids)
    finally:
        s.close()


@given(st.text(max_size=30))
@example("=HYPERLINK(1)")
@example("\t=1")
def test_csv_cells_never_start_a_formula(value):
    cell = store.Store._csv_cell(value)
    assert cell[:1] not in ("=", "+", "-", "@", "\t", "\r")
    assert cell.lstrip("'") == value or cell == value


@given(
    st.lists(st.dictionaries(st.sampled_from(["text", "src"]), st.text(max_size=15)), max_size=8)
)
def test_csv_export_has_one_row_per_message(datas):
    import csv
    import io

    s = store.Store(":memory:")
    try:
        for i, d in enumerate(datas):
            s.add("st", d, received=1e9 + i)
        rows = list(csv.reader(io.StringIO(s.export_csv())))
        assert len(rows) == len(datas) + 1
    finally:
        s.close()


# -- backups --------------------------------------------------------------------


@given(st.lists(st.sampled_from(["items", "a", "..", ".", "", "b c", "/"]), min_size=1, max_size=5))
def test_restore_never_writes_outside_its_tree(parts):
    name = "/".join(parts)
    if backup._safe_member(name):
        assert not name.startswith("/") and ".." not in name.split("/")
