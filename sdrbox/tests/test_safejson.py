import json

import pytest

from sdrbox import safejson


@pytest.mark.parametrize(
    "text, want",
    [
        ('{"t": NaN, "u": [1, -Infinity]}', {"t": None, "u": [1, None]}),
        ('{"t": 1e999, "u": 1e-3}', {"t": None, "u": 0.001}),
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
