import json

import pytest
from fastapi.encoders import jsonable_encoder

from sdrbox import safejson


@pytest.mark.parametrize(
    "text, want",
    [
        ('{"t": NaN, "u": [1, -Infinity]}', {"t": None, "u": [1, None]}),
        ('{"t": 1e999, "u": 1e-3}', {"t": None, "u": 0.001}),
        (f'{{"t": {"1" * 290}e99, "u": {"9" * 400}}}', {"t": None, "u": None}),
        (r'{"call": "HB9\ud800XYZ"}', {"call": "HB9\ufffdXYZ"}),
        (r'{"\udc00": 1}', {"\ufffd": 1}),
        (r'{"text": "\ud83d\ude00 NaN"}', {"text": "\U0001f600 NaN"}),
        ('{"plain": 144.8, "n": 12}', {"plain": 144.8, "n": 12}),
    ],
)
def test_what_is_read_can_be_written(text, want):
    value = safejson.loads(text)
    assert value == want
    json.dumps(value, allow_nan=False, ensure_ascii=False).encode()


def test_no_json_is_still_an_error():
    with pytest.raises(ValueError):
        safejson.loads("NaN,")


@pytest.mark.parametrize("core", ["1", "NaN"])
def test_what_is_too_deep_ends_at_a_level_the_dashboard_can_write(core):
    """A line of 6 kB, 3000 lists deep: /api/feed and /api/messages answered HTTP 500."""
    lists = lambda n: "[" * n + core + "]" * n  # noqa: E731
    value = safejson.loads(f'{{"id": 7, "a": {lists(3000)}}}')
    jsonable_encoder(value)
    assert value["id"] == 7 and json.dumps(value["a"]) == "[" * 49 + "null" + "]" * 49
    assert safejson.loads(f'{{"a": {lists(40)}, "b": 1}}')["b"] == 1
    # Deeper than Python reads on any system, and what follows is still there.
    far = safejson.loads(f'{{"a": [{lists(60_000)}, "x"], "b": {lists(3000)}, "c": 2}}')
    assert far["a"][1] == "x" and far["c"] == 2


@pytest.mark.parametrize("depth", [49, 50, 51, 52, 400, 499, 501, 900])
def test_the_limit_is_the_same_for_short_and_long_texts(depth):
    """Few brackets are read first and looked at afterwards, many the other way round."""
    want = depth if depth <= safejson.MAX_DEPTH else safejson.MAX_DEPTH
    for start, end, first in (("[", "]", lambda v: v[0]), ('{"a":', "}", lambda v: v["a"])):
        value, found = safejson.loads(start * depth + "7" + end * depth), 0
        while isinstance(value, list | dict):
            value, found = first(value), found + 1
        assert (found, value) == (want, 7 if depth == want else None)


def test_brackets_in_a_string_are_no_depth():
    text = json.dumps({"a": "[{" * 100 + '\\"[', "b": [[1]] * 60})
    assert safejson.loads(text) == json.loads(text)
    for wrong in ("[" * 100, "[" * 60 + "]" * 61, "[" * 60 + '"' + '\\"' * 50_000):
        with pytest.raises((ValueError, RecursionError)):
            safejson.loads(wrong)
