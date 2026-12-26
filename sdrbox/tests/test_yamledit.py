"""Changing the stations file in place: only what differs, comments kept (sdrbox.yamledit)."""

import copy

import pytest
import yaml
from hypothesis import assume, given
from hypothesis import strategies as st
from sdrbox.yamledit import MAX_TEXT, revise

from sdrbox import config as cfg

FILE = """\
# The box in the hall.
devices:
  rtl:     {match: {driver: rtlsdr}}  # by the window
  airspy:            # on the roof
    match: {driver: airspy, serial: "0012"}
    ppm: 1.5         # measured in June
    options:
      bitpack: 1

stations:
  # Aircraft, around the clock.
  adsb: {device: rtl, run: decoder, decoder: readsb, freq: 1090M}
  # Only in winter.
  hf:
    device: airspy   # the big one
    run: openwebrx
    profiles:
      - 40m
      - 20m
  # The end of the stations.

regions: [CH, FR]    # both sides of the lake
"""


def change(text, edit):
    """What revise() makes of `text` after `edit` changed what it says."""
    data = yaml.safe_load(text)
    edit(data)
    out = revise(text, copy.deepcopy(data))
    assert out is not None and yaml.safe_load(out) == data
    return out


def lines(text):
    return text.splitlines()


def differ(before, after):
    """(lines that went, lines that came), in order."""
    old, new = lines(before), lines(after)
    return [ln for ln in old if ln not in new], [ln for ln in new if ln not in old]


def test_nothing_to_change_is_the_same_text():
    assert revise(FILE, yaml.safe_load(FILE)) == FILE


def test_a_value_is_replaced_where_it_stands():
    out = change(FILE, lambda d: d["devices"]["airspy"].update(ppm=2))
    assert differ(FILE, out) == (
        ["    ppm: 1.5         # measured in June"],
        ["    ppm: 2         # measured in June"],
    )
    out = change(FILE, lambda d: d["stations"]["adsb"].update(freq="978M"))
    assert "freq: 978M}" in out and len(differ(FILE, out)[1]) == 1


def test_keys_come_and_go_in_both_layouts():
    def edit(d):
        d["devices"]["rtl"]["bias_tee"] = True
        d["devices"]["airspy"]["clock"] = "external"
        del d["stations"]["hf"]["device"]
        del d["stations"]["adsb"]["decoder"]

    out = change(FILE, edit)
    assert "  rtl:     {match: {driver: rtlsdr}, bias_tee: true}  # by the window" in out
    assert "      bitpack: 1\n    clock: external\n\nstations:" in out
    assert "  hf:\n    run: openwebrx" in out
    assert "adsb: {device: rtl, run: decoder, freq: 1090M}" in out


def test_a_new_entry_comes_after_the_last_one_and_lines_up():
    out = change(FILE, lambda d: d["devices"].update(hack={"match": {"driver": "hackrf"}}))
    assert "      bitpack: 1\n  hack:    {match: {driver: hackrf}}\n\nstations:" in out
    out = change(FILE, lambda d: d["stations"].update(free={"device": "rtl", "run": "free"}))
    # Before the comment that ends the section, not behind it.
    assert "      - 20m\n  free: {device: rtl, run: free}\n  # The end of the stations." in out


def test_an_entry_goes_with_its_lines_and_leaves_the_comments():
    out = change(FILE, lambda d: d["stations"].pop("hf"))
    gone, came = differ(FILE, out)
    assert came == [] and len(gone) == 6
    assert "  # Only in winter.\n  # The end of the stations." in out


def test_another_name_keeps_its_place():
    def edit(d):
        d["stations"] = {{"adsb": "planes"}.get(k, k): v for k, v in d["stations"].items()}

    out = change(FILE, edit)
    assert "  planes: {device: rtl, run: decoder, decoder: readsb, freq: 1090M}" in out
    assert list(yaml.safe_load(out)["stations"]) == ["planes", "hf"]


def test_a_list_and_a_block_are_written_on_one_line():
    out = change(FILE, lambda d: d["regions"].append("DE"))
    assert out.endswith("regions: [CH, FR, DE]    # both sides of the lake\n")
    out = change(FILE, lambda d: d["stations"]["hf"].update(profiles=["all"]))
    assert "    profiles: [all]\n  # The end" in out


@pytest.mark.parametrize("empty", ["stations:", "stations: {}", "stations:   # none yet"])
def test_the_first_entry_of_an_empty_section(empty):
    text = f"devices: {{r: {{match: {{driver: rtlsdr}}}}}}\n{empty}\n# end\n"
    out = change(text, lambda d: d.update(stations={"a": {"device": "r", "run": "free"}}))
    assert "\n  a: {device: r, run: free}\n# end\n" in out
    assert ("# none yet" in out) == ("# none yet" in empty)


REMARKS = """\
hf:
  profiles:  # my choice
    - 40m    # at night
    # and by day
    - 20m    # from noon
    - 10m    # rarely
  watch: {device: hf, # the big one
    # the club net
    freq: 7.1M, # on Sundays
    gain: 20 # low
    }
  bands: [40m, # night
    20m # day
    ]
"""


@pytest.mark.parametrize(
    ("edit", "gone", "came"),
    [
        # One more, one less, another order: each item keeps its own remark.
        (lambda d: d["profiles"].append("80m"), [], ["    - 80m"]),
        (lambda d: d["profiles"].remove("20m"), ["    - 20m    # from noon"], []),
        (lambda d: d["profiles"].insert(0, "80m"), [], ["    - 80m"]),
        (
            lambda d: d.update(profiles=["20m", "6m"]),
            ["    - 40m    # at night", "    - 10m    # rarely"],
            ["    - 6m"],
        ),
        # Another list altogether: what is said about the list stays, too.
        (
            lambda d: d.update(profiles=["all"]),
            ["  profiles:  # my choice", "    - 40m    # at night", "    - 20m    # from noon",
             "    - 10m    # rarely"],
            ["  profiles: [all]  # my choice"],
        ),
        # Between braces over several lines.
        (
            lambda d: d["watch"].pop("gain"),
            ["    gain: 20 # low"],
            ["     # low"],
        ),
        (
            lambda d: d["watch"].pop("device"),
            ["  watch: {device: hf, # the big one"],
            ["  watch: { # the big one"],
        ),
        (lambda d: d["bands"].append("80m"), ["    20m # day"], ["    20m, 80m # day"]),
        (lambda d: d["bands"].remove("20m"), ["    20m # day"], ["     # day"]),
        (
            lambda d: (d["watch"].pop("gain"), d["watch"].update(bw="2M")),
            ["    freq: 7.1M, # on Sundays", "    gain: 20 # low"],
            ["    freq: 7.1M, bw: 2M, # on Sundays", "     # low"],
        ),
    ],
)  # fmt: skip
def test_remarks_inside_a_list_or_between_braces_stay(edit, gone, came):
    out = change(REMARKS, lambda d: edit(d["hf"]))
    assert differ(REMARKS, out) == (gone, came)


def test_an_entry_of_a_list_with_another_value():
    text = "channels:\n  - freq: 446.00625M  # one\n    name: a\n  - {freq: 446.01875M}  # two\n"
    out = change(text, lambda d: d["channels"][1].update(name="b"))
    assert out == text.replace("446.01875M}", "446.01875M, name: b}")
    out = change(text, lambda d: d["channels"][0].update(name="c"))
    assert out == text.replace("name: a", "name: c")


def test_a_section_goes_without_what_is_commented_out_in_it():
    """`sdrbox fleet leave` takes the section away with its last box."""
    text = "a: 1\nremotes:\n  # pi4: {host: pi4.local}\n  attic:\n    host: h  # up\n# end\nb: 2\n"
    out = change(text, lambda d: d.pop("remotes"))
    assert out == "a: 1\n  # pi4: {host: pi4.local}\n# end\nb: 2\n"


def test_a_byte_order_mark_stays_in_front():
    text = "\ufeffa: 1  # one\nb: 2\n"
    assert change(text, lambda d: d.pop("a")) == "\ufeffb: 2\n"
    assert change(text, lambda d: d.update(c=3)) == text + "\nc: 3\n"


def test_new_sections_at_the_end():
    out = change(
        "devices: {}  # none", lambda d: d.update(regions=["CH"], licence={"country": "CH"})
    )
    assert out == "devices: {}  # none\n\nregions: [CH]\nlicence: {country: CH}\n"
    out = change("devices: {}\n", lambda d: d.update(remotes={"pi": {"host": "pi.local"}}))
    assert out == "devices: {}\n\nremotes:\n  pi: {host: pi.local}\n"
    # Nothing but comments so far.
    assert revise("# mine\n", {"regions": ["CH"]}) == "# mine\n\nregions: [CH]\n"


def test_everything_replaced_and_nothing_left():
    out = change("a: {x: 1, y: 2}\nb: 3\n", lambda d: d.update(a={"z": 1, "w": 2}))
    assert out == "a: {z: 1, w: 2}\nb: 3\n"
    out = change("a: {x: 1, y: 2, z: 3}\n", lambda d: d.update(a={"x": 1, "w": 2}))
    assert out == "a: {x: 1, w: 2}\n"
    assert change(FILE, lambda d: d.update(stations={})).count("stations: {}") == 1


def test_text_without_a_line_break_at_the_end():
    out = change("a:\n  b: {c: 1}", lambda d: d["a"].update(d={"c": 2}))
    assert out == "a:\n  b: {c: 1}\n  d: {c: 2}\n"


def test_long_text_and_what_yaml_reads_differently():
    odd = {"no": "no", "a: b": "# no comment", "n": None, "s": "two\nlines", "u": "Zürich", "": ""}
    out = change(FILE, lambda d: d.update(odd=odd))
    assert yaml.safe_load(out)["odd"] == odd
    text = "a: |\n  one\n  two\n\nb: >-\n  three\n"
    assert change(text, lambda d: d.update(a="x")) == "a: x\n\nb: >-\n  three\n"


@pytest.mark.parametrize(
    "text",
    [
        "a: &x {n: 1}\nb: *x\n",  # changing one would change the other
        "a: &x {n: 1}\nb: {<<: *x, m: 2}\n",
        "b: {n: 1}\nb: {n: 1}\n",  # the same key twice
        "b: {n: 1}\n...\n",  # a new key would start a second document
        "[1, 2]\n",
        "a: [\n",
    ],
)
def test_a_layout_it_does_not_know_is_left_alone(text):
    assert revise(text, {"a": {"n": 2}, "b": {"n": 3}, "c": 1}) is None


def test_a_huge_text_is_left_alone():
    assert revise("# " + "x" * MAX_TEXT, {"a": 1}) is None


def test_the_packaged_example_keeps_every_comment(example_config_path):
    text = example_config_path.read_text()

    def edit(d):
        d["devices"]["bladerf"] = {
            "match": {"driver": "bladerf", "serial": "0123"},
            "options": {"xb200": "auto"},
        }
        d["stations"]["new"] = {"device": "hackrf", "run": "free", "autostart": False}
        d["licence"] = {"country": "CH", "callsign": "HB9XYZ"}

    out = change(text, edit)
    assert cfg.parse(yaml.safe_load(out)).stations["new"].run == "free"
    was = [ln for ln in lines(text) if "#" in ln]
    assert [ln for ln in lines(out) if ln in was] == was


# -- any change to any file of this shape -----------------------------------------

names = st.sampled_from(["a", "b", "c", "no", "x-1", "1090", "two words", "#x"])
leaves = st.one_of(
    st.none(), st.booleans(), st.integers(-9, 9), st.sampled_from(["1M", "# x", "", "é: b", "- 1"])
)
values = st.recursive(
    leaves,
    lambda inner: st.one_of(st.lists(inner, max_size=2), st.dictionaries(names, inner, max_size=3)),
    max_leaves=8,
)
documents = st.dictionaries(names, values, max_size=4)


@pytest.mark.property
@given(documents, documents, st.sampled_from([None, True, False]))
def test_whatever_changes_the_result_means_it(old, new, layout):
    """In the layouts PyYAML writes itself (one line, blocks, or both) every change
    is possible, as long as something of the file stays, and no comment is lost."""
    assume(set(old) & set(new))
    text = yaml.safe_dump(old, default_flow_style=layout, sort_keys=False)
    about = 0
    if not text.startswith("{"):  # a comment above every section
        out = []
        for line in text.splitlines(keepends=True):
            if line[0] not in " -":
                out.append(f"# about {line}")
                about += 1
            out.append(line)
        text = "".join(out)
    assume(yaml.safe_load(text) == old)
    out = revise(text, new)
    assert out is not None and yaml.safe_load(out) == new, text
    assert sum(line.startswith("# about ") for line in out.splitlines()) == about
