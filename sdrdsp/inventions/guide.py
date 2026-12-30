"""Help for using the inventions: where to listen, how to get the input, what went wrong.

`sdrdsp invent show NAME` prints this guide for one invention, `run` and
`live` use it to check an input before analysing it and to turn a failure
into a message that says what to do, and the dashboard's Invent panel shows
the same frequencies and hints.

    FREQS   frequencies to try (Hz, what is there), the first is the demo's
    GET     how to make the input: a recording or a decoder command
    TIPS    the usual pitfall
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from pathlib import Path

# Frequencies to try, per invention: (Hz, what is there). Empty where the
# input is not radio IQ at one frequency (logs from other programs).
FREQS: dict[str, list[tuple[float, str]]] = {
    "meteors": [(143.049e6, "GRAVES radar 143.050 MHz, USB 1 kHz below: pings near 1 kHz")],
    "hydrogen": [(1420.405751e6, "neutral hydrogen line (21 cm); 2.4 MS/s or more")],
    "presence": [
        (433.92e6, "your own 433 MHz sensor or key fob as the carrier"),
        (98.0e6, "or any steady FM broadcast carrier crossing the room"),
    ],
    "navaids": [
        (113.0e6, "a VOR (108.00-117.95 MHz): pick the one on your aviation chart"),
        (109.5e6, "an ILS localizer (odd tenths 108.1-111.95 MHz)"),
    ],
    "trunk-id": [
        (446.00625e6, "PMR446 channel 1 (analogue FM)"),
        (446.10625e6, "dPMR446 / DMR446 digital channels (446.1-446.2 MHz)"),
        (390e6, "TETRA 380-400 MHz band: identification only, no decoding"),
    ],
    "sync-id": [
        (446.10625e6, "dPMR446 / DMR446 digital channels (446.1-446.2 MHz)"),
        (438.8e6, "amateur DMR / YSF / D-STAR repeaters (70 cm)"),
    ],
    "tetra": [
        (420e6, "410-430 MHz: civil TETRA (transport, airports, utilities)"),
        (460e6, "450-470 MHz: civil TETRA and PMR"),
        (392.5e6, "390-395 MHz: public-safety downlinks (TETRA; in CH and FR they are TETRAPOL)"),
    ],
    "dmr": [
        (438.8e6, "438.2-439.425 MHz: amateur 70 cm repeater outputs (IARU Region 1 plan)"),
        (446.1e6, "446.0-446.2 MHz: licence-free DMR446 handhelds"),
        (145.7e6, "145.6-145.8 MHz: amateur 2 m repeater outputs"),
        (460e6, "440-470 MHz: company networks"),
    ],
    "radiosonde": [
        (403e6, "the middle of 400-406 MHz: most services use 402 to 405 MHz"),
        (401.5e6, "400.2-402.8 MHz with a 2.4 MS/s receiver"),
        (405e6, "403.8-406.2 MHz with a 2.4 MS/s receiver"),
    ],
    "fm-stations": [
        (98e6, "the middle of the FM band, 87.5-108 MHz"),
        (88.7e6, "87.5-89.9 MHz: long-distance stations show here first in summer"),
        (106.8e6, "105.6-108 MHz: the top of the band"),
        (82e6, "80.8-83.2 MHz: Japan (76-99 MHz) and Brazil (from 76 MHz) only"),
    ],
    "known-senders": [
        (113e6, "VOR and ILS of airports, 108-118 MHz: 2.1 MHz of it at a time"),
        (144.45e6, "amateur beacons 144.4-144.5 MHz (also 432.45, 1296.9, 50.45 and 28.25 MHz)"),
        (227.36e6, "a DAB+ block, right on its middle: the transmitters of the network"),
        (439e6, "FM repeaters of the 70 cm band by their tone (2 m: 145.7 MHz)"),
        (14.1e6, "the 18 NCDXF beacons, 3 minutes (also 18.11, 21.15, 24.93 and 28.2 MHz)"),
        (77.5e3, "DCF77 (MSF, WWVB and JJY 60 kHz, ALS162 162 kHz)"),
        (137.5e6, "Orbcomm satellites 137.2-137.8 MHz"),
        (1626.27e6, "Iridium satellites, the ring alert channel"),
        (1537.1e6, "Inmarsat over the Indian Ocean (1541.45 and 1537.7 MHz over the others)"),
    ],
    "doppler-pass": [
        (145.825e6, "ISS APRS digipeater"),
        (437.8e6, "amateur satellite beacons (435-438 MHz)"),
        (137.9e6, "Meteor-M LRPT"),
    ],
    "sid": [
        (23.4e3, "DHO38 (Germany) 23.4 kHz"),
        (19.6e3, "GBZ (UK) 19.6 kHz"),
        (20.27e3, "ICV (Italy) 20.27 kHz"),
        (18.3e3, "HWU (France) 18.3 kHz"),
    ],
    "sferics": [(10e3, "VLF 3-30 kHz, centred on 10 kHz")],
    "ism-census": [
        (433.92e6, "433 MHz ISM (weather stations, tyre sensors)"),
        (868.3e6, "868 MHz SRD (meters, alarms)"),
        (315e6, "315 MHz (cars, North America)"),
    ],
    "aprs": [(144.8e6, "APRS Europe"), (144.39e6, "APRS North America")],
    "remote-id": [
        (2.402e9, "Bluetooth advertising channel 37 (also 2426 and 2480 MHz)"),
        (2.437e9, "WiFi channel 6 beacons"),
    ],
    "wspr": [
        (14.0956e6, "20 m WSPR dial (day)"),
        (7.0386e6, "40 m WSPR dial (night)"),
        (10.1387e6, "30 m WSPR dial"),
    ],
    "inmarsat": [(1.5375e9, "Inmarsat L-band 1525-1559 MHz: the EGC channel of your satellite")],
    "wifi-census": [
        (2.412e9, "WiFi channel 1"),
        (2.437e9, "WiFi channel 6"),
        (2.462e9, "WiFi channel 11"),
    ],
    "aircraft-weather": [(1090e6, "ADS-B / Mode S (readsb)")],
    "spectrum-watch": [(2.45e9, "2.4 GHz ISM band, swept 2400-2500 MHz")],
    "pmr446": [(446.1e6, "PMR446 446.0-446.2 MHz, 16 channels of 12.5 kHz")],
    "coax-light": [(250e6, "a sweep over 1-500 MHz through the coax stub")],
    "passive-radar": [(227.36e6, "a DAB+ block (e.g. 12C 227.360 MHz) as the illuminator")],
    "clocks": [(10e6, "the 10 MHz GPSDO reference, or any steady carrier")],
    "crystal-tempco": [(10e6, "a steady carrier against the GPSDO, with a thermometer log")],
    "sidereal": [(1420.405751e6, "hydrogen line drift scans, two days or more")],
    "refraction": [(1090e6, "ADS-B positions from readsb, hours of aircraft.json")],
    "trunk-stats": [],
    "gps-tof": [(1575.42e6, "GPS L1 C/A: active GPS antenna, bias tee on (biastee=true)")],
    "echo-tof": [
        (227.36e6, "DAB+ block 12C 227.360 MHz (use your strongest DAB block)"),
        (174.928e6, "DAB+ block 5A 174.928 MHz"),
    ],
    "moon-echo": [(143.049e6, "GRAVES radar 143.050 MHz, tuned 1 kHz below (as for meteors)")],
    "faraday": [
        (145.9e6, "2 m amateur satellite sub-band 145.8-146.0 MHz: cubesat beacons"),
        (437.0e6, "70 cm cubesat beacons (435-438 MHz): fewer fades, rotation falls as 1/f^2"),
    ],
    "johnson-noise": [(100e6, "any frequency: a 50 ohm terminator on the input, nothing else")],
    "radio-check": [
        (99.8e6, "the 10th harmonic of the 10 MHz GPSDO, 200 kHz above the centre"),
        (144.3e6, "or the HackRF transmitting into the Airspy through 60 dB of attenuators"),
    ],
    "gain-linearity": [(144.3e6, "a carrier stepped by an attenuator, e.g. 144.3 MHz")],
    "talk-o-meter": [(98.0e6, "any FM broadcast station (87.5-108 MHz): give its frequency")],
    "sky-bingo": [(1090e6, "ADS-B / Mode S (readsb)")],
    "gps-watch": [(1090e6, "ADS-B / Mode S (readsb)")],
    "band-music": [
        (98.0e6, "the FM broadcast band, a 2.5 MHz slice"),
        (145.0e6, "the 2 m band (repeaters play staccato)"),
        (2.45e9, "2.4 GHz WiFi with hackrf_sweep (HackRF only)"),
    ],
    "fuzz": [],
}

# How to get the input for `run` (and for `live`, a source to pipe in).
GET: dict[str, str] = {
    "meteors": "python3 -m sdrdsp record airspy 143.049M --rate 2.5M --channel 8k --seconds 600",
    "hydrogen": "python3 -m sdrdsp record airspy 1420.405751M --rate 2.5M --seconds 120",
    "presence": "python3 -m sdrdsp record rtlsdr 433.92M --rate 1.024M --channel 8k --seconds 300",
    "navaids": "python3 -m sdrdsp record rtlsdr 113M --rate 1.024M --channel 48k --seconds 30",
    "trunk-id": "python3 -m sdrdsp record rtlsdr 446.00625M --rate 1.024M --channel 96k --seconds 30",
    "sync-id": "python3 -m sdrdsp record rtlsdr 446.10625M --rate 1.024M --channel 96k --seconds 30",
    "tetra": "python3 -m sdrdsp record hackrf 420M --rate 10M --seconds 4",
    "dmr": "python3 -m sdrdsp record rtlsdr 438.8M --rate 2.4M --seconds 4",
    "radiosonde": "python3 -m sdrdsp record hackrf 403M --rate 8M --seconds 10",
    "fm-stations": "python3 -m sdrdsp record hackrf 98M --rate 20M --seconds 3",
    "known-senders": "python3 -m sdrdsp record rtlsdr 113M --rate 2.4M --seconds 10",
    "doppler-pass": "python3 -m sdrdsp record rtlsdr 145.825M --rate 1.024M --channel 48k --seconds 600",
    "sid": "python3 -m sdrdsp record rtlsdr 23.4k --setting direct_samp=2 --rate 1.024M --channel 48k --seconds 3600",
    "sferics": "python3 -m sdrdsp record rtlsdr 10k --setting direct_samp=2 --rate 1.024M --channel 96k --seconds 600",
    "ism-census": "rtl_433 -F json -M level -M time:unix > ism.jsonl   (or live from a radio: sdrdsp iq | rtl_433)",
    "aprs": "direwolf -t 0 -c scripts/direwolf-rx.conf  (TNC2 lines), or live from a radio: sdrdsp rx | direwolf",
    "remote-id": "a BLE/WiFi sniffer printing hex payloads, one per line",
    "trunk-stats": "trunk-recorder call JSON files (callLog), one JSON object per line",
    "wspr": "python3 -m sdrdsp record hackrf 14.0956M --rate 2M --channel 12k --seconds 120 (wsprd decodes it), "
    "wsprd's ALL_WSPR.TXT, or `sdrdsp hub fetch wspr`",
    "inmarsat": "an EGC decoder's JSON lines (e.g. from an L-band patch and LNA)",
    "wifi-census": "tshark -I -i wlan0mon -T fields -e frame.time_epoch -e wlan.sa -e radiotap.dbm_antsignal",
    "aircraft-weather": "readsb's aircraft.json snapshots (the sdrbox adsb station writes them)",
    "spectrum-watch": "hackrf_sweep -f 2400:2500 -w 500000 > sweep.csv",
    "pmr446": "rtl_power -f 446.0M:446.2M:6.25k -i 1 pmr.csv  (or live: sdrdsp invent live pmr446 airspy)",
    "coax-light": "hackrf_sweep -f 1:500 -w 100000 -1 > stub.csv  (stub on a splitter)",
    "passive-radar": "two coherent recordings (reference and surveillance), same clock",
    "clocks": "python3 -m sdrdsp record rtlsdr 10M --rate 1.024M --channel 8k --seconds 3600",
    "crystal-tempco": "an error log (sdrbox bench --carrier) and a thermometer CSV",
    "sidereal": "drift-scan results from hydrogen runs over two or more days",
    "refraction": "a folder of readsb aircraft.json snapshots over hours",
    "gps-tof": "python3 -m sdrdsp record airspy 1575.42M --rate 2.5M --setting biastee=true --seconds 2",
    "echo-tof": "python3 -m sdrdsp record airspy 227.36M --rate 2.5M --seconds 2",
    "moon-echo": "python3 -m sdrdsp record airspy 143.049M --rate 2.5M --channel 8k --seconds 600",
    "faraday": "python3 -m sdrdsp record hackrf 145.9M --rate 2M --channel 48k --seconds 600  (one pass)",
    "johnson-noise": "record a terminator at each temperature (sdrdsp record airspy 100M --rate 2.5M --seconds 5), then a CSV: temp_c,recording.sigmf-meta",
    "radio-check": "python3 -m sdrdsp record airspy 99.8M --rate 2.5M --seconds 2  (carrier at 100 MHz, 200 kHz off-centre)",
    "gain-linearity": "a CSV you write while stepping the attenuator: input_db,output_dbfs,gain",
    "talk-o-meter": "python3 -m sdrdsp record hackrf 98.0M --rate 2M --channel 250k --seconds 600",
    "sky-bingo": "readsb's aircraft.json snapshots (the sdrbox adsb station writes them)",
    "gps-watch": "readsb's aircraft.json snapshots (the sdrbox adsb station writes them)",
    "band-music": "python3 -m sdrdsp record airspy 98M --rate 2.5M --seconds 30, or hackrf_sweep -f 2400:2500 -w 500000 -N 120 > sweep.csv",
    "fuzz": "nothing: it makes its own inputs (sdrdsp invent run fuzz all)",
}

TIPS: dict[str, str] = {
    "meteors": "Point the antenna towards Dijon (France). Most pings come after midnight; "
    "peaks around 13-14 Dec (Geminids) and 12 Aug (Perseids).",
    "hydrogen": "Needs a dish or horn, an LNA and a 1420 MHz filter; a bare RTL-SDR sees nothing.",
    "presence": "The carrier must be steady: a broadcast or your own beacon, not bursts.",
    "sid": "VLF needs direct sampling (RTL-SDR V3 direct_samp=2) or an upconverter, and a long wire.",
    "sferics": "VLF needs direct sampling or an upconverter; mains hum masks it indoors.",
    "ism-census": "Only device type, counts and levels are kept; IDs are hashed with a daily salt.",
    "trunk-id": "Identification only: no voice, no decryption.",
    "sync-id": "Reads only the frame sync word: no voice, no data, no decryption.",
    "tetra": "Broadcast signalling only: no voice, no messages, no addresses, no decryption. "
    "In CH and FR the 380-400 MHz public-safety networks are TETRAPOL (Polycom, INPT): not "
    "read here, but by the network watch (docs/tetrapol.md).",
    "dmr": "Never content: no voice, no messages, no radio or talkgroup numbers, no decryption. "
    "Many repeaters transmit only while somebody talks: let it run for a while, or record "
    "during a conversation.",
    "radiosonde": "Most stations launch about an hour before 00 and 12 UTC. A balloon at 30 km is "
    "heard over 300 km away. The temperature of a Vaisala RS41 needs calibration values that "
    "arrive over 51 seconds. sondehub.org shows what is in the air now.",
    "fm-stations": "A strong local station can overload the receiver: lower the gain if names are "
    "missing. Fetch the transmitter register on the RF map for the distance to each site, or "
    "import your own list there. The position tells which band and codes the country uses; "
    "without one say --set country=JP. "
    "--set far=250 is the distance (km) from which a station counts as distant.",
    "known-senders": "The frequency chooses the kind: rate and length follow from it. A "
    "repeater sends only while somebody talks. The short-wave beacons go by the clock of this "
    "computer, which must be right to a second.",
    "wspr": "HF: the HackRF tunes it directly (a long wire, an HF filter helps); the Airspy R2 "
    "needs a SpyVerter. Add --set rx_loc=<your locator> for distances. Spots are public: "
    "`sdrdsp hub fetch wspr` gets them without a receiver.",
    "remote-id": "Your radio cannot decode BLE: feed it a sniffer's payloads.",
    "aprs": "Live from a radio runs Dire Wolf on sdrdsp's FM audio: sudo apt install direwolf.",
    "spectrum-watch": "2.4 GHz is above the Airspy R2 (1.8 GHz): there give --span for a band "
    "it reaches, e.g. --span 863M:870M. A HackRF sweeps 2.4 GHz with hackrf_sweep.",
    "coax-light": "A HackRF sweeps 1-500 MHz; an Airspy R2 starts at 24 MHz, enough for stubs "
    "under ~2 m.",
    "clocks": "The Airspy R2 starts at 24 MHz: measure a harmonic of the 10 MHz reference "
    "(e.g. --freq 30M), or use the HackRF.",
    "passive-radar": "Both channels must share one clock (GPSDO or a common crystal).",
    "gps-tof": "Turn the bias tee on for the active antenna. A HackRF without TCXO can be 20 ppm "
    "off (30 kHz at L1): add --set search=40000.",
    "echo-tof": "Pick the strongest DAB block; echoes from mountains show 20-200 us later.",
    "moon-echo": "Give your position (--set home=LAT:LON). The Moon must be in GRAVES' southern sky "
    "and above your horizon; aim the Yagi at it.",
    "faraday": "Use a linear antenna held still; circularly polarised satellites do not fade.",
    "johnson-noise": "Seal the terminator in a bag before it goes in water; wait for it to settle.",
    "radio-check": "Never on the air: a generator or the HackRF through 60 dB+ of attenuators "
    "into a dummy load path, TX guard on.",
    "gain-linearity": "HackRF as the source only behind the TX guard, through attenuators, "
    "never into an antenna.",
    "talk-o-meter": "Any station works; news and talk shows score high, music stations low.",
    "sky-bingo": "A new card every day (--set card=YYYYMMDD for another).",
    "gps-watch": "Better with hours of data: run it on a log, one aircraft.json per line, and give "
    "--set home=LAT:LON for distances.",
    "band-music": "A sweep with many rows makes a longer song; --set beat=0.15 plays faster.",
    "fuzz": "--set cases=500 digs deeper; --set out=DIR keeps the inputs that crashed.",
}

# Decoders and tools the text inventions read from, and their package.
TOOLS = {
    "rtl_433": "sudo apt install rtl-433",
    "direwolf": "sudo apt install direwolf",
    "readsb": "scripts/06-adsb.sh, or the sdrbox adsb station (docs/adsb.md)",
    "hackrf_sweep": "sudo apt install hackrf",
    "rtl_power": "sudo apt install rtl-sdr",
    "tshark": "sudo apt install tshark",
    "wsprd": "sudo apt install wsjtx",
    "trunk-recorder": "see docs/inventions.md#trunked-radio-traffic-talkgroups-erlangs-and-blocking",
}
TOOL_OF = {
    "ism-census": "rtl_433",
    "aprs": "direwolf",
    "aircraft-weather": "readsb",
    "gps-watch": "readsb",
    "spectrum-watch": "hackrf_sweep",
    "coax-light": "hackrf_sweep",
    "pmr446": "rtl_power",
    "wifi-census": "tshark",
    "wspr": "wsprd",
    "trunk-stats": "trunk-recorder",
}

IQ_SUFFIX = ".sigmf-meta"


def freqs(name: str, country: str | None = None) -> list[tuple[float, str]]:
    """Frequencies to try, those of the country first (local.py)."""
    from . import local

    return local.freqs(name, FREQS.get(name) or [], country)


def close(name: str, names) -> list[str]:
    """Invention names that look like a mistyped `name`."""
    names = list(names)
    hits = difflib.get_close_matches(name, names, n=3, cutoff=0.5)
    return hits or [n for n in names if name and name in n][:3]


def unknown(name: str, names) -> str:
    hits = close(name, names)
    hint = f"did you mean {' or '.join(hits)}?" if hits else "see `sdrdsp invent list`"
    return f"no invention called {name!r}: {hint}"


def options(module) -> list[tuple[str, str]]:
    """The --set keys run() reads, with their defaults, from its source."""
    import inspect

    try:
        src = inspect.getsource(module.run)
    except (OSError, TypeError, AttributeError):
        return []
    out, seen = [], set()
    for m in re.finditer(r"opts\.get\(\s*[\"'](\w+)[\"']\s*(?:,\s*([^)]*?))?\)", src):
        key = m.group(1)
        if key in seen or key == "t0":
            continue
        seen.add(key)
        out.append((key, (m.group(2) or "").strip().strip("'\"") or "none"))
    return out


def iq_input(name: str) -> bool:
    """True when run() wants a SigMF recording rather than a text log."""
    from .live import plan

    lv = plan(name)
    if lv.kind:
        return lv.kind == "iq"
    return name in ("passive-radar", "clocks")


def guide(name: str, module=None, country: str | None = None) -> dict:
    """Everything the help shows for one invention (JSON-friendly)."""
    from . import local
    from .live import plan

    lv = plan(name, country)
    absent = local.absent(name, country) or ""
    how = "" if absent else GET.get(name, "")
    out = {
        "freqs": [{"freq": f, "what": w} for f, w in freqs(name, country)],
        "absent": absent,
        "get_input": local.command(how, lv.freq, plan(name).freq),
        "tip": local.tip(TIPS.get(name, ""), country),
        "input_kind": "SigMF IQ recording" if iq_input(name) else "text log",
        "tool": TOOL_OF.get(name, ""),
        "live": {
            "kind": lv.kind,
            "freq": lv.freq,
            "rate": lv.rate,
            "seconds": lv.seconds,
            "hint": lv.hint,
            "why": lv.why,
            "feed": lv.feed,
            "span": list(lv.span[:2]) if lv.span else None,
        },
        "radios": radios(name, country),
        "examples": examples(name, country),
    }
    if module is not None:
        out["options"] = [{"key": k, "default": d} for k, d in options(module)]
    return out


RADIO_ORDER = (
    "airspy",
    "hackrf",
    "rtlsdr",
    "bladerf",
    "airspyhf",
    "sdrplay",
)  # the example picks the first that can


def example_radio(name: str) -> str:
    """A radio spec that can run the invention live, for the examples."""
    from .live import radio_check

    for d in RADIO_ORDER:
        if radio_check(name, d) is None:
            return d
    if radio_check(name, "airspy", upconverter=120e6) is None:
        return "airspy --upconverter 120M"
    return "rtlsdr"


def radios(name: str, country: str | None = None) -> dict:
    """Per radio: None when it can run the invention live, else why not."""
    from .live import radio_check

    return {d: radio_check(name, d, country=country) for d in RADIO_ORDER}


def examples(name: str, country: str | None = None) -> list[str]:
    from .live import plan
    from .local import absent

    lv = plan(name, country)
    ex = [f"python3 -m sdrdsp invent demo {name}"]
    if iq_input(name):
        ex.append(f"python3 -m sdrdsp invent run {name} /srv/sdr/recordings/<name>.sigmf-meta -v")
    else:
        ex.append(f"python3 -m sdrdsp invent run {name} <log file> -v")
    if absent(name, country):
        return ex
    if lv.kind == "iq":
        freq = "" if lv.freq else f" --freq {_mhz(FREQS[name][0][0]) if FREQS.get(name) else '<f>'}"
        ex.append(f"python3 -m sdrdsp invent live {name} {example_radio(name)}{freq} -v")
    elif lv.kind == "lines":
        if lv.feed:
            ex.append(f"python3 -m sdrdsp invent live {name} {example_radio(name)} -v")
        tool = TOOL_OF.get(name)
        src = GET.get(name, "").split("  ")[0].split(" > ")[0]
        if tool and src.startswith(tool):
            ex.append(f"{src} | python3 -m sdrdsp invent live {name} - -v")
        elif not lv.feed:
            ex.append(f"python3 -m sdrdsp invent live {name} <growing log, - or station:NAME> -v")
    return ex


def _mhz(f: float) -> str:
    if f >= 1e6:
        return f"{f / 1e6:g}M"
    if f >= 1e3:
        return f"{f / 1e3:g}k"
    return f"{f:g}"


def fmt_hz(f: float) -> str:
    if f >= 1e9:
        return f"{f / 1e9:.6g} GHz"
    if f >= 1e6:
        return f"{f / 1e6:.6g} MHz"
    if f >= 1e3:
        return f"{f / 1e3:.6g} kHz"
    return f"{f:g} Hz"


def describe(name: str, module, country: str | None = None) -> str:
    """`invent show` as text a person reads."""
    meta = module.META
    g = guide(name, module, country)
    lines = [
        f"{meta['title']}  ({name})",
        f"  inventive {meta['inventiveness']}/5 · useful {meta['usefulness']}/5 · "
        f"difficulty {meta['difficulty']}/5",
        f"  {meta.get('summary', '')}",
        "",
        f"Hardware   {meta.get('hardware', '')}",
        f"Input      {meta.get('input', '')} ({g['input_kind']})",
    ]
    if g["absent"]:
        lines.append(f"Not there  {g['absent']}")
    if g["freqs"]:
        lines.append("Where      " + fmt_hz(g["freqs"][0]["freq"]) + ": " + g["freqs"][0]["what"])
        lines += [f"           {fmt_hz(f['freq'])}: {f['what']}" for f in g["freqs"][1:]]
    lv = g["live"]
    if g["absent"]:
        lines.append("Live       with --freq or --span only")
    elif lv["kind"] == "iq":
        at = fmt_hz(lv["freq"]) if lv["freq"] else "the --freq you give"
        lines.append(f"Live       radio IQ at {at}, {lv['rate']:g} S/s, {lv['seconds']:g} s blocks")
    elif lv["kind"] == "lines" and lv["feed"]:
        what = (
            f"a power sweep {fmt_hz(lv['span'][0])}-{fmt_hz(lv['span'][1])}"
            if lv["span"]
            else f"{lv['feed']} at {fmt_hz(lv['freq'])}"
        )
        lines.append(f"Live       from a radio through {what}, or text lines: {lv['hint']}")
    elif lv["kind"] == "lines":
        lines.append(f"Live       text lines: {lv['hint']}")
    else:
        lines.append(f"Live       no: {lv['why']}")
    for d, why in () if g["absent"] else g["radios"].items():
        lines.append(f"  {d:<8} " + ("yes" if why is None else f"no: {why}"))
    if g["get_input"]:
        lines.append(f"Get input  {g['get_input']}")
    if g["tool"]:
        have = shutil.which(g["tool"])
        lines.append(
            f"Needs      {g['tool']}: "
            + ("installed" if have else f"not found here ({TOOLS.get(g['tool'], '')})")
        )
    if g.get("options"):
        lines.append(
            "Options    "
            + ", ".join(f"{o['key']}={o['default']}" for o in g["options"])
            + "  (--set KEY=VALUE)"
        )
    if g["tip"]:
        lines.append(f"Tip        {g['tip']}")
    lines += ["", "Try:"] + [f"  {e}" for e in g["examples"]]
    refs = meta.get("references") or []
    if refs:
        lines += ["", "Read more:"] + [f"  {t}: {u}" for t, u in refs]
    doc = (module.__doc__ or "").strip()
    if doc:
        lines += ["", doc]
    return "\n".join(lines)


# -- checking an input before run -------------------------------------------


class InputError(ValueError):
    """The input cannot be analysed; the message says what to do."""


def check_input(name: str, path: str, country: str | None = None) -> tuple[dict, list[str]]:
    """What the input is, plus warnings; InputError when it cannot work at all."""
    p = Path(path)
    how = GET.get(name, "")
    get = f"\n  get one with: {how}" if how else ""
    if name == "fuzz":  # a target name, not a file
        from .fuzz import targets

        try:
            return {"kind": "target", "targets": len(targets(path))}, []
        except ValueError as exc:
            raise InputError(str(exc)) from None
    if not p.exists():
        raise InputError(f"{path}: no such file or folder{get}")
    if p.is_dir():
        if name == "refraction":
            return {"kind": "folder", "files": sum(1 for _ in p.iterdir())}, []
        raise InputError(f"{path} is a folder; give one file{get}")
    if p.stat().st_size == 0:
        raise InputError(f"{path} is empty: nothing recorded yet?{get}")
    warn: list[str] = []
    from .live import plan as _plan

    text_too = _plan(name).text and not path.endswith((IQ_SUFFIX, ".sigmf-data"))
    if iq_input(name) and not text_too:
        if not path.endswith(IQ_SUFFIX):
            if path.endswith(".sigmf-data"):
                raise InputError(f"give the .sigmf-meta file next to {p.name}, not the data file")
            raise InputError(f"{name} reads a SigMF recording ({IQ_SUFFIX}), not {p.name}{get}")
        try:
            meta = json.loads(p.read_text())
        except ValueError as exc:
            raise InputError(f"{p.name} is not valid SigMF metadata (JSON): {exc}") from None
        data = p.with_name(p.name[: -len(IQ_SUFFIX)] + ".sigmf-data")
        if not data.exists():
            raise InputError(f"{data.name} is missing next to {p.name}: copy both files")
        g = meta.get("global", {})
        caps = meta.get("captures") or [{}]
        rate = float(g.get("core:sample_rate") or 0)
        freq = float(caps[0].get("core:frequency") or 0)
        dtype = str(g.get("core:datatype", "cf32_le"))
        from ..sigmf_io import DATATYPES, lost

        if dtype not in DATATYPES:
            raise InputError(
                f"{p.name}: datatype {dtype} is not one sdrdsp reads ({', '.join(DATATYPES)})"
            )
        size = DATATYPES[dtype][0]
        seconds = data.stat().st_size / size / rate if rate else 0.0
        info = {"kind": "iq", "rate": rate, "freq": freq, "seconds": seconds, "datatype": dtype}
        if not rate:
            raise InputError(f"{p.name} has no core:sample_rate")
        from .live import plan

        lv = plan(name)
        if lv.rate and rate < lv.rate * 0.5:
            warn.append(
                f"sample rate {rate:g} S/s is low for {name} (it expects about {lv.rate:g} S/s)"
            )
        want = [f for f, _ in freqs(name, country)]
        if want and freq and lv.freq and not any(abs(freq - f) <= max(rate, 5e3) for f in want):
            warn.append(
                f"recorded at {fmt_hz(freq)}, but {name} listens at {fmt_hz(want[0])}"
                " (fine if you meant another transmitter)"
            )
        if seconds and lv.seconds and seconds < min(lv.seconds, 10):
            warn.append(
                f"only {seconds:.1f} s recorded; {name} works best with {lv.seconds:g} s or more"
            )
        if gaps := lost(g):
            times, much = gaps.get("overflows"), gaps.get("lost_s")
            said = [f"{times:g} overflow{'s' * (times != 1)}"] if times else []
            said += [f"about {much:g} s"] if much else []
            warn.append(
                f"samples are missing in this recording ({', '.join(said)}): "
                "what falls into a gap is not found"
            )
        return info, warn
    # Text logs.
    if path.endswith(IQ_SUFFIX):
        raise InputError(f"{name} reads a text log, not a recording{get}")
    try:
        with p.open("rb") as fh:
            head = fh.read(65536)
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc}") from None
    if b"\0" in head:
        raise InputError(f"{p.name} looks binary; {name} reads text lines{get}")
    lines = p.read_text(errors="replace").splitlines()
    info = {"kind": "text", "lines": len(lines)}
    from .live import plan

    suffix = plan(name).suffix
    if suffix == ".jsonl":
        bad = sum(1 for ln in lines[:200] if ln.strip() and not ln.lstrip().startswith("{"))
        if bad and bad == sum(1 for ln in lines[:200] if ln.strip()):
            warn.append(f"no JSON lines in {p.name}; {name} expects one JSON object per line{get}")
    return info, warn


def explain(name: str, exc: BaseException) -> str:
    """A failure from run() as something a person can act on."""
    how = GET.get(name, "")
    get = f"\n  input it needs: {how}" if how else ""
    if isinstance(exc, InputError):
        return str(exc)
    if isinstance(exc, FileNotFoundError):
        return f"a file is missing: {exc.filename or exc}{get}"
    if isinstance(exc, KeyError):
        return f"the input has no field {exc} that {name} needs: is it the right kind of log?{get}"
    if isinstance(exc, json.JSONDecodeError):
        return f"cannot read JSON at line {exc.lineno}: {exc.msg}{get}"
    if isinstance(exc, (IndexError, ZeroDivisionError)) or "empty" in str(exc).lower():
        return f"not enough data for {name} ({exc}): record longer, or check the input{get}"
    if isinstance(exc, ValueError):
        return f"{name} could not read the input: {exc}{get}"
    return f"{name} failed: {type(exc).__name__}: {exc}{get}"


def tool_hint(name: str) -> str | None:
    """When the decoder a text invention reads from is missing here, how to get it."""
    tool = TOOL_OF.get(name)
    if not tool or shutil.which(tool):
        return None
    return f"{tool} is not installed here: {TOOLS.get(tool, '')}"
