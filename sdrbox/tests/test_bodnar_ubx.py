"""Synthetic interrupt reports. Neither a physical clock nor a GPS position is needed."""

import json

import pytest

from sdrbox import bodnar_ubx as ubx


class Reports:
    """Only the input endpoint is available for passive sampling."""

    def __init__(self, frames):
        self.frames = iter(frames)
        self.waits = []

    def read_input(self, size, timeout):
        assert size == 64
        self.waits.append(timeout)
        return next(self.frames, b"")


def message(kind, payload):
    # UBX CK_B as a weighted sum, independent of the streaming accumulator.
    data = kind + len(payload).to_bytes(2, "little") + payload
    a = sum(data)
    b = sum((len(data) - i) * v for i, v in enumerate(data))
    return b"\xb5\x62" + data + bytes([a % 256, b % 256])


def pvt(fix=3, valid=True):
    data = bytearray(92)
    data[4:11] = b"private"
    data[20:24] = bytes([fix, int(valid), 0, 7])
    data[24:32] = b"location"
    return message(b"\x01\x07", data)


def sat(count=2):
    data = bytearray(8 + 12 * count)
    data[4:6] = bytes([1, count])
    for i in range(count):
        start = 8 + 12 * i
        data[start : start + 3] = bytes([2 * (i % 2), i + 1, 43 - i % 30])
        data[start + 8] = 9 if i % 2 == 0 else 1
    return message(b"\x01\x35", data)


def report(chunk):
    return b"\x01\x83" + chunk


def packets(data, size=62):
    return [report(data[i : i + size]) for i in range(0, len(data), size)]


def sample(data):
    return ubx.read_telemetry(Reports(packets(data)))


@pytest.mark.parametrize("split", [1, 2, 3, 4, 5, 6, 50, 61, 62])
def test_only_marked_frames_contribute_and_sample_stops_early(split):
    data = pvt() + sat() + b"\xff" * 12
    frames = [report(data[:split]), b"\xff\x04" + sat(0), *packets(data[split:])]
    t = Reports([*frames, report(sat(0))])
    result = ubx.read_telemetry(t)
    assert len(t.waits) == len(frames)
    assert result["available"] and not result["note"]
    assert result["stats"]["reports"] == len(frames)
    assert result["stats"]["data_reports"] == len(frames) - 1
    assert result["stats"]["decoded"] == 2
    assert result["fix"] == "3D" and result["fix_ok"] is True
    assert result["seen"] == 2 and result["used"] == 1
    assert result["satellites"] == [
        {"gnss": "GPS", "sv": 1, "cno": 43, "used": True},
        {"gnss": "Galileo", "sv": 2, "cno": 42, "used": False},
    ]
    # No coordinate, time, raw packet, or unsanitised device data fields.
    assert result.keys() == {
        "available",
        "clock",
        "receiver_data",
        "note",
        "stats",
        "fix",
        "fix_ok",
        "used",
        "seen",
        "satellites",
    }
    assert all(type(n) is int for n in result["stats"].values())
    assert result["clock"] == {"sat_lock": False, "pll_lock": False, "loss_count": 1}
    assert result["receiver_data"] is True
    assert "private" not in json.dumps(result)


def test_partial_sample_is_distinct_from_no_fix_or_zero_reported_satellites():
    missing = ubx.read_telemetry(Reports([]))
    assert not missing["available"] and "No clock reports" in missing["note"]
    assert missing["receiver_data"] is None and all(v is None for v in missing["clock"].values())
    idle = ubx.read_telemetry(Reports([b"\0\x04" + sat(0)]))
    assert not idle["available"] and "No UBX stream" in idle["note"]
    assert idle["seen"] is idle["used"] is idle["fix"] is None
    empty = sample(sat(0))
    assert empty["available"] and empty["seen"] == empty["used"] == 0
    assert empty["fix"] is empty["fix_ok"] is None and "NAV-PVT" in empty["note"]
    only_fix = sample(pvt(5))
    assert only_fix["fix"] == "time only" and only_fix["used"] == 7
    assert only_fix["seen"] is None and "NAV-SAT" in only_fix["note"]
    invalid = sample(sat() + pvt(0, False))
    assert invalid["fix"] == "no fix" and invalid["fix_ok"] is False
    assert invalid["used"] == 1
    assert sample(pvt(0, True))["fix_ok"] is False


def test_clock_flags_and_receiver_fix_remain_independent():
    frames = [b"\0\x03", *packets(pvt() + sat())]
    frames[-1] = b"\2\x81" + frames[-1][2:]
    result = ubx.read_telemetry(Reports(frames))
    assert result["clock"] == {"sat_lock": False, "pll_lock": True, "loss_count": 2}
    assert result["fix"] == "3D" and result["fix_ok"] is True


@pytest.mark.parametrize("frames", [[], [b"\x01"], [b"\x00\x80"], [bytes(65)], [b"\3\x01"]])
def test_no_polls_without_a_receiver_capable_report(frames):
    result = ubx.read_telemetry(
        Reports(frames), ask=lambda _: pytest.fail("sent a query without report capacity")
    )
    assert not result["available"] and result["fix"] is None
    if frames == [b"\3\x01"]:
        assert "Two-byte" in result["note"] and result["receiver_data"] is False
        assert result["clock"] == {"sat_lock": False, "pll_lock": True, "loss_count": 3}
    else:
        assert result["receiver_data"] is None


def test_poll_time_counts_against_the_sample_deadline():
    stream = Reports([bytes(64)] * 2)
    asked = []
    ubx.read_telemetry(stream, ask=asked.append, clock=iter([0, 0, 1.95, 2.01]).__next__)
    assert asked == [ubx.NAV_PVT]
    assert stream.waits == [2.0]


def test_bad_messages_resynchronise_without_decoding_nested_data():
    unknown = message(b"\x0a\x04", sat())
    corrupt = sat()[:-1] + bytes([sat()[-1] ^ 1])
    too_large = b"\xb5\x62\x01\x35\xff\xff"
    result = sample(unknown + corrupt + too_large + pvt() + sat(0))
    assert result["seen"] == result["used"] == 0
    assert result["stats"]["checksum_errors"] == 1
    assert result["stats"]["malformed"] == 1
    assert result["stats"]["unknown"] == 1
    assert result["stats"]["decoded"] == 2


@pytest.mark.parametrize(
    "invalid",
    [
        message(ubx.NAV_PVT, bytes(83)),
        message(ubx.NAV_PVT, bytes(91)),
        pvt(6),
        message(ubx.NAV_SAT, bytes(7)),
        message(ubx.NAV_SAT, bytes(8)),  # unsupported version
        message(ubx.NAV_SAT, bytes(4) + b"\x01\x01\0\0"),  # missing SV
        message(ubx.NAV_SAT, bytes(4) + b"\x01\0\0\0" + bytes(12)),  # extra SV
        sat(65),
    ],
)
def test_layout_checks_before_publication(invalid):
    result = sample(invalid)
    assert result["stats"]["malformed"] == 1
    assert not result["available"] and result["note"]
    assert result["seen"] is result["used"] is result["fix"] is None
    assert result["satellites"] == []


def test_largest_list_and_partial_packet_recovery():
    result = sample(sat(64))
    assert result["seen"] == len(result["satellites"]) == 64
    assert result["used"] == 32
    for partial in (pvt()[:4], pvt()[:-2]):
        result = sample(partial)
        assert not result["available"] and result["stats"]["truncated"] == 1
    # A truncated long message must not hide a complete subsequent packet.
    result = sample(sat(64)[:10] + pvt())
    assert result["stats"]["truncated"] == 1 and result["fix"] == "3D"


def test_short_and_oversize_reports_cannot_splice_a_valid_message():
    for bad in (b"\xff", report(b""), bytes(65)):
        assert "Malformed" in ubx.read_telemetry(Reports([bad]))["note"]
        result = ubx.read_telemetry(Reports([report(sat()[:20]), bad, report(sat()[20:])]))
        assert not result["available"] and result["stats"]["malformed"] == 1


def test_infinite_input_and_slow_source_have_independent_limits():
    stream = Reports([report(b"\xff" * 62)] * (ubx.MAX_REPORTS + 8))
    result = ubx.read_telemetry(stream, timeout=200, clock=lambda: 0)
    assert len(stream.waits) == result["stats"]["reports"] == ubx.MAX_REPORTS
    assert max(stream.waits) == 2
    slow = Reports([report(b"\xff")] * 40)
    ubx.read_telemetry(slow, timeout=1.5, clock=iter([0, 0, 1, 1.5]).__next__)
    assert slow.waits == [1.5, 0.5]
    ubx.read_telemetry(slow, timeout=0)
    assert len(slow.waits) == 2


def test_device_failure_does_not_retry_or_carry_data_to_another_session():
    def broken():
        yield report(sat()[:16])
        raise OSError("device disconnected")

    with pytest.raises(OSError, match="disconnected"):
        ubx.read_telemetry(Reports(broken()))
    assert not sample(sat()[16:])["available"]


def test_messages_once_a_second_are_found_in_a_busy_report_stream():
    """A real LBE-1418 sends 250 reports per second and one navigation set (#206)."""
    idle = bytes([0, 0])
    now = iter(i * 0.002 for i in range(10_000))
    frames = [idle] * 300 + packets(pvt()) + [idle] * 300
    result = ubx.read_telemetry(Reports(frames), clock=lambda: next(now))
    assert result["fix"] == "3D" and result["stats"]["reports"] > 300


def svinfo(*sats):
    """NAV-SVINFO (u-blox 7): channel, sv, flags, quality, C/N0, elevation, azimuth, residual."""
    data = bytearray(8)
    data[4] = len(sats)
    for sv, flags, cno in sats:
        data += bytes([0, sv, flags, 7, cno, 45, 0, 1, 0, 0, 0, 0])
    return message(b"\x01\x30", data)


def test_older_receivers_layouts_are_read():
    """The u-blox 7 in an LBE-1418 sends a shorter fix and NAV-SVINFO, not NAV-SAT."""
    result = sample(message(b"\x01\x07", pvt()[6:90]) + svinfo((5, 1, 40), (70, 0, 12)))
    assert result["fix"] == "3D" and result["fix_ok"] is True
    assert (result["seen"], result["used"]) == (2, 1)
    assert result["satellites"] == [
        {"gnss": "GPS", "sv": 5, "cno": 40, "used": True},
        {"gnss": "GLONASS", "sv": 6, "cno": 12, "used": False},
    ]
    short = message(b"\x01\x30", bytes(4) + b"\x02\0\0\0" + bytes(12))
    assert sample(short)["stats"]["malformed"] == 1


class Receiver(Reports):
    """Sends status reports only, and answers the polls it knows."""

    def __init__(self, answers):
        super().__init__([])
        self.answers, self.asked, self.queue = answers, [], []

    def ask(self, command):
        self.asked.append(command)
        self.queue += packets(self.answers.get(command, b""))

    def read_input(self, size, timeout):
        self.waits.append(timeout)
        return self.queue.pop(0) if self.queue else b"\0\0" + bytes(62)


def test_asking_polls_each_message_once_and_stops_when_answered():
    old = Receiver({ubx.NAV_PVT: pvt(), ubx.NAV_SVINFO: svinfo((5, 1, 40))})
    ticks = iter(i * 0.004 for i in range(10_000))
    result = ubx.read_telemetry(old, clock=lambda: next(ticks), ask=old.ask)
    assert old.asked == [ubx.NAV_PVT, ubx.NAV_SVINFO]
    assert result["fix"] == "3D" and result["used"] == 1 and not result["note"]
    silent = Receiver({})
    ticks = iter(i * 0.004 for i in range(10_000))
    result = ubx.read_telemetry(silent, clock=lambda: next(ticks), ask=silent.ask)
    assert silent.asked == [ubx.NAV_PVT, ubx.NAV_SVINFO, ubx.NAV_SAT]
    assert not result["available"] and "did not answer" in result["note"]
