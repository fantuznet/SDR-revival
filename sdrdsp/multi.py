"""Many receivers, many channels, one process: the start of the unified box.

    receivers.toml                    one GNU Radio flowgraph
    ┌────────────────────┐            ┌──────────────────────────────────────┐
    │ [[receiver]] airspy│──────────► │ Soapy airspy ─┬─ Receiver nbfm ─ udp │
    │   [[...channel]] x3│            │               ├─ Receiver nbfm ─ udp │
    │ [[receiver]] rtl   │            │               └─ Receiver nbfm ─ wav │
    │   [[...channel]] x1│            │ Soapy rtlsdr ─── Receiver am   ─ udp │
    └────────────────────┘            └──────────────────────────────────────┘

Each receiver is one radio tuned to one centre frequency; each channel is
a slice of that radio's bandwidth with its own mode, squelch and output.
Outputs on UDP let any later UI (web page, SDR++ plugin, mixer) pick up the
audio without touching the radios.

With a GPU (or accel = "cpu"), a receiver's channels share one FFT
channelizer instead of each filtering the full-rate stream (sdrdsp.accel,
docs/gpu.md):

    Soapy airspy ── FastConvChannelizer ─┬─ Receiver nbfm (78 kS/s) ─ udp
                    one FFT, GPU or CPU  ├─ Receiver nbfm (78 kS/s) ─ udp
                                         └─ Receiver wbfm (312 kS/s) ─ wav
"""

import json
import re
import sys
import tomllib
from pathlib import Path

from .devices import parse_spec, power_identity
from .units import parse_hz


def load_config(path):
    with Path(path).open("rb") as fh:
        cfg = tomllib.load(fh)
    if not cfg.get("receiver"):
        raise ValueError(f"{path}: no [[receiver]] sections")
    base = Path(path).resolve().parent
    for r in cfg["receiver"]:
        dev = r["device"]
        if dev.startswith("file:") and not Path(dev[5:]).is_absolute():
            r["device"] = "file:" + str(base / dev[5:])
    return cfg


def load_shared(text: str) -> dict:
    """Accept only the controller's one-receiver plan. Never reinterpret it as TOML."""
    if len(text.encode()) > 8192:
        raise ValueError("shared capture plan exceeds 8 KiB")
    try:
        r = json.loads(text)
    except RecursionError:
        raise ValueError("shared capture plan nested too deeply") from None
    required = {"device", "rate", "center", "channel"}
    if (
        not isinstance(r, dict)
        or not required <= r.keys()
        or r.keys() - required - {"gain", "upconverter", "settings", "ppm"}
        or not isinstance(r["device"], str)
    ):
        raise ValueError("expected a single sdrbox receiver")
    spec = parse_spec(r["device"])
    if spec.kind != "file":
        power_identity(spec)
    rate, center, channels = r["rate"], r["center"], r["channel"]
    if (
        type(rate) is not int
        or not 48_000 <= rate <= 10_000_000
        or type(center) is not int
        or not 0 < center <= 10e9
        or not isinstance(channels, list)
        or not 2 <= len(channels) <= 8
        or len(channels) * rate > 40_000_000
    ):
        raise ValueError("invalid shared capture rate, center or channel count")
    names = set()
    for ch in channels:
        if not isinstance(ch, dict) or ch.keys() != {"name", "freq", "mode", "events", "threshold"}:
            raise ValueError("invalid shared channel fields")
        name, mode, level = ch["name"], ch["mode"], ch["threshold"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}", name)
            or name.casefold() in names
            or mode not in ("nbfm", "am")
            or ch["events"] not in ("signal", "morse", "aprs")
            or (ch["events"] == "aprs" and mode != "nbfm")
            or type(ch["freq"]) is not int
            or ch["freq"] <= 0
            or abs(ch["freq"] - center) + (6500 if mode == "nbfm" else 4500) > rate / 2
            or type(level) not in (int, float)
            or not -160 <= level <= 0
        ):
            raise ValueError("invalid shared channel")
        names.add(name.casefold())
    if sum(c["events"] == "aprs" for c in channels) > 2:
        raise ValueError("too many APRS channels")
    for key in ("gain", "upconverter", "ppm"):
        value = r.get(key, 0)
        if key == "gain" and value is None:
            continue
        if type(value) not in (int, float) or not -10e9 <= value <= 10e9:
            raise ValueError(f"invalid shared receiver {key}")
    if not isinstance(r.get("settings", {}), dict):
        raise ValueError("invalid shared receiver settings")
    return {"receiver": [r]}


BIAS_KEYS = {
    "airspy": "biastee",
    "rtlsdr": "biastee",
    "hackrf": "bias_tx",
    "bladerf": "biastee_rx",
    "sdrplay": "biasT_ctrl",
}
MAX_MULTI_BIAS = 64
BIAS_NAMES = (*BIAS_KEYS.values(), "bias_tee")
BIAS_STATES = ("on", "off", "default", "unresolved")


def apply_bias(cfg, rules):
    """Validate all conflicts before opening any radio. Unrelated receivers keep TOML.

    A rule is (driver:serial=ID[,remote=URL], on|off|default). on and off are
    the stations file's explicit setting: every enabled receiver of that
    driver must then be named by serial, and a different TOML setting stops
    the job. default (no setting in the stations file) switches the bias tee
    off unless the receiver's own TOML settings choose; receivers it cannot
    match by serial are left alone. An unresolved rule refuses only the
    affected driver and node when that scope appears in the active TOML.
    """
    if not rules:
        return
    if len(rules) > MAX_MULTI_BIAS:
        raise ValueError("too many receiver bias settings")
    overrides = {}
    blocked = set()
    strict = set()
    kinds = set()
    for target, state in rules:
        spec = parse_spec(target)
        if spec.kind not in BIAS_KEYS or state not in BIAS_STATES:
            raise ValueError("--receiver-bias needs a radio and on, off, default or unresolved")
        if state == "unresolved":
            # A secondary radio had no usable serial. No setting is sent
            # to hardware, and only an enabled receiver here blocks the job.
            _, _, remote = power_identity(spec, require_serial=False)
            if spec.args and spec.args != f"remote={remote}":
                raise ValueError("invalid unresolved receiver bias scope")
            blocked.add((spec.kind, remote))
            kinds.add(spec.kind)
            continue
        identity = power_identity(spec)
        if identity in overrides:
            raise ValueError(f"duplicate bias setting for {target}")
        overrides[identity] = state
        kinds.add(spec.kind)
        if state != "default":
            strict.add(spec.kind)
    protected = strict | {kind for kind, _ in blocked}
    matched = set()
    for receiver in cfg["receiver"]:
        if receiver.get("enabled", True) is False:
            continue
        spec = parse_spec(receiver["device"])
        if spec.kind not in kinds:
            continue
        try:
            identity = power_identity(spec, require_serial=spec.kind in strict)
        except ValueError:
            if spec.kind in protected:
                raise
            continue
        if (spec.kind, identity[2]) in blocked:
            raise ValueError(
                f"multi bias tee needs a reported serial for every {spec.kind} on this node"
            )
        state = overrides.get(identity)
        if state is None:
            continue
        if identity in matched:
            raise ValueError("duplicate receiver serial for bias tee")
        matched.add(identity)
        key = BIAS_KEYS[spec.kind]
        if state == "default":
            own = receiver.get("settings") or {}
            # The bladeRF x115 does not implement the bladeRF 2 switch.
            if spec.kind != "bladerf" and not any(k.lower() in BIAS_NAMES for k in own):
                receiver.setdefault("settings", {})[key] = "false"
            continue
        on = state == "on"
        settings = receiver.setdefault("settings", {})
        for name in list(settings):
            if name.lower() in BIAS_NAMES:
                accepted = ("true", "on", "yes", "1") if on else ("false", "off", "no", "0")
                if str(settings[name]).strip().lower() not in accepted:
                    raise ValueError(f"conflicting bias tee for {spec}, check receiver settings")
                del settings[name]
        if on or spec.kind != "bladerf":
            settings[key] = "true" if on else "false"


def _fft_plan(rate, specs, managed):
    from .accel import FastConvPlan

    try:
        return FastConvPlan(rate, specs)
    except ValueError as exc:
        if not managed:
            raise
        # A channel near the edge can fit its RF passband but exceed the
        # wider decimated FFT slice. Inline groups budget for either path.
        print(f"Using per-channel filters instead of a shared FFT ({exc})", file=sys.stderr)
        return None


def _used(center: float | None, channels: list) -> float | None:
    """How wide a part of the band around `center` the channels take, Hz."""
    from .chains import MODES

    if center is None:
        return None
    return 2 * max(
        (abs(parse_hz(c["freq"]) - center) + MODES.get(c.get("mode"), (0, 0))[1] for c in channels),
        default=0,
    )


def _fastconv(src, chans, mode, managed):
    """One shared channelizer for these channels: (block, plan, engine)."""
    from . import accel
    from .accel.block import FastConvChannelizer
    from .chains import MODES

    specs = []
    for ch in chans:
        rate, cutoff, _ = MODES[ch["mode"]]
        specs.append(accel.ChannelSpec(parse_hz(ch["freq"]) - src.center, rate, cutoff * 1.6))
    plan = _fft_plan(src.sample_rate, specs, managed)
    if plan is None:
        return None
    engine = accel.make_engine(plan, mode)
    return FastConvChannelizer(engine), plan, engine


def _deemphasis(cfg, ch) -> float:
    """Seconds for a wbfm channel: its own `deemphasis`, the file's, or the country's."""
    from . import localbands
    from .chains import DEEMPHASIS

    if ch["mode"] != "wbfm":
        return DEEMPHASIS
    return localbands.deemphasis(ch.get("deemphasis", cfg.get("deemphasis", "auto")))


def build(cfg, events=None, accel_mode=None, *, managed=False):
    """Return (top_block, list of channel dicts with their Receiver blocks).

    events: "signal" or "morse" adds JSON events to every channel; a channel
    may choose its own with events = "..." (and threshold = dBFS).
    accel_mode: auto/vulkan/cpu/off (default: cfg's accel, $SDRDSP_ACCEL, auto).
    """
    from gnuradio import gr

    from . import accel
    from .chains import Receiver
    from .sinks import audio_sink
    from .sources import open_source, watch_losses

    mode = accel.resolve_mode(accel_mode or cfg.get("accel"))
    tb = gr.top_block("sdrdsp multi")
    # One entry per shared channelizer: (receiver, engine, block). Holding the
    # Python block here matters: GNU Radio only keeps a C++ reference, and a
    # collected Python block crashes the scheduler.
    tb.accel = []
    tb.watches = []  # of what each radio loses
    channels = []
    for r in cfg["receiver"]:
        if r.get("enabled", True) is False:
            continue
        spec = parse_spec(r["device"])
        center = parse_hz(r["center"]) if "center" in r else None
        settings = {k: str(v) for k, v in r.get("settings", {}).items()}
        src = open_source(
            spec,
            used=_used(center, r.get("channel") or []),
            freq=center,
            rate=parse_hz(r["rate"]) if "rate" in r else None,
            gain=r.get("gain"),
            settings=settings,
            upconverter=parse_hz(r.get("upconverter", 0)),
            ppm=float(r.get("ppm", 0)),
            throttle=spec.kind == "file",
            repeat=bool(r.get("repeat", False)),
            check_recording=managed,
        )
        tb.watches.append(watch_losses(tb, src))
        if not r.get("channel"):
            raise ValueError(f"receiver {r.get('name', r['device'])}: no [[receiver.channel]]")
        shared = None
        if accel.use_fastconv(r.get("accel", mode), len(r["channel"])):
            fft = _fastconv(src, r["channel"], r.get("accel", mode), managed)
            if fft is not None:
                shared, plan, engine = fft
                tb.connect(src.block, shared)
                tb.accel.append((r.get("name", r["device"]), engine, shared))
        for i, ch in enumerate(r["channel"]):
            freq = parse_hz(ch["freq"])
            name = ch.get("name", f"{freq / 1e6:.4f}")
            kind = ch.get("events", events)
            probe = None
            if kind:
                from .chains import MODES
                from .eventprobe import EventProbe

                if kind == "aprs" and not managed:
                    raise ValueError("aprs events require a shared station")
                level = ch.get("threshold", ch.get("squelch", -40.0))
                probe = EventProbe(kind, MODES[ch["mode"]][0], float(level), freq, name)
            if shared is not None:
                # Already near 0 Hz at a low rate; the Receiver shifts the
                # last fraction of an FFT bin and resamples exactly.
                c = plan.channels[i]
                rx = Receiver(
                    c.out_rate,
                    c.residual,
                    ch["mode"],
                    ch.get("squelch"),
                    float(ch.get("volume", 1.0)),
                    probe,
                    _deemphasis(cfg, ch),
                )
                tb.connect((shared, i), rx)
            else:
                rx = Receiver(
                    src.sample_rate,
                    freq - src.center,
                    ch["mode"],
                    ch.get("squelch"),
                    float(ch.get("volume", 1.0)),
                    probe,
                    _deemphasis(cfg, ch),
                )
                tb.connect(src.block, rx)
            out = ch.get("out", "null")
            tb.connect(rx, audio_sink(out))
            channels.append(
                {
                    "name": name,
                    "mode": ch["mode"],
                    "freq": freq,
                    "out": out,
                    "rx": rx,
                    "receiver": r.get("name", r["device"]),
                }
            )
    return tb, channels
