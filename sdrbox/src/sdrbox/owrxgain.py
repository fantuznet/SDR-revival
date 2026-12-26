"""The gain each OpenWebRX+ band starts at (docs/gain.md, issue 330).

The gain tuner and the dashboard's pins keep the best gain of a radio per band
(gainstore.py). The OpenWebRX+ bridge writes it into the band's profile, and
keeps out of the way where a person decided: in the stations file, or in
OpenWebRX+'s own settings page.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import gainmodel, gainstore

DEVICE = ""  # key of a radio's own gain, beside its bands' ids
KEEP = 4  # values of ours to recognise: OpenWebRX+ may put an old file back


def owner_decides(st) -> bool:
    """The stations file says the gain (`gain:`, `gain: agc` or `gain_stages:`)."""
    return (
        st.gain is not None
        or isinstance(st.extra.get("gain_stages"), dict)
        or st.extra.get("gain_mode") == "agc"
    )


def _parts(value: Any) -> Any:
    """rf_gain as OpenWebRX+ means it: "auto", dB, or stages without zeros."""
    if value is None or str(value).strip().lower() in ("auto", "none"):
        return "auto"
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    try:
        stages = {k.strip(): float(v) for k, v in (p.split("=") for p in str(value).split(","))}
    except ValueError:
        return str(value)
    return {k: v for k, v in stages.items() if v}


def same(a: Any, b: Any) -> bool:
    return _parts(a) == _parts(b)


class BandGains:
    """Pinned and tuned gains of the store, and what the bridge wrote of them."""

    def __init__(
        self,
        store: gainstore.Store,
        policy: Callable[[], dict],
        fm: Callable[[], tuple[float, float]] = lambda: gainmodel.FM_HZ,
    ):
        self.store = store
        self.policy = policy
        self.fm = fm  # where broadcast FM is in the station's country

    def setting(
        self, radio: str, driver: str, freqs: tuple, path: str, rate: float, start: Any
    ) -> dict[str, Any] | None:
        """The pinned or tuned setting for a band, or None to leave the radio's.
        freqs: where in the band to look for one, in this order.

        An old result still beats the start gain here: OpenWebRX+ holds the
        radio, so nothing tunes it again by itself. A result measured on less
        spectrum than the band shows only counts where it asks for less gain,
        because it knows nothing of a strong neighbour outside its view. An
        Airspy's from before its own noise was measured does not count at all.
        """
        if driver not in gainmodel.DRIVERS or self.policy()["prelaunch"] == "off":
            return None
        # The 70 cm band opens inside the 433 MHz sensor band: its middle names it.
        fm = self.fm()
        keys = [gainstore.band_key(gainmodel.band_of(freq, fm), path) for freq in freqs]
        found = [self.store.record(radio, key) for key in keys]
        rec = next((r for r in found if r.get("pin") or r.get("best")), {})
        if rec.get("pin"):
            return rec["pin"]
        best = rec.get("best")
        if not best or gainstore.outdated(driver, rec):
            return None
        seen = (rec.get("measure") or {}).get("rate") or 0
        if seen >= 0.9 * rate:
            return best
        if start is None:
            return None
        lower = gainmodel.total_db(driver, best) < gainmodel.total_db(driver, start)
        return best if lower else None

    def noted(self) -> dict[str, dict[str, dict]]:
        """What the bridge knows per device: "ours" (band id -> the last gains it
        wrote) and "hand" (band id -> the gain a person set in OpenWebRX+)."""
        return self.store.read().get("openwebrx") or {}

    def note(self, settled: Settled, written: bool) -> None:
        """Keep our values before they are written. written: the file holds them
        already, so older ones cannot come back any more."""
        before = self.noted()
        after = copy.deepcopy(before)
        for device in {*settled.ours, *settled.hand}:
            old = before.get(device, {}).get("ours", {})
            new = settled.ours.get(device, {})
            ours = {
                key: ([] if written else [v for v in old.get(key, []) if v != value][1 - KEEP :])
                + [value]
                for key, value in new.items()
            }
            # A gain we take away may still be in the file. The radio's own is
            # how a change by hand shows, so it stays noted.
            ours.update({k: v for k, v in old.items() if k not in new and (not written or not k)})
            after[device] = {"ours": ours, "hand": settled.hand.get(device, {})}
        if after != before:
            with self.store.edit() as data:
                data["openwebrx"] = after


@dataclass
class Settled:
    """The bridge's devices with a person's gains kept in them."""

    sdrs: dict[str, Any]
    ours: dict[str, dict[str, Any]]
    hand: dict[str, dict[str, Any]]


def _entry(current: dict[str, Any], device: str) -> dict[str, Any]:
    sdrs = current.get("sdrs")
    entry = sdrs.get(device) if isinstance(sdrs, dict) else None
    return entry if isinstance(entry, dict) else {}


def _gains(entry: dict[str, Any]) -> dict[str, Any]:
    """The gains in a device entry: the radio's own and its bands'."""
    out = {DEVICE: entry.get("rf_gain")}
    profiles = entry.get("profiles")
    for pid, band in profiles.items() if isinstance(profiles, dict) else ():
        if isinstance(band, dict):
            out[pid] = band.get("rf_gain")
    return {k: v for k, v in out.items() if v is not None}


def _put(entry: dict[str, Any], key: str, value: Any) -> None:
    where = entry if key == DEVICE else entry["profiles"][key]
    if value is None:
        where.pop("rf_gain", None)
    else:
        where["rf_gain"] = value


def _by_hand(there: dict[str, Any], note: dict[str, dict]) -> dict[str, Any]:
    """The gains in OpenWebRX+'s file that the bridge never wrote."""
    ours = note.get("ours", {})
    if DEVICE not in ours:
        # Nothing noted yet: the radio's gain is an earlier version's, which
        # never gave a band one of its own.
        there = {k: v for k, v in there.items() if k != DEVICE}
    return {k: v for k, v in there.items() if not any(same(v, old) for old in ours.get(k, ()))}


def settle(
    current: dict[str, Any],
    sdrs: dict[str, Any],
    noted: dict[str, dict[str, dict]],
    skip: set[str],
    fixed: set[str],
) -> Settled:
    """Keep the gains a person set in OpenWebRX+.

    current: OpenWebRX+'s file. sdrs: what the bridge would write. skip:
    devices whose gain is in the stations file. fixed: bands whose gain is.
    """
    out = Settled(copy.deepcopy(sdrs), {}, {})
    for device in {*sdrs, *noted} - skip:
        entry, note = _entry(current, device), noted.get(device, {})
        there = _gains(entry)
        # A radio that OpenWebRX+ does not have now (its station was stopped)
        # comes back with the gains it had.
        hand = _by_hand(there, note) if entry else dict(note.get("hand", {}))
        mine = out.sdrs.get(device)
        if mine is None:
            out.hand[device] = hand
            continue
        wanted = _gains(mine)
        wanted.setdefault(DEVICE, "auto")
        ours: dict[str, Any] = {}
        for key in [DEVICE, *mine["profiles"]]:
            want = wanted.get(key)
            if key in fixed:
                hand.pop(key, None)
            elif key in hand and (want is None or not same(hand[key], want)):
                _put(mine, key, hand[key])
            else:
                hand.pop(key, None)
                if key and DEVICE in hand:
                    want = None  # set by hand for the whole radio
                elif want is not None and same(there.get(key, want), want):
                    want = there.get(key, want)  # as OpenWebRX+ spells it
                _put(mine, key, want if key in there or want != "auto" else None)
                if want is not None:
                    ours[key] = want
        out.ours[device], out.hand[device] = ours, hand
    return out


def as_they_are(
    current: dict[str, Any], sdrs: dict[str, Any], skip: set[str], fixed: set[str]
) -> dict[str, Any]:
    """sdrs with the gains that are in OpenWebRX+'s file now."""
    out = copy.deepcopy(sdrs)
    for device in out.keys() - skip:
        if entry := _entry(current, device):
            there = _gains(entry)
            for key in {DEVICE, *out[device]["profiles"]} - fixed:
                _put(out[device], key, there.get(key))
    return out
