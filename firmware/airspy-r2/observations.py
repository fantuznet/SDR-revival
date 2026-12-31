# SPDX-License-Identifier: GPL-3.0-or-later
"""Summarise a saved R2 block trace from stdin. No device access or live USB metadata."""

import argparse
import json
import sys
from collections import Counter

MAX_LINE, MAX_BYTES, MAX_BLOCKS = 1024, 4 << 20, 16384
MAX_AGE_NS = 2_000_000_000
U32 = 0xFFFFFFFF
SAMPLES = 4096  # Real ADC samples per completed alpha.2 stage, including packed mode.


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


def rows(stream):
    remaining = MAX_BYTES
    for _ in range(MAX_BLOCKS + 1):  # Includes the header.
        line = stream.readline(min(remaining, MAX_LINE) + 1)
        if not line:
            return
        if len(line) > min(remaining, MAX_LINE):
            raise ValueError("trace or line too long")
        remaining -= len(line)
        item = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(item, dict):
            raise ValueError("expected a JSON object")
        yield item
    if stream.read(1):
        raise ValueError("too many blocks")


def number(value, maximum=U32):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("invalid unsigned integer")
    return value


def startup(header):
    if header.keys() - {"source", "iq_rate", "si5351c_read"}:
        raise ValueError("unknown header field")
    if header.get("source") not in ("recorded", "simulated") or number(
        header.get("iq_rate")
    ) not in (2_500_000, 10_000_000):
        raise ValueError("expected source and IQ rate")
    if "si5351c_read" not in header:
        return "unknown"
    trace = header["si5351c_read"]
    if type(trace) is not list or len(trace) != 4:
        raise ValueError("expected four startup observations")
    for value in trace:
        number(value, 255)
    if trace[1] not in (0, 16):
        raise ValueError("the second startup read is masked to CLKIN loss")
    return "crystal" if trace[1] else "external"


def clock_fault(status, external, *, settled=True):
    """Match rx_boot.h on the selected input and the PLLs the R2 plan uses."""
    if status & 0x80:
        return "initializing"
    if status & (0x10 if external else 0x08):
        return "external_input_lost" if external else "crystal_input_lost"
    if settled and status & (0x60 if external else 0x40):
        return "pll_unlocked"
    return None


def boot_clock_status(header, selection):
    if selection == "unknown":
        return "unknown"
    initial, _, before_reset, after_settle = header["si5351c_read"]
    # No source was selected on the first read. The second retained only
    # CLKIN loss, so it cannot establish the health of the selected XTAL.
    if initial & 0x80:
        return "initializing"
    external = selection == "external"
    return (
        clock_fault(before_reset, external, settled=False)
        or clock_fault(after_settle, external)
        or "no_fault_observed"
    )


def snapshot(clock, now, last_time):
    # One matched observation. Use the oldest timestamp if probes are not simultaneous.
    if type(clock) is not dict or clock.keys() - {
        "t_ns",
        "reg0",
        "reg15",
        "gpsdo_locked",
        "measured_hz",
        "loss_count",
    }:
        raise ValueError("invalid clock snapshot")
    stamp = number(clock.get("t_ns"), now)
    if stamp <= last_time:
        raise ValueError("clock snapshots must advance")
    status = number(clock.get("reg0"), 255)
    inputs = number(clock.get("reg15"), 255) & 12
    if status & 0x80:
        receiver = "initializing"
    elif inputs not in (0, 12):
        receiver = "mixed_inputs"
    elif fault := clock_fault(status, bool(inputs)):
        receiver = fault
    elif inputs:
        receiver = "external"
    else:
        receiver = "crystal" if status & 0x10 else "crystal_with_input"
    if "gpsdo_locked" in clock and type(clock["gpsdo_locked"]) is not bool:
        raise ValueError("expected independent lock observation")
    if "loss_count" in clock:
        number(clock["loss_count"])
    if "measured_hz" in clock:
        hz = clock["measured_hz"]
        if type(hz) not in (int, float) or not 0 <= hz <= 250_000_000:
            raise ValueError("invalid independent measurement")
    return stamp, receiver


def reference(clock):
    # Evidence reported by the operator, independent of PLL source bits.
    # A 2 Hz error corresponds to 0.2 ppm at the 10 MHz reference input.
    if clock.get("gpsdo_locked") is False:
        return "unlocked"
    if "measured_hz" in clock and abs(clock["measured_hz"] - 10_000_000) > 2:
        return "frequency_outside_tolerance"
    if clock.get("gpsdo_locked") and "measured_hz" in clock:
        return "lock_and_frequency_reported"
    return "incomplete"


def analyse(stream):
    records = rows(stream)
    header = next(records, {})
    boot = startup(header)
    gaps = Counter()
    clocks = Counter()
    references = Counter()
    last = None
    sequence_anchor = None
    clock = {}
    stamp = -1
    losses = None
    previous_end = -1
    blocks = 0
    for row in records:
        if row.keys() - {"t_ns", "epoch", "sequence", "first_sample", "clock"}:
            raise ValueError("unknown block field")
        now = number(row.get("t_ns"), 2**63 - 1)
        if not number(row.get("epoch")):
            raise ValueError("missing stream generation")
        if "sequence" in row:
            number(row["sequence"])
        if "first_sample" in row:
            number(row["first_sample"], 2**63 - 1)
        if last and row["epoch"] != last["epoch"]:
            if row["epoch"] < last["epoch"]:
                raise ValueError("stream generation regressed within one boot")
            # No timestamp at or before the old stream's last block can
            # establish a new stream's clock state.
            previous_end = last["t_ns"]
            losses = None
            sequence_anchor = None
            clock = {}
        if "clock" in row:
            clock = row["clock"]
            stamp, receiver = snapshot(clock, now, stamp)
            if stamp <= previous_end or now - stamp > MAX_AGE_NS:
                receiver = "stale"
            elif receiver not in ("initializing", "mixed_inputs"):
                plan = "external" if clock["reg15"] & 12 else "crystal"
                if boot != "unknown" and boot != plan:
                    gaps["boot_plan_mismatches"] += 1
            if receiver != "stale" and "loss_count" in clock:
                if losses is not None and losses != clock["loss_count"]:
                    gaps["loss_counter_changes"] += 1  # Could include reset or wrap.
                losses = clock["loss_count"]
        state = "missing" if not clock else ("stale" if now - stamp > MAX_AGE_NS else receiver)
        clocks[state] += 1
        fresh = state not in ("missing", "stale")
        references[reference(clock) if fresh else state] += 1
        if last is not None:
            interval = now - last["t_ns"]
            if interval < 0:
                raise ValueError("host time went backwards")
            gaps["largest_host_gap_ns"] = max(gaps["largest_host_gap_ns"], interval)
            if row["epoch"] != last["epoch"]:
                gaps["stream_changes"] += 1
            else:
                compare_markers(last, row, gaps)
        if "sequence" in row:
            if sequence_anchor is not None:
                previous, index = sequence_anchor
                compare_sequence(previous, row, blocks - index, gaps)
            sequence_anchor = (row, blocks)
        last = row
        blocks += 1
    if not blocks:
        raise ValueError("trace needs at least one block")
    complete = blocks > 1 and gaps["marker_pairs"] == blocks - 1
    ambiguous = any(gaps[key] for key in ("overlaps", "invalid_sequence", "conflicts"))
    return {
        "source": header["source"],
        "blocks": blocks,
        "nominal_block_ns": SAMPLES * 1_000_000_000 // (2 * header["iq_rate"]),
        "boot_selection": boot,
        "boot_clock_status": boot_clock_status(header, boot),
        # These are startup register reads. They cannot stand in for a live observation.
        "boot_clkin_loss_after_selection": any(
            status & 0x10 for status in header["si5351c_read"][2:]
        )
        if boot == "external"
        else None,
        "clock_blocks": dict(clocks),
        "reference_blocks": dict(references),
        "last_receiver": state,
        "last_gpsdo_locked": clock.get("gpsdo_locked") if fresh else None,
        "last_measured_hz": clock.get("measured_hz") if fresh else None,
        "missing_real_samples_between_markers": gaps["marker_gaps"]
        if complete and not ambiguous
        else None,
        "events": dict(gaps),
    }


def compare_sequence(previous, row, delivered, gaps):
    # Rows lacking DMA metadata still represent delivered blocks. Compare
    # modulo 2³² only within one epoch and below the half-range ambiguity.
    step = (row["sequence"] - previous["sequence"]) & U32
    if not delivered <= step < 2**31:
        gaps["invalid_sequence"] += 1
        return
    gaps["skipped_observations"] += step - delivered
    if "first_sample" in previous and "first_sample" in row:
        # An independent marker can expose coalesced DMA interrupts.
        distance = row["first_sample"] - previous["first_sample"]
        if distance < step * SAMPLES:
            gaps["conflicts"] += 1
        elif distance > step * SAMPLES:
            gaps["marker_ahead_of_dma"] += 1


def compare_markers(last, row, gaps):
    # Only adjacent markers support accounting for missing real samples.
    if "first_sample" not in row or "first_sample" not in last:
        return
    gaps["marker_pairs"] += 1
    distance = row["first_sample"] - last["first_sample"]
    if distance < SAMPLES:
        gaps["overlaps"] += 1
        return
    gaps["marker_gaps"] += distance - SAMPLES


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(analyse(sys.stdin.buffer), sort_keys=True))
    except (ValueError, OSError, RecursionError):
        parser.error("Invalid R2 trace. Check JSONL fields, order and input limits.")
