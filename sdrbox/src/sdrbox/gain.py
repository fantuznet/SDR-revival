"""Gain and sensitivity: per-radio stage controls, auto-tuning, learning.

Every station that opens a radio (decoders, recorders, run: sdrdsp jobs,
scheduled runs) starts through the gain launcher when sdrbox picks its
gain. The order (gainstore.decide):

    1. the station's own `gain:` number or `gain_stages: {LNA: 24, ...}`
    2. `gain: agc` on the station: the radio's / program's own AGC
    3. a setting pinned from the dashboard for this radio and band
    4. a trial of a neighbouring setting (refine: explore)
    5. the radio's tuned setting for the band, if younger than max_age_days
    6. otherwise, with prelaunch: quick (the default) or `gain: tune`,
       a quick tune right before the program starts (a few seconds:
       sdrdsp autotune), stored per radio serial and band
    7. otherwise the program's default

Stored per radio *serial* and *band* (gainmodel.band_of), plus what sits
in front of the radio (upconverter, direct sampling, XB-200, bias tee): a
station moved to another band gets tuned again for that band the next
time it starts, and comes back to the old setting when it returns.

While stations run, decoded messages are counted per setting (and their
SNR where the decoder reports one, e.g. rtl_433). With refine: observe a
setting that clearly decodes more becomes the band's best at the next
start; with refine: explore sdrbox also tries the neighbouring settings
for trial_hours each (a few seconds' restart to switch) and keeps the
winner. See docs/gain.md for why tuning happens before launch and
refinement after traffic.

    autotune:                 # stations file, all optional
      prelaunch: quick        # quick | stored | off
      refine: observe         # off | observe | explore
      max_age_days: 14
      headroom_db: 3          # kept under ADC full scale
      knee_db: 4              # least rise of the noise floor for "enough gain"
      airspy_preset: linearity
      hackrf_rx_amp: false    # let the tuner try the HackRF's RF amp
      trial_hours: 6
      min_messages: 30
      dc_calibration: true    # bladeRF 1: remove its DC offset at every start

The dashboard's Gain panel changes these too (kept in the gain store).

    sdrbox gain show                       stored settings per radio and band
    sdrbox gain stages hackrf              the radio's stages, ranges, ladder
    sdrbox gain tune airspy 137.9M         quick tune now (radio must be free)
    sdrbox gain calibrate bladerf 1090M    remove a bladeRF 1's DC offset now
    sdrbox gain pin hackrf 2m LNA=32,VGA=20,AMP=0
    sdrbox gain unpin hackrf 2m
    sdrbox gain forget hackrf [2m]
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from . import (
    biastee,
    callchannels,
    dccal,
    fileio,
    gainmodel,
    gainstore,
    netplan,
    origin,
    oscompat,
    regions,
    rxamp,
    sdrdsp_jobs,
)
from .config import ConfigError, DeviceSpec, Station
from .extensions import Extension
from .inventory import Device, SimulatedBackend
from .leases import DeviceBusy
from .processio import bounded_communicate, run_control
from .txguard import automation_session
from .units import format_hz, parse_freq

RUNS = ("decoder", "recorder", "sdrdsp")
# Airspy R2 and Mini share one driver but no native rates. Let sdrdsp ask.
TUNE_RATE = {"rtlsdr": 2_400_000, "airspy": None, "hackrf": 4_000_000, "bladerf": 4_000_000}
HUNT_FREQ = {"315": 315e6, "433": 433.92e6, "868": 868.3e6, "915": 915e6}
SNR_KEYS = ("snr",)  # decoder fields comparable across gains (rssi is not)
FLUSH_S = 300.0
TICK_S = 600.0
TRIAL_COOLDOWN_S = 3 * 86400.0
TUNE_MODES = ("tune", "auto-tune", "autotune")
AGC_MODES = ("agc", "auto")
TUNE_STDOUT_MAX = 2 << 20
TUNE_STDERR_MAX = 512 << 10


class GainError(ValueError):
    pass


# -- which stations, which band ---------------------------------------------------


def gain_mode(st: Station) -> str | None:
    raw = st.extra.get("gain_mode")
    return str(raw) if raw else None


def station_freq(st: Station, config: Any = None) -> float | None:
    """Signal frequency the station listens to (None: sdrbox cannot know).

    config: for the frequency an experiment has in the station's country."""
    if st.freq:
        return float(st.freq)
    if st.run == "sdrdsp":
        cmd = st.extra.get("command")
        if cmd == "hunt":
            return HUNT_FREQ.get(str(st.extra.get("band", "433")))
        if cmd == "netwatch":  # tuned for the slice it visits first
            slices = netplan.station_slices(st.extra)
            return slices[0].hz if slices else None
        if cmd == "calls":
            channels = callchannels.frequencies(st.extra.get("channels"))
            return sum(channels) / len(channels)
        if cmd == "invent":
            name = str(st.extra.get("name"))
            if config is not None and (hz := regions.experiment_hz(config, name)):
                return float(hz)
            if name in sdrdsp_jobs.INVENT_LIVE:
                return sdrdsp_jobs.INVENT_LIVE[name][0]
            if name in sdrdsp_jobs.INVENT_FEED:
                lo, hi, _ = sdrdsp_jobs.INVENT_FEED[name]
                return (lo + hi) / 2
    return None


def station_settings(st: Station, spec: DeviceSpec, driver: str = "") -> dict[str, str]:
    """The radio's SoapySDR settings for the station, bias tee included: an
    LNA on the mast changes the gain a band wants, so tuning runs with it."""
    return biastee.radio_settings(st, spec, driver or spec.match.get("driver", ""))


def where(st: Station, spec: DeviceSpec, config: Any = None) -> tuple[str, str, float | None, int]:
    """(band, band key, signal frequency, converter offset) of a station."""
    freq = station_freq(st, config)
    offset = int(st.offset or spec.upconverter or 0)
    band = gainmodel.band_of(freq, regions.fm_band(config))
    path = gainmodel.path_tag(offset, station_settings(st, spec))
    return band, gainstore.band_key(band, path), freq, offset


def tunable(st: Station, dev: Device | None) -> str | None:
    """Why sdrbox leaves this station's gain alone, or None."""
    if dev is None:
        return "radio not plugged in"
    if st.run == "openwebrx":
        return "OpenWebRX+ starts each band at its pinned or tuned gain"
    if st.run == "free":
        return "held free for other programs"
    if st.manual_only:
        return "edge-iq uses the receiver's default gain"
    if st.run not in RUNS:
        return f"{st.run} manages its own gain"
    if st.extra.get("source") is not None:
        return "plays a recording"
    if dev.driver not in gainmodel.DRIVERS:
        return f"no gain model for {dev.driver}"
    if st.run == "sdrdsp" and st.extra.get("command") == "multi":
        return "sdrdsp multi: no single frequency"
    if station_freq(st) is None:
        return "no frequency"
    return None


def ladder_for(driver: str, policy: dict) -> list[dict]:
    return gainmodel.ladder(
        driver, airspy_preset=policy["airspy_preset"], rx_amp=bool(policy["hackrf_rx_amp"])
    )


def candidates(driver: str, rungs: list[dict]) -> list[dict]:
    """The ladder as sdrdsp autotune reads it."""
    out = []
    for r in rungs:
        out.append(
            {
                "setting": r,
                "label": gainmodel.label(driver, r),
                "elements": gainmodel.soapy_elements(driver, r),
                "total": gainmodel.total_db(driver, r),
            }
        )
        if driver != "airspy":  # Airspy stages are register steps, not dB
            out[-1]["gain_db"] = out[-1]["total"]
    return out


def apply_setting(st: Station, driver: str, setting: dict) -> tuple[Station, dict[str, str]]:
    """The station with the setting's knobs, and the environment for sdrdsp."""
    gain, extra = gainmodel.station_knobs(driver, setting)
    st = replace(st, gain=gain, extra={**st.extra, **extra})
    env = {
        "SDRDSP_GAIN_ELEMENTS": gainmodel.elements_env(gainmodel.soapy_elements(driver, setting))
    }
    return st, env


def stages_of(st: Station) -> dict | None:
    raw = st.extra.get("gain_stages")
    return raw if isinstance(raw, dict) else None


# -- running the tuner ----------------------------------------------------------------


def sdrdsp_target(dev: Device) -> str:
    args = [f"serial={dev.serial}"] if dev.serial else []
    if dev.remote:
        args.append(f"remote={dev.remote}")
    return f"{dev.driver}:{','.join(args)}" if args else dev.driver


def tune_argv(python: str, target: str, freq: float, rate: int | None, cands: list[dict], *,
              mode: str, around: int | None, policy: dict, settings: dict[str, str],
              band: tuple[float, float] | None = None, scenario: str | None = None) -> list[str]:  # fmt: skip
    argv = [python, "-m", "sdrdsp", "autotune", target, str(int(freq))]
    if rate is not None:
        argv += ["--rate", str(rate)]
    argv += ["--mode", mode, "--candidates", json.dumps(cands, separators=(",", ":"))]
    argv += ["--headroom", f"{policy['headroom_db']:g}", "--knee", f"{policy['knee_db']:g}"]
    if around is not None:
        argv += ["--around", str(around)]
    if band and mode == "full":
        argv += ["--band", f"{int(band[0])}:{int(band[1])}"]
    for k, v in settings.items():
        argv += ["--setting", f"{k}={v}"]
    if scenario:
        argv += ["--scenario", scenario]
    return argv


def run_tune(
    argv: list[str],
    sdrdsp_dir: Path,
    timeout: float,
    popen=None,
    *,
    supervised: bool = False,
    event: str = "autotune",
) -> dict:
    """Run sdrdsp autotune (or ampcheck: event); its final JSON, or GainError."""
    env = {**os.environ}
    env["PYTHONPATH"] = str(sdrdsp_dir) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    env.pop("SDRDSP_GAIN_ELEMENTS", None)
    try:
        # cwd "/": the repository's gnuradio/ folder must not shadow GNU Radio
        cwd = os.path.abspath(os.sep)
        if popen is None:
            proc = run_control(argv, timeout, env=env, cwd=cwd, supervised=supervised)
        else:
            proc = popen(argv, timeout=timeout, env=env, cwd=cwd)
    except FileNotFoundError:
        raise GainError(f"{argv[0]} not found (SDRBOX_SDRDSP_PYTHON)") from None
    except subprocess.TimeoutExpired:
        raise GainError(f"tuning took longer than {timeout:g} s") from None
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.startswith("{")]
    result = None
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("event") == event:
            result = d
            break
    if result is None:
        tail = ((proc.stderr or "").strip().splitlines() or ["no output"])[-1]
        raise GainError(f"sdrdsp {event} failed (exit {proc.returncode}): {tail}")
    if result.get("error"):
        raise GainError(result["error"])
    return result


# -- the launcher: tune if needed, then become the station's program ------------------------


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    return obj if isinstance(obj, str | int | float | bool | type(None)) else str(obj)


def write_plan(folder: Path, plan: dict) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_.@" else "_" for c in plan["station"]["name"])
    path = folder / f"{safe}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_jsonable(plan), indent=1), encoding="utf-8")
    fileio.replace(tmp, path)
    return path


def _load_plan(path: Path):
    """The plan written by Gain.hook, back as the objects commands.build takes.

    Every field written comes back: a field left out here silently falls back
    to its default in the launched program (adsb_hub once did, and every
    gain-managed ADS-B station took the merged readsb's port 30005).
    """
    from .commands import Settings

    plan = json.loads(path.read_text(encoding="utf-8"))
    st = Station(**{**plan["station"], "profiles": tuple(plan["station"].get("profiles", ()))})
    d = plan["device"]
    dev = Device(
        d["driver"],
        d["serial"],
        d.get("label", ""),
        tuple(map(tuple, d.get("extra", ()))),
        serial_fallback=d.get("serial_fallback", False),
    )
    s = dict(plan["spec"])
    if s.get("power"):
        s["power"] = tuple(s["power"])
    spec = DeviceSpec(**{k: v for k, v in s.items() if k in _field_names(DeviceSpec)})
    ss = dict(plan["settings"])
    for key in ("scripts_dir", "data_dir", "sdrdsp_dir"):
        if ss.get(key) is not None:
            ss[key] = Path(ss[key])
    if ss.get("location"):
        ss["location"] = tuple(ss["location"])
    ss["demo"] = False
    settings = Settings(**{k: v for k, v in ss.items() if k in _field_names(Settings)})
    return plan, st, dev, spec, settings


def _field_names(cls) -> set[str]:
    return {f.name for f in fields(cls)}


def calibrate_dc(store, plan: dict, dev: Device, spec: DeviceSpec, setting, say, runner=None):
    """Remove the radio's DC offset at this band and gain. Never stops the station."""
    where = (store, plan["radio"], plan["driver"], plan["band_key"])
    try:
        res = dccal.run(dev, spec, plan["freq"] + plan["offset"], setting, runner)
    except dccal.NotNeeded:
        return
    except (dccal.CalError, gainmodel.GainError) as exc:
        gainstore.save_dc(*where, None, str(exc))
        say(f"warning: the DC offset stays, calibration failed ({exc})")
        return
    gainstore.save_dc(*where, res)
    say(f"DC offset removed for {plan['band']} (I {res['i']}, Q {res['q']})")


def launch(path: Path, out=sys.stdout, execute=None, runner=None, calibrator=None) -> int:
    """`sdrbox gain launch PLAN`: what the supervisor runs for a tuned station."""
    from . import commands

    plan, st, dev, spec, settings = _load_plan(path)
    store = gainstore.Store(plan["store"])
    driver, radio, bkey = plan["driver"], plan["radio"], plan["band_key"]
    setting, source = plan.get("setting"), plan["source"]
    say = lambda msg: print(f"gain: {msg}", file=out, flush=True)  # noqa: E731
    if plan.get("needs_tune"):
        say(f"tuning {radio} for {plan['band']} at {format_hz(plan['freq'])} (quick)...")
        cands = plan["candidates"]
        rxamp.about_to_try(store, plan, cands)
        argv = tune_argv(
            settings.sdrdsp_python,
            sdrdsp_target(dev),
            plan["freq"] + plan["offset"],
            plan["rate"],
            cands,
            mode="quick",
            around=plan.get("around"),
            policy=plan["policy"],
            settings=plan["soapy_settings"],
        )
        result, why = None, ""
        for attempt in range(3):  # the radio may still be closing after a handover
            try:
                result = run_tune(
                    argv,
                    settings.sdrdsp_dir,
                    plan["policy"]["tune_timeout"],
                    runner,
                    supervised=True,
                )
                break
            except GainError as exc:
                why = str(exc)
                if "cannot open" not in why or attempt == 2:
                    break
                time.sleep(2.0)
        if result is not None:
            rec = gainstore.save_tune(store, radio, driver, bkey, result, "prelaunch", cands)
            setting, source = rec["best"], "tuned now"
            say(f"{rec['label']}: {result.get('reason')} ({result.get('seconds')} s)")
            for w in result.get("warnings") or []:
                say(f"warning: {w}")
        else:
            gainstore.save_failure(store, radio, driver, bkey, why)
            say(
                f"tuning failed ({why}); "
                + ("using the older setting" if setting else "using the program's default gain")
            )
            source = "stale" if setting else "default"
    env = dict(os.environ)
    if setting:
        st, extra_env = apply_setting(st, driver, setting)
        env.update(extra_env)
        say(f"{gainmodel.label(driver, setting)} ({source})")
    if dccal.wanted(plan["policy"], dev, st):
        calibrate_dc(store, plan, dev, spec, setting if setting else st.gain, say, calibrator)
    argv = commands.build(st, dev, spec, settings)
    gainstore.set_applied(
        store,
        plan["station"]["name"],
        {
            "radio": radio,
            "driver": driver,
            "band": plan["band"],
            "band_key": bkey,
            "setting": setting,
            "label": gainmodel.label(driver, setting) if setting else None,
            "source": source,
            "since": time.time(),
        },
    )
    if argv is None:
        return 0
    if execute is not None:
        return execute(argv, env)
    if os.name == "posix":
        try:
            os.execvpe(argv[0], argv, env)
        except FileNotFoundError:
            print(f"{argv[0]}: command not found", file=sys.stderr)
            return 127
    try:
        return subprocess.call(argv, env=env)
    except FileNotFoundError:
        print(f"{argv[0]}: command not found", file=sys.stderr)
        return 127


# -- the dashboard / serve side -----------------------------------------------------------


class Gain(Extension):
    name = "gain"
    script = "gain.js"
    page = "spectrum"

    def __init__(self, manager, store: gainstore.Store, section: dict | None, plans: Path):
        self.manager = manager
        self.store = store
        self.section = section
        self.plans = plans
        self.counts: dict[tuple[str, str, str], dict] = {}
        self.on_air: dict[str, float] = {}  # station -> time counted up to
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        from .invent import Slot

        self.slot = Slot()
        self.last_tune: dict | None = None

    # -- policy, plans ------------------------------------------------------------
    def policy(self) -> dict:
        return self.store.policy(self.section)

    def _simulated(self) -> bool:
        return self.manager.settings.demo or isinstance(self.manager.backend, SimulatedBackend)

    def attach(self, manager) -> None:
        manager.gain_store = self.store  # for the TX guard (rxamp.py)
        manager.launch_hooks.append(self.hook)
        manager.subscribe("message", self._message)
        manager.subscribe("stopped", lambda station: self._account(station, stopped=True))
        manager.subscribe("reloaded", self._reloaded)

    def _reloaded(self, config) -> None:
        self.section = config.sections.get("autotune")

    def hook(self, st: Station, resolved, argv: list[str] | None) -> list[str] | None:
        """Manager launch hook: wrap the program in the gain launcher when sdrbox sets its gain."""
        settings = self.manager.settings
        if argv is None or settings.demo:
            return argv
        dev = resolved.device
        if tunable(st, dev):
            return argv
        policy = self.policy()
        if self._simulated():
            # Persist the decision in the launch plan, also for simulated
            # inventories with real-looking serials and demo jobs disabled.
            policy = {**policy, "dc_calibration": False}
        driver = dev.driver
        band, bkey, freq, offset = where(st, resolved.spec, self.manager.config)
        policy = rxamp.policy_for(self.store, dev.key, policy)
        rungs = ladder_for(driver, policy)
        try:
            dec = gainstore.decide(
                self.store,
                policy,
                dev.key,
                driver,
                bkey,
                station_gain=st.gain,
                gain_mode=gain_mode(st),
                stages=stages_of(st),
                ladder=rungs,
            )
        except gainmodel.GainError as exc:
            raise ConfigError(f"station {st.name!r}: gain_stages: {exc}") from None
        calibrate = dccal.wanted(policy, dev, st)
        if dec.setting is None and not dec.needs_tune and not calibrate:
            gainstore.set_applied(self.store, st.name, None)
            return argv
        plan = {
            "station": asdict(st),
            "device": asdict(dev),
            "spec": asdict(resolved.spec),
            "settings": asdict(settings),
            "store": str(self.store.path),
            "radio": dev.key,
            "driver": driver,
            "band": band,
            "band_key": bkey,
            "freq": freq,
            "offset": offset,
            "rate": int(st.rate) if st.rate and st.run != "decoder" else TUNE_RATE[driver],
            "setting": dec.setting,
            "source": dec.source,
            "needs_tune": dec.needs_tune,
            "around": dec.around,
            "policy": policy,
            "candidates": candidates(driver, rungs) if dec.needs_tune else [],
            "soapy_settings": station_settings(st, resolved.spec, driver),
        }
        path = write_plan(self.plans, plan)
        return [sys.executable, "-m", "sdrbox", "gain", "launch", str(path)]

    # -- traffic --------------------------------------------------------------------
    def _applied(self, station: str) -> dict | None:
        st = self.manager.station(station)
        if st and st.manual_only:
            # The name may have belonged to a tuned station before a reload.
            return None
        return (self.store.read().get("applied") or {}).get(station)

    def _message(self, station: str, received: float, data: dict) -> None:
        info = self._applied(station)
        if not info or not info.get("label"):
            return
        key = (info["radio"], info["band_key"], info["label"])
        with self._lock:
            c = self.counts.setdefault(
                key,
                {"msgs": 0, "seconds": 0.0, "snr_sum": 0.0, "snr_n": 0, "driver": info["driver"],
                 "setting": info.get("setting")},
            )  # fmt: skip
            c["msgs"] += 1
            for k in SNR_KEYS:
                v = data.get(k) if isinstance(data, dict) else None
                if isinstance(v, int | float) and not isinstance(v, bool):
                    c["snr_sum"] += float(v)
                    c["snr_n"] += 1
                    break

    def _account(self, station: str, stopped: bool = False, now: float | None = None) -> None:
        """Add the time a station ran with its setting since the last count."""
        now = time.time() if now is None else now
        info = self._applied(station)
        with self._lock:
            start = self.on_air.pop(station, None) if stopped else self.on_air.get(station)
            if info and info.get("label"):
                since = max(start or 0.0, float(info.get("since", now)))
                key = (info["radio"], info["band_key"], info["label"])
                c = self.counts.setdefault(
                    key,
                    {"msgs": 0, "seconds": 0.0, "snr_sum": 0.0, "snr_n": 0,
                     "driver": info["driver"], "setting": info.get("setting")},
                )  # fmt: skip
                c["seconds"] += max(0.0, now - since)
            if not stopped:
                self.on_air[station] = now

    def flush(self, now: float | None = None) -> None:
        jobs = self.manager.supervisor.jobs()
        for name, job in jobs.items():
            if job.state == "running":
                self._account(name, now=now)
        with self._lock:
            counts, self.counts = self.counts, {}
        grouped: dict[tuple[str, str, str], dict[str, dict]] = {}
        for (radio, bkey, label), c in counts.items():
            grouped.setdefault((radio, c["driver"], bkey), {})[label] = c
        for (radio, driver, bkey), by_label in grouped.items():
            gainstore.add_traffic(self.store, radio, driver, bkey, by_label)

    def refine(self, now: float | None = None) -> list[str]:
        """Promote better settings; with explore, start and end trials. Returns notes."""
        now = time.time() if now is None else now
        policy = self.policy()
        if policy["refine"] == "off":
            return []
        notes = []
        min_s = policy["trial_hours"] * 3600 * 0.8
        jobs = self.manager.supervisor.jobs()
        data = self.store.read()
        for station, info in list((data.get("applied") or {}).items()):
            job = jobs.get(station)
            if job is None or job.state != "running" or not info.get("label"):
                continue
            st = self.manager.station(station)
            if st and st.manual_only:
                continue
            if info.get("source") not in ("tuned", "tuned now", "trial", "stale"):
                continue
            driver, radio, bkey = info["driver"], info["radio"], info["band_key"]
            rec = self.store.record(radio, bkey)
            traffic = rec.get("traffic") or {}
            cur = traffic.get(info["label"], {})
            trial = rec.get("trial")
            restart = False
            if trial:
                if now - trial["since"] < policy["trial_hours"] * 3600:
                    continue
                base = traffic.get(trial["from_label"], {})
                why = gainstore.better(
                    base, traffic.get(trial["label"], {}), policy["min_messages"], min_s
                )
                with self.store.edit() as d:
                    r = gainstore._rec(d, radio, driver, bkey)
                    r.pop("trial", None)
                    r.setdefault("trials_done", {})[trial["label"]] = now
                    if why:
                        r["best"], r["label"] = trial["setting"], trial["label"]
                        r["method"], r["tuned_at"] = "traffic", now
                        r.setdefault("history", []).append(
                            {
                                "time": now,
                                "method": "traffic",
                                "label": trial["label"],
                                "reason": why,
                            }
                        )
                        del r["history"][: -gainstore.HISTORY]
                notes.append(
                    f"{station}: trial {trial['label']} "
                    + (f"kept ({why})" if why else f"ended, back to {trial['from_label']}")
                )
                restart = True
            else:
                best = rec.get("best")
                for label, stats in traffic.items():
                    if label == info["label"] or not stats.get("setting"):
                        continue
                    why = gainstore.better(cur, stats, policy["min_messages"], min_s)
                    if why and not rec.get("pin"):
                        with self.store.edit() as d:
                            r = gainstore._rec(d, radio, driver, bkey)
                            r["best"], r["label"] = stats["setting"], label
                            r["method"], r["tuned_at"] = "traffic", now
                        notes.append(
                            f"{station}: {label} decodes better ({why}); used from the next start"
                        )
                        best = None
                        break
                if (
                    best is not None
                    and policy["refine"] == "explore"
                    and not rec.get("pin")
                    and cur.get("seconds", 0) >= min_s
                    and cur.get("msgs", 0) >= policy["min_messages"]
                ):
                    done = rec.get("trials_done") or {}
                    rungs = ladder_for(driver, rxamp.policy_for(self.store, radio, policy))
                    options = [
                        n
                        for n in gainstore.neighbours(driver, rungs, best, rec.get("ladder_bad"))
                        if now - done.get(gainmodel.label(driver, n), -TRIAL_COOLDOWN_S)
                        >= TRIAL_COOLDOWN_S
                    ]
                    if options:
                        n = min(options, key=lambda o: done.get(gainmodel.label(driver, o), 0))
                        lab = gainmodel.label(driver, n)
                        with self.store.edit() as d:
                            r = gainstore._rec(d, radio, driver, bkey)
                            r["trial"] = {"setting": n, "label": lab, "since": now,
                                          "from_label": info["label"]}  # fmt: skip
                        notes.append(f"{station}: trying {lab} for {policy['trial_hours']:g} h")
                        restart = True
            if restart and policy["refine"] == "explore":
                self._restart(station)
        return notes

    def _restart(self, station: str) -> None:
        m = self.manager
        st = m.station(station)
        if st is None or st.run == "recorder" or st.extra.get("command") == "record":
            return  # a recording is not cut in two: the next one has the new gain
        run = m.planned(st.device)
        try:
            if run is not None and run.station != station:
                m.put_back(station, "gain tuning")  # after the run
                return
            with origin.by("back", "gain tuning"):
                m.restart_station(station)
        except Exception as exc:  # the station keeps its old setting
            m.feed.append(
                {"station": "sdrbox", "received": time.time(), "data": {"error": str(exc)}}
            )

    def start(self) -> None:
        def loop():
            last_tick = time.monotonic()
            while not self._stop.wait(FLUSH_S):
                try:
                    self.flush()
                    if time.monotonic() - last_tick >= TICK_S:
                        last_tick = time.monotonic()
                        for note in self.refine():
                            self.manager.feed.append(
                                {
                                    "station": "sdrbox",
                                    "received": time.time(),
                                    "data": {"gain": note},
                                }
                            )
                except Exception as exc:  # never take the server down
                    self.manager.feed.append(
                        {
                            "station": "sdrbox",
                            "received": time.time(),
                            "data": {"error": f"gain: {exc}"},
                        }
                    )

        self._thread = threading.Thread(target=loop, name="gain-refine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with contextlib.suppress(Exception):
            self.flush()

    # -- views ------------------------------------------------------------------
    def view(self) -> dict:
        policy = self.policy()
        data = self.store.read()
        jobs = self.manager.supervisor.jobs()
        radios = []
        for name, r in self.manager.resolved.items():
            driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
            if driver not in gainmodel.DRIVERS:
                continue
            key = r.device.key if r.device else None
            stored = (data["radios"].get(key) or {}).get("bands", {}) if key else {}
            rules = rxamp.policy_for(self.store, key, policy)
            bands = []
            for bkey, rec in sorted(stored.items()):
                traffic = rec.get("traffic") or {}
                bands.append(
                    {
                        "band_key": bkey,
                        "best": rec.get("best"),
                        "label": rec.get("label"),
                        "pin": rec.get("pin"),
                        "pin_label": rec.get("pin_label"),
                        "trial": rec.get("trial"),
                        "tuned_at": rec.get("tuned_at"),
                        "method": rec.get("method"),
                        "outdated": gainstore.outdated(driver, rec),
                        "measure": rec.get("measure"),
                        "failed": rec.get("failed"),
                        "dc": rec.get("dc"),
                        "dc_failed": rec.get("dc_failed"),
                        "steps": rec.get("steps") or [],
                        "traffic": {
                            lab: {
                                "msgs": t.get("msgs", 0),
                                "hours": round(t.get("seconds", 0) / 3600, 2),
                                "per_hour": round(gainstore.rate(t) * 3600, 1),
                                "snr": round(t["snr_sum"] / t["snr_n"], 1)
                                if t.get("snr_n")
                                else None,
                            }
                            for lab, t in traffic.items()
                        },
                    }
                )
            running = []
            for st in [*self.manager.config.stations_for(name),
                       *[q for q in self.manager.quick.values() if q.device == name]]:  # fmt: skip
                job = jobs.get(st.name)
                info = None if st.manual_only else (data.get("applied") or {}).get(st.name)
                band, bkey, freq, _ = where(st, r.spec, self.manager.config)
                running.append(
                    {
                        "station": st.name,
                        "state": job.state if job else "stopped",
                        "band": band,
                        "band_key": bkey,
                        "freq": freq,
                        "gain": st.gain,
                        "gain_mode": gain_mode(st),
                        "stages": stages_of(st),
                        "why_not": tunable(st, r.device),
                        "applied": info,
                    }
                )
            tx = gainmodel.TX_STAGES.get(driver)
            radios.append(
                {
                    "name": name,
                    "driver": driver,
                    "key": key,
                    "present": r.device is not None,
                    "calibrates": not self._simulated() and dccal.wanted(policy, r.device),
                    "stages": [s.as_dict() for s in gainmodel.stages(driver)],
                    "defaults": gainmodel._DEFAULTS[driver],
                    "agc": gainmodel.AGC_NOTE[driver],
                    "presets": list(gainmodel.AIRSPY_PRESETS) if driver == "airspy" else [],
                    "ladder": [gainmodel.label(driver, x) for x in ladder_for(driver, rules)],
                    "tx": self._tx(driver) if tx else None,
                    "bands": bands,
                    "stations": running,
                    "amp": rxamp.known(data, key),
                }
            )
        return {
            "policy": policy,
            "policy_defaults": gainstore.POLICY_DEFAULTS,
            "radios": radios,
            "band_names": list(gainmodel.BAND_NAMES),
            "tuning": self.slot.view(),
            "last_tune": self.last_tune,
            "store": str(self.store.path),
        }

    def _tx(self, driver: str) -> dict:
        from . import txconsole

        try:
            conf = txconsole.parse_section(self.manager.config.sections.get("tx_console"))
        except ConfigError:
            conf = txconsole.ConsoleConfig()
        return {
            "stages": [s.as_dict() for s in gainmodel.TX_STAGES[driver]],
            "overall": list(txconsole.TX_GAIN[driver]),
            "max_gain": conf.max_gain.get(driver),
            "allow_amp": conf.allow_amp and driver == "hackrf",
        }

    def resolve(self, device: str):
        r = self.manager.resolved.get(device)
        if r is None:
            raise GainError(f"unknown device {device!r}")
        driver = r.spec.match.get("driver") or (r.device.driver if r.device else "")
        if driver not in gainmodel.DRIVERS:
            raise GainError(f"{device}: no gain model for {driver or 'this radio'}")
        return r, driver

    def tune_now(
        self, device: str, freq_text: Any, mode: str = "quick", pause: bool = False
    ) -> dict:
        """Tune a radio for the band of freq now (dashboard). pause: stop the
        station holding the radio for the run and start it again after."""
        if mode not in ("quick", "full"):
            raise GainError("mode is quick or full")
        r, driver = self.resolve(device)
        if r.device is None:
            raise GainError(f"{device}: {r.problem}")
        try:
            freq = float(parse_freq(str(freq_text)))
        except ValueError as exc:
            raise GainError(str(exc)) from None
        policy = self.policy()
        m = self.manager
        active = m.supervisor.active_on(r.device.key)
        if any(job.edge_iq for job in active):
            raise GainError(f"{device} is busy with edge-iq. Stop the transfer before tuning.")
        busy = [j.name for j in active]
        if kept := m.kept(device):  # a recording is not cut in two
            raise GainError(f"{device} is busy: it {kept}")
        if busy and not pause:
            raise GainError(
                f"{device} is busy with {', '.join(busy)}: tick 'pause the station' to tune now"
            )
        offset = int(r.spec.upconverter or 0)
        settings = biastee.device_settings(r.spec, driver)
        fm = regions.fm_band(m.config)
        band = gainmodel.band_of(freq, fm)
        bkey = gainstore.band_key(band, gainmodel.path_tag(offset, settings))
        policy = rxamp.policy_for(self.store, r.device.key, policy)
        amp = device if driver == "hackrf" and policy["hackrf_rx_amp"] else None
        rungs = ladder_for(driver, policy)
        cands = candidates(driver, rungs)
        rec = self.store.record(r.device.key, bkey)
        old = None if gainstore.outdated(driver, rec) else rec.get("best")
        around = gainmodel.ladder_index(driver, rungs, old) if old and mode == "quick" else None
        simulate = r.device.serial.startswith("SIM") or m.settings.demo
        argv = tune_argv(
            m.settings.sdrdsp_python,
            "simulate" if simulate else sdrdsp_target(r.device),
            freq + offset,
            TUNE_RATE[driver],
            cands,
            mode=mode,
            around=around,
            policy=policy,
            settings=settings,
            band=gainmodel.band_range(band, fm),
            scenario="busy" if simulate and band in ("fm", "dab", "ism433") else None,
        )
        for name in busy:
            m.stop_station(name)
        try:
            with rxamp.trying(m, amp):
                result = self._run_slot(argv, policy["tune_timeout"] * (6 if mode == "full" else 1))
            rec = gainstore.save_tune(self.store, r.device.key, driver, bkey, result, mode, cands)
        finally:
            for name in busy:
                self._restart(name)
        self.manager.emit("gains", device=device)
        self.last_tune = {
            "device": device,
            "band_key": bkey,
            "freq": freq,
            "label": rec["label"],
            "reason": result.get("reason"),
            "warnings": result.get("warnings"),
            "seconds": result.get("seconds"),
            "steps": result.get("steps"),
            "time": time.time(),
            "restarted": busy,
        }
        return self.last_tune

    @contextlib.contextmanager
    def _calibration_lease(self, device, resolved, pause):
        """Hold the receiver for both CLI calls and respect later Stop/Free requests."""
        m = self.manager
        key, owner = resolved.device.key, "gain calibration"
        job = station = lease = None
        restarted = []
        try:
            with automation_session(m) as tx, m._lock:
                if m.resolved.get(device) != resolved:
                    raise GainError("receiver changed, refresh the panel")
                if tx or resolved.device.get("in_use") or self.slot.busy():
                    raise GainError(f"{device} is busy")
                if kept := m.kept(device):
                    raise GainError(f"{device} is busy: it {kept}")
                active = m.supervisor.active_on(key)
                if active:
                    current = active[0]
                    if (
                        not pause
                        or current.edge_iq
                        or not current.restart
                        or current.state in ("held", "stopping")
                        or m.leases.holds(key) != 1
                    ):
                        raise GainError(f"{device} is busy with {current.name}, stop it first")
                    station = m.station(current.name)
                    if not station or station.device != device:
                        raise GainError("station changed, refresh the panel")
                    job = m._stop_job(current.name)
                    m.emit("stopped", station=current.name)
                if m.leases.holder(key):
                    raise GainError(f"{device} is busy with {m.leases.holder(key)}")
                lease = m.leases.acquire(key, owner)
            yield restarted
        except DeviceBusy as exc:
            raise GainError(f"{device} is busy: {exc}") from None
        finally:
            with automation_session(m) as tx, m._lock:
                if lease:
                    m.leases.release(key, owner, lease)
                if (
                    job
                    and not tx
                    and not self._stop.is_set()
                    and job.name not in m.stopped
                    and device not in m.freed
                    and m.station(job.name) == station
                    and m.resolved.get(device) == resolved
                    and m.supervisor.get(job.name) is job
                    and (not m.leases.holder(key) or m.planned(device))
                ):
                    self._restart(job.name)
                    if any(j.name == job.name for j in m.supervisor.active_on(key)):
                        restarted.append(job.name)

    def calibrate_now(self, device: str, freq_text: Any, pause: bool = False) -> dict:
        """Remove a bladeRF 1's DC offset for the band of freq now (dashboard),
        with the band's pinned or tuned gain."""
        r, driver = self.resolve(device)
        if r.device is None:
            raise GainError(f"{device}: {r.problem}")
        if self._simulated() or not dccal.wanted(self.policy(), r.device):
            raise GainError(
                f"{device}: calibration needs an enabled local bladeRF Classic with a hardware serial"
            )
        try:
            freq = float(parse_freq(str(freq_text)))
        except ValueError as exc:
            raise GainError(str(exc)) from None
        offset = int(r.spec.upconverter or 0)
        band = gainmodel.band_of(freq, regions.fm_band(self.manager.config))
        bkey = gainstore.band_key(
            band, gainmodel.path_tag(offset, biastee.device_settings(r.spec, driver))
        )
        rec = self.store.record(r.device.key, bkey)
        where = (self.store, r.device.key, driver, bkey)
        try:
            setting = rec.get("pin") or rec.get("best")
            dccal.argv(r.device, r.spec, freq + offset, setting)  # validate before pausing
            with self._calibration_lease(device, r, pause) as restarted:
                res = dccal.run(r.device, r.spec, freq + offset, setting, self._popen("DC"))
                gainstore.save_dc(*where, res)
        except dccal.CalError as exc:
            if not isinstance(exc, dccal.NotNeeded):
                gainstore.save_dc(*where, None, str(exc))
            raise GainError(f"{device}: {exc}") from None
        return {"device": device, "band_key": bkey, "restarted": restarted, **res}

    def _run_slot(self, argv: list[str], timeout: float) -> dict:
        return run_tune(argv, self.manager.settings.sdrdsp_dir, timeout, self._popen("gain tune"))

    def check_amp(self, device: str, freq_text: Any = "", pause: bool = False) -> dict:
        """Does a HackRF's receive amplifier still work? (dashboard, rxamp.py)"""

        def run(argv, timeout):
            popen = self._popen("amplifier check")
            folder = self.manager.settings.sdrdsp_dir
            return run_tune(argv, folder, timeout, popen, event="ampcheck")

        try:
            freq = float(parse_freq(str(freq_text))) if str(freq_text or "").strip() else None
        except ValueError as exc:
            raise GainError(str(exc)) from None
        return rxamp.check_now(self, device, freq, pause, run)

    def _popen(self, label: str):
        """Runs one radio program at a time, which Cancel on the dashboard can end."""
        from .invent import PanelError

        def popen(a, **kw):
            t = kw.pop("timeout")
            try:
                proc = self.slot.start(
                    a,
                    label,
                    False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    **oscompat.GROUP,
                    **kw,
                )
            except PanelError as exc:
                raise GainError(str(exc)) from None
            result = bounded_communicate(
                proc,
                t,
                stdout_limit=TUNE_STDOUT_MAX,
                stderr_limit=TUNE_STDERR_MAX,
                stop=lambda: oscompat.signal_group(proc.pid, oscompat.SIGKILL),
            )
            cancelled = self.slot.done(proc)
            if cancelled:
                raise GainError("cancelled")
            if result.timed_out:
                raise subprocess.TimeoutExpired(a, t)
            if result.error:
                raise GainError(f"{label} output refused: {result.error}")
            return subprocess.CompletedProcess(a, result.returncode, result.stdout, result.stderr)

        return popen

    def pin(self, device: str, band_key: str, setting: Any) -> dict:
        r, driver = self.resolve(device)
        if r.device is None:
            raise GainError(f"{device}: {r.problem}")
        if not band_key:
            raise GainError("which band? (e.g. 2m, or a station's band)")
        try:
            rec = gainstore.set_pin(self.store, r.device.key, driver, band_key, setting)
        except gainmodel.GainError as exc:
            raise GainError(str(exc)) from None
        self.manager.emit("gains", device=device)
        return rec

    def forget(self, device: str, band_key: str | None) -> bool:
        r, _ = self.resolve(device)
        if r.device is None:
            raise GainError(f"{device}: {r.problem}")
        gone = gainstore.forget(self.store, r.device.key, band_key or None)
        self.manager.emit("gains", device=device)
        return gone

    def routes(self, app) -> None:
        import asyncio

        from fastapi import Body, HTTPException

        def answer(fn, *a):
            try:
                return fn(*a)
            except (GainError, ConfigError, gainmodel.GainError) as exc:
                msg = str(exc)
                code = (
                    499
                    if msg == "cancelled"
                    else 409
                    if "busy" in msg or "still running" in msg
                    else 422
                )
                raise HTTPException(code, msg) from None

        @app.get("/api/gain")
        def gain():
            return self.view()

        @app.post("/api/gain/policy")
        def policy(b: dict = Body(default={})):  # noqa: B008
            return answer(self.store.set_policy, b, self.section)

        @app.post("/api/gain/tune")
        async def tune(b: dict = Body(default={})):  # noqa: B008
            return await asyncio.to_thread(
                answer,
                self.tune_now,
                str(b.get("device", "")),
                b.get("freq", ""),
                str(b.get("mode", "quick")),
                bool(b.get("pause")),
            )

        @app.post("/api/gain/calibrate")
        async def calibrate(b: dict = Body(default={})):  # noqa: B008
            return await asyncio.to_thread(
                answer,
                self.calibrate_now,
                str(b.get("device", "")),
                b.get("freq", ""),
                b.get("pause") is True,
            )

        @app.post("/api/gain/amp")
        async def amp(b: dict = Body(default={})):  # noqa: B008
            return await asyncio.to_thread(
                answer,
                self.check_amp,
                str(b.get("device", "")),
                b.get("freq", ""),
                b.get("pause") is True,
            )

        @app.post("/api/gain/cancel")
        def cancel():
            return {"cancelled": self.slot.cancel()}

        @app.post("/api/gain/pin")
        def pin(b: dict = Body(default={})):  # noqa: B008
            return answer(
                self.pin, str(b.get("device", "")), str(b.get("band", "")), b.get("setting")
            )

        @app.post("/api/gain/unpin")
        def unpin(b: dict = Body(default={})):  # noqa: B008
            return answer(self.pin, str(b.get("device", "")), str(b.get("band", "")), None)

        @app.post("/api/gain/forget")
        def forget(b: dict = Body(default={})):  # noqa: B008
            return {"forgotten": answer(self.forget, str(b.get("device", "")), b.get("band"))}

    def status(self) -> dict | None:
        data = self.store.read()
        applied = data.get("applied") or {}
        jobs = self.manager.supervisor.jobs()
        live = {
            s: {"label": a.get("label"), "source": a.get("source"), "band": a.get("band")}
            for s, a in applied.items()
            if a.get("label") and s in jobs and jobs[s].state == "running"
        }
        return {"stations": live} if live else None


def store_path(args, settings) -> Path:
    if getattr(args, "gain_store", None):
        return Path(args.gain_store)
    if os.environ.get("SDRBOX_GAIN_STORE"):
        return Path(os.environ["SDRBOX_GAIN_STORE"])
    if getattr(args, "simulate", None) is not None or settings.demo:
        return Path(settings.data_dir) / "gain" / "tuning.json"
    return gainstore.DEFAULT_PATH


def make_extension(args, config, manager):
    if not hasattr(manager, "launch_hooks"):
        return None
    path = store_path(args, manager.settings)
    store = gainstore.Store(path)
    section = config.sections.get("autotune")
    gainstore.parse_policy(section)  # a bad section stops serve with a clear message
    return Gain(manager, store, section, path.parent / "launch")


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--gain-store",
        help=f"gain tuning store (default {gainstore.DEFAULT_PATH}; data dir when simulated)",
    )


# -- CLI -------------------------------------------------------------------------------


def parse_setting(text: str) -> Any:
    """'LNA=32,VGA=20,AMP=0', 'linearity:14' or a plain number."""
    text = text.strip()
    for preset in gainmodel.AIRSPY_PRESETS:
        if text.startswith(preset + ":"):
            return {"preset": preset, "step": int(text.split(":", 1)[1])}
    if "=" in text:
        out = {}
        for part in text.split(","):
            k, _, v = part.partition("=")
            out[k.strip()] = float(v)
        return {"stages": out}
    return float(text)


def cmd_gain(args, out) -> int:
    from . import config as cfg

    if args.gain_cmd in ("calibrate", "launch") and getattr(args, "simulate", None) is not None:
        out.write("error: hardware calibration and launch are unavailable with --simulate\n")
        return 2
    if args.gain_cmd == "launch":
        return launch(Path(args.plan), out)
    if args.gain_cmd == "stages":
        d = args.driver
        if d not in gainmodel.DRIVERS:
            out.write(f"error: driver is one of {', '.join(gainmodel.DRIVERS)}\n")
            return 2
        out.write(f"{d} receive stages (without a setting: {gainmodel.AGC_NOTE[d]}):\n")

        def show_stage(s: gainmodel.Stage) -> None:
            if s.name == "AMP":
                rng = "0 off / 14 on (about 11 dB)"
            elif s.values:
                rng = ", ".join(f"{v:g}" for v in s.values) + " dB"
            else:
                rng = f"{s.lo:g}..{s.hi:g} step {s.step:g} dB"
            out.write(f"  {s.name:8} {rng}  {s.label}\n")

        for s in gainmodel.stages(d):
            show_stage(s)
        if d in gainmodel.TX_STAGES:
            out.write(f"{d} transmit stages (capped by tx_console max_gain / allow_amp):\n")
            for s in gainmodel.TX_STAGES[d]:
                show_stage(s)
        rungs = ladder_for(d, gainstore.POLICY_DEFAULTS)
        out.write(f"auto-tune ladder ({len(rungs)} steps): ")
        out.write(", ".join(gainmodel.label(d, r) for r in rungs) + "\n")
        return 0
    store = gainstore.Store(args.store)
    if args.gain_cmd == "show":
        data = store.read()
        if args.json:
            out.write(json.dumps(data, indent=2) + "\n")
            return 0
        if not data["radios"]:
            out.write("Nothing tuned yet.\n")
            return 0
        out.write(
            "| Radio | Band | Setting | Source | Floor (dBFS/Hz) | Floor rise | SNR | Headroom | Tuned |\n"
        )
        out.write("| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")
        for radio, r in sorted(data["radios"].items()):
            for bkey, rec in sorted(r.get("bands", {}).items()):
                m = rec.get("measure") or {}
                when = (
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(rec["tuned_at"]))
                    if rec.get("tuned_at")
                    else "-"
                )
                src = "pinned" if rec.get("pin") else rec.get("method", "-")
                if not rec.get("pin") and gainstore.outdated(r.get("driver", ""), rec):
                    src += ", older tuner: tune again"
                lab = rec.get("pin_label") if rec.get("pin") else rec.get("label", "-")
                out.write(
                    f"| {radio} | {bkey} | {lab} | {src} | {m.get('floor_dbfs_hz', '-')} | "
                    f"{m.get('rise_db', '-')} dB | "
                    f"{m.get('snr_db', '-')} dB | {m.get('headroom_db', '-')} dB | {when} |\n"
                )
        for radio in sorted(data["radios"]):
            if amp := rxamp.known(data, radio):
                out.write(f"\n{radio}: {amp['text']}\n")
        return 0
    from .cli import make_backend
    from .inventory import discover_radios

    conf = cfg.load(args.config)
    found = discover_radios(make_backend(args.simulate), conf)
    res = cfg.resolve(conf, found)
    r = res.get(args.device)
    if r is None:
        out.write(f"error: unknown device {args.device}\n")
        return 2
    if r.device is None:
        out.write(f"error: {args.device}: {r.problem}\n")
        return 1
    driver = r.device.driver
    if driver not in gainmodel.DRIVERS:
        out.write(f"error: no gain model for {driver}\n")
        return 2
    if args.gain_cmd in ("pin", "unpin"):
        setting = parse_setting(args.setting) if args.gain_cmd == "pin" else None
        try:
            rec = gainstore.set_pin(store, r.device.key, driver, args.band, setting)
        except gainmodel.GainError as exc:
            out.write(f"error: {exc}\n")
            return 2
        out.write(
            f"{args.device} {args.band}: "
            + (f"pinned {rec['pin_label']}\n" if setting else "unpinned\n")
        )
        return 0
    if args.gain_cmd == "forget":
        ok = gainstore.forget(store, r.device.key, args.band)
        out.write("forgotten\n" if ok else "nothing stored\n")
        return 0
    if args.gain_cmd == "amp":
        freq = float(parse_freq(args.freq)) if args.freq else None
        folder = sdrdsp_jobs.default_repo_dir()
        run = lambda argv, t: run_tune(argv, folder, t, event="ampcheck")  # noqa: E731
        return rxamp.cmd_check(store, r.device, r.spec, freq, run, out)
    # tune, calibrate
    policy = rxamp.policy_for(store, r.device.key, store.policy(conf.sections.get("autotune")))
    freq = float(parse_freq(args.freq))
    offset = int(r.spec.upconverter or 0)
    fm = regions.fm_band(conf)
    band = gainmodel.band_of(freq, fm)
    bkey = gainstore.band_key(
        band, gainmodel.path_tag(offset, biastee.device_settings(r.spec, driver))
    )
    if args.gain_cmd == "calibrate":
        if r.device.get("in_use") or not dccal.wanted(policy, r.device):
            out.write(
                "error: calibration needs an enabled idle local bladeRF Classic with a hardware serial\n"
            )
            return 2
        rec = store.record(r.device.key, bkey)
        try:
            res = dccal.run(r.device, r.spec, freq + offset, rec.get("pin") or rec.get("best"))
        except dccal.CalError as exc:
            out.write(f"error: {exc}\n")
            return 1
        gainstore.save_dc(store, r.device.key, driver, bkey, res)
        out.write(f"{args.device} {bkey}: DC offset removed (I {res['i']}, Q {res['q']})\n")
        return 0
    rungs = ladder_for(driver, policy)
    cands = candidates(driver, rungs)
    argv = tune_argv(
        sdrdsp_jobs.default_python(),
        "simulate" if args.simulate is not None else sdrdsp_target(r.device),
        freq + offset,
        TUNE_RATE[driver],
        cands,
        mode="full" if args.full else "quick",
        around=None,
        policy=policy,
        settings=biastee.device_settings(r.spec, driver),
        band=gainmodel.band_range(band, fm),
    )
    try:
        result = run_tune(
            argv, sdrdsp_jobs.default_repo_dir(), policy["tune_timeout"] * (6 if args.full else 1)
        )
    except GainError as exc:
        out.write(f"error: {exc}\n")
        return 1
    rec = gainstore.save_tune(
        store, r.device.key, driver, bkey, result, "full" if args.full else "quick", cands
    )
    out.write(f"{args.device} {bkey}: {rec['label']} ({result.get('reason')})\n")
    if result.get("floor_dbfs_hz") is not None:
        out.write(f"Noise floor {result['floor_dbfs_hz']} dBFS/Hz\n")
    for w in result.get("warnings") or []:
        out.write(f"warning: {w}\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("gain", help="per-radio gain stages, auto-tuning, stored best settings")
    p.add_argument("--store", default=str(gainstore.DEFAULT_PATH), help="gain tuning store")
    g = p.add_subparsers(dest="gain_cmd", required=True)
    sh = g.add_parser("show", help="stored settings per radio and band")
    sh.add_argument("--json", action="store_true")
    stg = g.add_parser("stages", help="a radio type's gain stages, ranges and tuning ladder")
    stg.add_argument("driver", help="rtlsdr, airspy, hackrf or bladerf")
    tu = g.add_parser("tune", help="tune a radio for a frequency's band now (radio must be free)")
    tu.add_argument("device")
    tu.add_argument("freq")
    tu.add_argument("--full", action="store_true", help="every step, across the band")
    ca = g.add_parser(
        "calibrate", help="remove a bladeRF 1's DC offset at a frequency now (radio must be free)"
    )
    ca.add_argument("device")
    ca.add_argument("freq")
    am = g.add_parser(
        "amp", help="does a HackRF's receive amplifier still work? (radio must be free)"
    )
    am.add_argument("device")
    am.add_argument("freq", nargs="?", help="a band with steady signals (default: FM radio)")
    pi = g.add_parser("pin", help="fix a setting for a radio and band")
    pi.add_argument("device")
    pi.add_argument("band", help="band key as `sdrbox gain show` lists it, e.g. 2m")
    pi.add_argument("setting", help="LNA=32,VGA=20,AMP=0 | linearity:14 | 33.8")
    un = g.add_parser("unpin", help="remove a pinned setting")
    un.add_argument("device")
    un.add_argument("band")
    fo = g.add_parser("forget", help="forget what is stored for a radio (or one band)")
    fo.add_argument("device")
    fo.add_argument("band", nargs="?")
    la = g.add_parser("launch", help="(internal) tune if needed, then run a station")
    la.add_argument("plan")
    for sp in (sh, stg, tu, ca, am, pi, un, fo, la):
        sp.set_defaults(func=cmd_gain)
