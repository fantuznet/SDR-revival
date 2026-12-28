"""Read-only comparison of receive setups for a known test beacon."""

import argparse

from .units import fmt_hz, parse_hz

DEFAULT_CHANNELS = {"mixed": 2, "kraken": 5, "single": 1}
MAX_BANDS = 16


def plan(freq: float, spacing: float) -> dict:
    from .geo import C

    if not (1e3 <= freq <= 7e9 and 0.001 <= spacing <= 1000):
        raise ValueError("use 1 kHz to 7 GHz and 0.001 to 1000 m")
    wavelength = C / freq
    return {
        "wavelength_m": wavelength,
        "half_wave_m": wavelength / 2,
        "max_delay_ns": spacing * 1e9 / C,
        "phase_wrap_possible": spacing >= wavelength / 2,
        "doppler_hz_per_m_s": freq / C,
    }


class _AddFrequency(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        bands = namespace.freq or []
        if len(bands) >= MAX_BANDS or len(values) > 32:
            raise argparse.ArgumentError(self, "use at most 16 frequencies of up to 32 characters")
        try:
            bands.append(parse_hz(values))
        except ValueError as exc:
            raise argparse.ArgumentError(self, str(exc)) from None
        namespace.freq = bands


def add_configure(modes):
    cmd = modes.add_parser("configure", help="compare settings on up to 16 beacon frequencies")
    cmd.add_argument("--freq", action=_AddFrequency, required=True, help="repeat for each RF")
    cmd.add_argument("--spacing", type=float, default=3, help="longest baseline in metres")
    cmd.add_argument(
        "--method",
        dest="strategy",
        default="auto",
        choices=("auto", "pair", "triangle", "switched", "array"),
    )
    cmd.add_argument(
        "--mode", default="auto", choices=("auto", "carrier", "fm", "am", "ssb", "digital", "burst")
    )
    cmd.add_argument("--equipment", default="mixed", choices=tuple(DEFAULT_CHANNELS))
    cmd.add_argument(
        "--antenna",
        default="auto",
        choices=("auto", "omni", "directional", "yagi", "loop", "dipole"),
    )
    cmd.add_argument(
        "--clock",
        default="independent",
        choices=("independent", "reference", "verified"),
        help="verified means sample alignment and stable phase checked at each RF",
    )
    cmd.add_argument(
        "--channels",
        type=int,
        choices=range(1, 6),
        help="receiver count, excluding any independent monitors",
    )
    cmd.add_argument("--json", action="store_true", help="JSON is also the default")


def _phase_method(equipment, channels):
    if equipment == "kraken" and channels == 4:
        # A full KrakenSDR trial checks all five inputs. Select a qualified subset.
        return "triangle"
    return {2: "pair", 3: "triangle"}.get(channels, "array")


def _automatic(args, channels, waves):
    if (
        args.clock != "verified"
        or channels < 2
        or args.equipment == "single"
        or args.mode not in ("auto", "carrier", "am")
        or args.antenna in ("directional", "yagi", "loop")
        or waves > 16
    ):
        return "switched"
    return _phase_method(args.equipment, channels)


def _phase(args, channels, method, mode, antenna, waves):
    required = {"pair": 2, "triangle": 3, "array": 4}[method]
    if method == "array" and args.equipment == "kraken":
        required = 5
    blocked, cautions = [], []
    if channels < required or args.equipment == "single":
        blocked.append(f"Use at least {required} simultaneous qualified receive channels.")
    if args.equipment == "kraken" and required < 5:
        pairs = required * (required - 1) // 2
        cautions.append(
            f"KrakenSDR subset only. Check the {required} selected inputs and "
            f"{pairs} baseline{'s' if pairs != 1 else ''}. This cannot qualify the full array."
        )
    if args.clock != "verified":
        blocked.append("Verify sample alignment and stable relative phase on every baseline.")
    if mode == "am":
        cautions.append("Isolate a steady AM carrier and exclude its sidebands.")
    elif mode != "carrier":
        blocked.append("The phase solver needs a steady tone. Try an unmodulated test carrier.")
    if antenna not in ("omni", "dipole"):
        blocked.append("Use matched vertical dipoles or omnidirectional elements for this trial.")
    if waves > 16:
        blocked.append("The solver accepts at most 16 wavelengths on any baseline.")
    elif waves >= 0.5:
        cautions.append("Whole-cycle aliases are possible. Try a shorter baseline.")
    elif waves < 0.1:
        cautions.append(
            "Little phase change across the array. Check coupling and try wider spacing."
        )
    if method == "pair":
        cautions.append("Mirror directions across the antenna line remain possible.")
        setup = "Measure true A-to-B azimuth and use bearing phase on equal-rate files."
    else:
        setup = "Survey non-collinear east/north positions at equal height and use bearing array."
    return (
        blocked,
        cautions,
        [
            setup,
            "Keep one continuous tune. Bracket repeated tests with a known-bearing reference.",
            "Retain all candidate angles. Recalibrate after a retune or a change of signal path.",
        ],
    )


def _switched(mode, antenna):
    blocked, cautions = [], []
    if antenna in ("dipole", "loop"):
        blocked.append("Opposite lobes or nulls can tie. Try a Yagi with a clear forward peak.")
    elif antenna == "omni":
        blocked.append("Two fixed omnis cannot give a heading. Rotate a directional B antenna.")
    if mode in ("ssb", "digital", "burst"):
        blocked.append(
            "Changing speech or packets can mimic a peak during a sequential sweep. "
            "Use a continuous calibration tone."
        )
    elif mode in ("fm", "am"):
        cautions.append(
            "Compare power across the whole occupied channel at fixed gain and bandwidth."
        )
    return (
        blocked,
        cautions,
        [
            "Keep A fixed and rotate B. Let the switch settle before each A/B/A reading.",
            "Use bearing switch with at least eight headings, then repeat in reverse.",
            "Discard changing levels and conflicting peaks. Check for reflections at another spot.",
        ],
    )


def _alternative(args, channels, freq, wave, method, blocked):
    if args.equipment == "kraken" and not 24e6 <= freq <= 1766e6:
        return (
            "Choose an in-band test beacon or a receiver covering this RF. "
            "Try a switched steady-carrier sweep with a matched directional antenna."
        )
    if (
        args.clock == "verified"
        and channels >= 2
        and args.equipment != "single"
        and 0.4 * wave <= 1000
        and (method == "switched" or blocked or not 0.1 <= args.spacing / wave < 0.5)
    ):
        layout = _phase_method(args.equipment, channels)
        return (
            f"Try a calibrated {layout} with matched omnis and a steady carrier. "
            f"Aim for a longest baseline of {0.4 * wave:.4g} m."
        )
    if method == "switched" and not blocked and channels >= 2 and args.equipment != "single":
        return (
            "Compare simultaneous power on two receivers using a steady carrier, fixed A "
            "and a rotating directional B. Check gain and drift separately."
        )
    if method == "switched" and not blocked:
        return (
            "Repeat the switched sweep from a second known site with a directional antenna "
            "and a stationary carrier. Check both headings against the beacon."
        )
    antenna = "a directional antenna" if freq < 30e6 else "a Yagi"
    return (
        "Use one receiver for a switched sweep on a steady carrier. "
        f"Keep A fixed and rotate {antenna} on B at constant gain."
    )


def _recommend(args, channels, freq):
    geometry = plan(freq, args.spacing)
    wave = geometry["wavelength_m"]
    waves = args.spacing / wave
    method = args.strategy if args.strategy != "auto" else _automatic(args, channels, waves)
    mode = "carrier" if args.mode == "auto" else args.mode
    antenna = args.antenna
    if antenna == "auto":
        antenna = ("directional" if freq < 30e6 else "yagi") if method == "switched" else "omni"
    if method == "switched":
        blocked, cautions, steps = _switched(mode, antenna)
    else:
        blocked, cautions, steps = _phase(args, channels, method, mode, antenna, waves)
    if args.equipment == "kraken" and not 24e6 <= freq <= 1766e6:
        blocked.append("Outside the nominal 24–1766 MHz KrakenSDR direct tuning range.")
    if args.equipment == "single" and channels != 1:
        blocked.append("A single receiver has one channel for this test.")
    if method != "switched" and 0.4 * wave > 1000:
        cautions.append(
            "The 0.4-wavelength layout exceeds the 1000 m limit. "
            "Try a higher frequency or a switched level trial."
        )
    if freq < 30e6:
        cautions.append(
            "At HF and below, skywave can disguise the direct path. Use a local beacon."
        )
    advice = (
        "At UHF and above, check cable lengths and nearby reflections carefully."
        if freq >= 300e6
        else "Prefer an isolated, steady beacon in clear view."
    )
    return {
        "frequency_hz": freq,
        "wavelength_m": wave,
        "half_wave_m": geometry["half_wave_m"],
        "suggested_spacing_m": 0.4 * wave if 0.4 * wave <= 1000 else None,
        "alias_risk": geometry["phase_wrap_possible"],
        "method": method,
        "mode": mode,
        "antenna": antenna,
        "ready": not blocked,
        "suitability": "unsuitable" if blocked else "conditional" if cautions else "preferred",
        "reasons": blocked + cautions + [advice],
        "steps": steps,
        "alternative": _alternative(args, channels, freq, wave, method, blocked),
    }


def configure(args):
    channels = args.channels or DEFAULT_CHANNELS[args.equipment]
    checks = [
        "Planning only. Check antenna coverage, polarization and receiver bandwidth at each RF.",
        "Compare trials separately. Never average phase across frequencies.",
    ]
    if args.clock == "reference":
        checks.append("A shared 10 MHz reference alone gives no sample or phase alignment.")
    elif args.clock == "independent":
        checks.append("Use free-running receivers as activity monitors or for level sweeps.")
    else:
        checks.append("Verified is your assessment. Repeat the alignment check at each frequency.")
    if args.equipment == "kraken" and channels == 5:
        checks.extend(
            [
                "For a five-channel trial, confirm KrakenSDR synchronization and calibration after tuning.",
                "Check all five antenna positions, cable order and ten baselines with a known beacon.",
            ]
        )
    if args.equipment == "mixed":
        checks.append(
            "Keep any drifting or unaligned receiver out of phase estimates. "
            "Check signal overlap in the narrowest passband."
        )
    plans = [_recommend(args, channels, freq) for freq in args.freq]
    preferred = [p for p in plans if p["suitability"] == "preferred"]
    if len(preferred) == 1 and len(plans) > 1:
        checks.append(f"With these settings, try {fmt_hz(preferred[0]['frequency_hz'])} first.")
    phase = [p for p in plans if p["method"] != "switched" and p["ready"]]
    if len({p["frequency_hz"] for p in phase}) > 1:
        shared = 0.4 * min(p["wavelength_m"] for p in phase)
        if shared <= 1000:
            checks.append(
                f"For one phase layout, try a longest baseline near {shared:.4g} m "
                "(0.4 wavelengths at the highest phase-trial frequency)."
            )
            if shared < 0.1 * max(p["wavelength_m"] for p in phase):
                checks.append(
                    "This layout gives little phase change at the lowest frequency. "
                    "Try separate layouts and recalibrate each one."
                )
    return {"plans": plans, "qualification": checks}
