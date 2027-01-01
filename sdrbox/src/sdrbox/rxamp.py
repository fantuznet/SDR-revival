"""The HackRF's receive amplifier: which running stations have it on, and whether it works.

It sits between the antenna and every filter, and -5 dBm at the socket is the most it
takes. A transmission of the box can be stronger than that at the next antenna, on any
frequency, so the TX guard asks here which stations to pause (docs/transmit.md).

It breaks easily, and the radio works on without it. `sdrdsp ampcheck` finds out; what it
said is kept with the radio in the gain store, and the tuner then leaves a broken one off
(docs/gain.md).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from . import biastee
from .config import ConfigError, Station

# SoapyHackRF spreads an overall gain over the stages and switches the amplifier on
# above this many dB (setGain in its Settings.cpp: half of the LNA and of the VGA).
OVERALL_WITHOUT = 51.0
WHY = "its receive amplifier is on: a strong signal on any frequency can break it"


def has_amp(gain: Any) -> bool:
    """Does this gain switch the amplifier on? A number, "AMP=14,LNA=16", or stages."""
    if isinstance(gain, dict):
        parts = {str(k).strip().upper(): v for k, v in gain.items()}
    else:
        try:
            return float(gain) > OVERALL_WITHOUT
        except (TypeError, ValueError):
            pairs = (part.partition("=") for part in str(gain or "").split(","))
            parts = {name.strip().upper(): value for name, _, value in pairs}
    try:
        return float(parts.get("AMP") or 0) > 0
    except (TypeError, ValueError):
        return False


def switched_on(st: Station, store: dict, profiles: Iterable[Any] = ()) -> bool:
    """Does a station on a HackRF receive with the amplifier on?

    store: what the gain store holds. profiles: the station's OpenWebRX+ bands, any of
    which a listener can open."""
    if st.run == "free":
        return False  # nobody knows, and there is nothing to pause
    stages = st.extra.get("gain_stages")
    if st.run == "openwebrx":
        from . import openwebrx  # here: `sdrbox gain launch` starts each station, and stays small

        bands = (store.get("openwebrx") or {}).get(openwebrx.device_id(st.device)) or {}
        written = [values[-1] for values in (bands.get("ours") or {}).values() if values]
        gains = [stages, *written, *(bands.get("hand") or {}).values()]
        gains += [p.extra.get("rf_gain") for p in profiles]
        return any(map(has_amp, gains))
    # The launcher's word for a station it set the gain of (gain.py).
    applied = None if st.manual_only else (store.get("applied") or {}).get(st.name)
    if applied and applied.get("setting"):
        return has_amp(applied["setting"].get("stages"))
    if isinstance(stages, dict):
        return has_amp(stages)
    # A `gain:` number never switches it on: sdrdsp and the bridge share it over LNA and VGA.
    return bool(st.extra.get("amp"))


def about_to_try(store: Any, plan: dict, candidates: Iterable[dict]) -> None:
    """The launcher tunes a station's radio just before it starts. With the amplifier among
    the settings to try, the TX guard has to know now, not when the best one is found."""
    if any(has_amp(cand.get("elements")) for cand in candidates):
        with store.edit() as data:
            data["applied"][plan["station"]["name"]] = {
                **{key: plan[key] for key in ("radio", "driver", "band", "band_key")},
                "setting": {"stages": {"AMP": 14}},
                "label": None,
                "source": "tuning",
                "since": time.time(),
            }


# -- the check -----------------------------------------------------------------------

CHECK_S = 60.0  # at most; about 5 s where FM radio is strong


def check_argv(python: str, target: str, settings: dict[str, str], freq: float | None) -> list[str]:
    argv = [python, "-m", "sdrdsp", "ampcheck", target]
    argv += [str(int(freq))] if freq else []
    for key, value in settings.items():
        argv += ["--setting", f"{key}={value}"]
    return argv


def keep(store: Any, radio: str, result: dict) -> dict:
    """Store what a check said with its radio. A check without a verdict takes no older
    verdict away."""
    rec = {
        "verdict": str(result.get("verdict")),
        "change_db": result.get("change_db"),
        "signals": len(result.get("signals") or []),
        "text": str(result.get("text"))[:300],
        "at": time.time(),
    }
    if rec["verdict"] != "unclear" or not known(store.read(), radio):
        with store.edit() as data:
            data["radios"].setdefault(radio, {"driver": "hackrf", "bands": {}})["amp"] = rec
    return rec


def known(data: dict, radio: str | None) -> dict | None:
    return ((data.get("radios") or {}).get(radio) or {}).get("amp")


def policy_for(store: Any, radio: str | None, policy: dict) -> dict:
    """The tuner's rules for one radio: a broken amplifier is not tried."""
    if (known(store.read(), radio) or {}).get("verdict") == "broken":
        return {**policy, "hackrf_rx_amp": False}
    return policy


@contextlib.contextmanager
def trying(manager: Any, device: str | None) -> Iterator[None]:
    """Around a tool that switches the amplifier on itself: no transmission meanwhile.
    device None: this run leaves the amplifier off."""
    guard = getattr(manager, "tx_guard", None)
    if guard is None or device is None:
        yield
        return
    with guard._lock:
        if guard.session is not None:
            raise ConfigError(f"{device} is busy: the box transmits, which can break the amplifier")
        manager.amp_on_trial = device
    try:
        yield
    finally:
        manager.amp_on_trial = None


def check_now(gain: Any, device: str, freq: float | None, pause: bool, run: Callable) -> dict:
    """The dashboard's check. gain: the Gain extension. run: argv, timeout -> its result."""
    m = gain.manager
    r, driver = gain.resolve(device)
    if driver != "hackrf":
        raise ConfigError(f"{device}: only a HackRF has this amplifier")
    if r.device is None:
        raise ConfigError(f"{device}: {r.problem}")
    from .gain import sdrdsp_target

    simulate = r.device.serial.startswith("SIM") or m.settings.demo
    argv = check_argv(
        m.settings.sdrdsp_python,
        "simulate" if simulate else sdrdsp_target(r.device),
        {} if simulate else biastee.device_settings(r.spec, driver),
        freq,
    )
    with trying(m, device), gain._calibration_lease(device, r, pause) as restarted:
        rec = keep(gain.store, r.device.key, run(argv, CHECK_S))
    return {"device": device, "restarted": restarted, **rec}


def cmd_check(store: Any, device: Any, spec: Any, freq: float | None, run: Callable, out) -> int:
    """`sdrbox gain amp`: the radio must be free."""
    from . import sdrdsp_jobs
    from .gain import GainError, sdrdsp_target

    if device.driver != "hackrf":
        out.write("error: only a HackRF has this amplifier\n")
        return 2
    simulate = device.serial.startswith("SIM")
    settings = {} if simulate else biastee.device_settings(spec, device.driver)
    target = "simulate" if simulate else sdrdsp_target(device)
    try:
        argv = check_argv(sdrdsp_jobs.default_python(), target, settings, freq)
        rec = keep(store, device.key, run(argv, CHECK_S))
    except GainError as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(rec["text"] + "\n")
    return 0


# -- on the air ----------------------------------------------------------------------


def _bands(config: Any, st: Station) -> list[Any]:
    if st.run != "openwebrx":
        return []
    try:
        from . import openwebrx

        bridge = openwebrx.section_for(config)
    except ConfigError:
        return []
    named = openwebrx.expand(st.profiles, bridge.profiles)
    return [p for pid, _ in named if (p := bridge.profile(pid)) is not None]


def listening(manager: Any, stations: Iterable[Station]) -> dict[str, str]:
    """The stations among these that receive on a HackRF with its amplifier on -> why."""
    store = getattr(manager, "gain_store", None)
    data = store.read() if store is not None else {}
    out = {}
    for st in stations:
        spec = manager.config.devices.get(st.device)
        resolved = manager.resolved.get(st.device)
        device = resolved.device if resolved else None
        if (device.driver if device else spec and spec.match.get("driver")) != "hackrf":
            continue
        if switched_on(st, data, _bands(manager.config, st)):
            out[st.name] = WHY
    return out
