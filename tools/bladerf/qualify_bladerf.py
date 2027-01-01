#!/usr/bin/env python3
"""Standalone bladeRF Classic + XB-200 receive qualification. Run with --help."""

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import platform
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

REV = "de508425c909a3b0c8c12018244700fac508a4b4"
BASE = "https://github.com/fantuznet/SDR-revival"
SESSION_BYTES = 64 * 1024
DIAGNOSTIC_BYTES = 64 * 1024
RATE = 2_000_000
SECONDS = 4
OFFSET = 125_000
FILTERS = ("50", "144", "222", "custom", "bypass")
MODES = ("Disabled", "1 PPS", "10 MHz")
SMB = ("Disabled", "Output", "Input", "Unavailable")

# Typed libbladeRF API. Only RX0 is enabled. Each process owns one device handle.
C = r"""
#define _POSIX_C_SOURCE 200809L
#include <libbladeRF.h>
#include <stdio.h>
#include <time.h>
#include <string.h>
#include <strings.h>

#define RX BLADERF_CHANNEL_RX(0)
#define BLOCK 65536u
#define REQUIRE(ok,why) do { if (!(ok)) {fprintf(stderr,"%s\n",why); return 1;} } while(0)
#define CALL(op) do { int rc=(op); if(rc<0){fprintf(stderr,"%s: %s\n",#op,bladerf_strerror(rc));return 1;} } while(0)
static struct bladerf *d;
static bool active;
static int16_t buf[2*BLOCK];
static int16_t iq[2*8000000];
static int expected, filter_id, gain;
static void cleanup(void) {
    if (d) {
        if(active) (void)bladerf_enable_module(d,RX,false);
        bladerf_close(d);
    }
}
static double mono(void) {
    struct timespec ts;
    if(clock_gettime(CLOCK_MONOTONIC,&ts)) exit(2);
    return ts.tv_sec+1e-9*ts.tv_nsec;
}
static int clock_read(const char *label, bool attached) {
    bladerf_vctcxo_tamer_mode t=BLADERF_VCTCXO_TAMER_INVALID;
    bladerf_smb_mode s=BLADERF_SMB_MODE_INVALID;
    int tr=bladerf_get_vctcxo_tamer_mode(d,&t);
    int sr=bladerf_get_smb_mode(d,&s);
    printf("%s=%d,%d\n",label,sr<0?-1:(int)s,tr<0?-1:(int)t);
    REQUIRE(sr==0,"J62 read failed. Source unknown.");
    REQUIRE(s==BLADERF_SMB_MODE_DISABLED || (int)s==3,
            "J62 input, output or unknown. Stop with XB-200 fitted.");
    if(expected==-1) { REQUIRE(tr==0 && (int)t>=0 && (int)t<=2,"J71 unknown"); return 0; }
    REQUIRE(tr==0 && (int)t==expected,"J71 read failed or wrong tamer for this phase.");
    REQUIRE(!attached || (int)s==3,"J62 not reserved after XB-200 initialization.");
    return 0;
}
static int stream(const char *key, uint64_t center, unsigned rate, unsigned seconds,
                  const char *file) {
    bladerf_frequency actual;
    bladerf_sample_rate fs;
    bladerf_xb200_path path;
    bladerf_xb200_filter bank;
    bladerf_bandwidth bw;
    bladerf_gain g;
    CALL(bladerf_set_sample_rate(d,RX,rate,&fs));
    CALL(bladerf_get_sample_rate(d,RX,&fs));
    REQUIRE(fs==rate,"RX rate mismatch");
    CALL(bladerf_set_bandwidth(d,RX,1500000,&bw));
    CALL(bladerf_set_frequency(d,RX,center));
    CALL(bladerf_get_frequency(d,RX,&actual));
    REQUIRE(actual+10>=center && actual<=center+10,"RX tuning readback mismatch");
    CALL(bladerf_xb200_get_path(d,RX,&path));
    REQUIRE(path==(filter_id==4?BLADERF_XB200_BYPASS:BLADERF_XB200_MIX),"Wrong XB path");
    if(filter_id!=4) {
        CALL(bladerf_xb200_get_filterbank(d,RX,&bank));
        REQUIRE((int)bank==filter_id,"Wrong XB filter");
    }
    CALL(bladerf_set_gain_mode(d,RX,BLADERF_GAIN_MGC));
    CALL(bladerf_set_gain(d,RX,gain));
    CALL(bladerf_get_gain(d,RX,&g));
    printf("%s_setup=%" PRIu64 ",%u,%u,%d,%d\n",key,(uint64_t)actual,fs,bw,g,(int)path);
    CALL(bladerf_sync_config(d,BLADERF_RX_X1,BLADERF_FORMAT_SC16_Q11_META,
                             64,16384,16,3000));
    active=true;
    CALL(bladerf_enable_module(d,RX,true));
    uint64_t target=(uint64_t)rate*seconds, next=0, count=0;
    REQUIRE(!file || target<=8000000,"IQ capture too long");
    double start=mono();
    while(count<target) {
        unsigned n=target-count>BLOCK?BLOCK:(unsigned)(target-count);
        struct bladerf_metadata m={0};
        m.flags=BLADERF_META_FLAG_RX_NOW;
        CALL(bladerf_sync_rx(d,file?iq+2*count:buf,n,&m,3500));
        if(m.status || m.actual_count!=n || (count && m.timestamp!=next)) {
            fprintf(stderr,"%s discontinuity/overrun at %" PRIu64
                    " status=%u actual=%u requested=%u expected_ts=%" PRIu64
                    " got=%" PRIu64 "\n",key,count,m.status,m.actual_count,n,next,m.timestamp);
            return 1;
        }
        next=m.timestamp+n;
        count+=n;
    }
    double elapsed=mono()-start;
    CALL(bladerf_enable_module(d,RX,false));
    active=false;
    printf("%s_count=%" PRIu64 "\n%s_s=%.6f\n",key,count,key,elapsed);
    REQUIRE(elapsed>=seconds*.95 && elapsed<=seconds*1.15+5,"RX duration outside guard");
    if(file) {
        FILE *f=fopen(file,"wbx");
        REQUIRE(f,"Cannot create private IQ file");
        size_t written=fwrite(iq,4,count,f);
        REQUIRE(fclose(f)==0 && written==count,"IQ write failed");
    }
    return clock_read(key,true);
}
int main(int argc,char **argv) {
    if(argc!=7) return 2;
    setbuf(stdout,NULL);
    char selector[64];
    if(strlen(argv[1])!=32) return 2;
    snprintf(selector,sizeof selector,"*:serial=%s",argv[1]);
    expected=atoi(argv[2]);
    uint64_t carrier=strtoull(argv[3],NULL,10);
    filter_id=atoi(argv[4]);
    gain=atoi(argv[5]);
    unsigned seconds=(unsigned)atoi(argv[6]);
    if((seconds!=10 && seconds!=60)||filter_id<0||filter_id>4||
       carrier<1000000||carrier>3700000000ULL||(expected!=-1&&expected!=0&&expected!=2)) return 2;
    struct bladerf_version v;
    struct bladerf_devinfo info;
    bladerf_fpga_size size;
    bladerf_fpga_source src=BLADERF_FPGA_SOURCE_UNKNOWN;
    bladerf_version(&v);
    printf("lib=%u.%u.%u\n",v.major,v.minor,v.patch);
    CALL(bladerf_open(&d,selector));
    atexit(cleanup);
    CALL(bladerf_get_devinfo(d,&info));
    REQUIRE(strncasecmp(info.serial,argv[1],BLADERF_SERIAL_LENGTH)==0,"Serial mismatch");
    const char *board=bladerf_get_board_name(d);
    REQUIRE(board && !strcmp(board,"bladerf1"),"Only bladeRF Classic is supported");
    CALL(bladerf_get_fpga_size(d,&size));
    printf("size=%d\nbus=%u/%u\nspeed=%d\n",(int)size,info.usb_bus,info.usb_addr,
           (int)bladerf_device_speed(d));
    REQUIRE(size==BLADERF_FPGA_40KLE||size==BLADERF_FPGA_115KLE,"Unknown Classic size");
    CALL(bladerf_fw_version(d,&v));
    printf("fw=%u.%u.%u\n",v.major,v.minor,v.patch);
    REQUIRE(v.major||v.minor||v.patch,"Unknown FX3 version");
    int loaded=bladerf_is_fpga_configured(d);
    printf("loaded=%d\n",loaded);
    REQUIRE(loaded==1,"FPGA missing or unreadable");
    CALL(bladerf_fpga_version(d,&v));
    printf("fpga=%u.%u.%u\n",v.major,v.minor,v.patch);
    REQUIRE(v.major||v.minor||v.patch,"Unknown FPGA version");
    if(bladerf_get_fpga_source(d,&src)<0) src=BLADERF_FPGA_SOURCE_UNKNOWN;
    printf("origin=%d\n",(int)src);
    if(clock_read("initial",false)) return 1;
    REQUIRE(bladerf_device_speed(d)==BLADERF_DEVICE_SPEED_SUPER,"USB SuperSpeed required");
    if(expected==-1) return 0;
    /* Require the operator's literal XB command, once per handle. */
    char line[40];
    REQUIRE(fgets(line,sizeof line,stdin) && !strcmp(line,"xb 200 enable\n"),
            "XB-200 initialization not requested");
    CALL(bladerf_expansion_attach(d,BLADERF_XB_200));
    if(clock_read("attached",true)) return 1;
    if(filter_id!=4) CALL(bladerf_xb200_set_filterbank(d,RX,(bladerf_xb200_filter)filter_id));
    if(stream("usb",carrier,10000000,seconds,NULL)) return 1;
    if(stream("low",carrier-125000,2000000,4,"low.iq")) return 1;
    if(stream("high",carrier+125000,2000000,4,"high.iq")) return 1;
    puts("done=1");
    return 0;
}
"""


def check(ok, why):
    if not ok:
        raise ValueError(why)


def now():
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def selection(pair):
    try:
        s, t = map(int, pair.split(","))
    except (ValueError, AttributeError):
        return "Unknown"
    if s == 2:
        return "J62 input 38.4 MHz selected (unsafe with XB-200)"
    if s not in (0, 1, 3) or t not in (0, 1, 2):
        return "Unknown"
    return f"J62 {SMB[s]}, J71 {MODES[t]} " + ("selected" if t else "(onboard)")


def validate(log, cfg, phase):
    target = 0 if phase == "before" else 2
    check(log.get("size") in ("40", "115"), "Unknown Classic")
    check(log.get("speed") == "2", "SuperSpeed missing")
    check(log.get("loaded") == "1", "FPGA not configured")
    for key in ["fw", "fpga", "lib"]:
        v = log.get(key, "")
        check(re.fullmatch(r"\d+\.\d+\.\d+", v) and v != "0.0.0", f"Unknown {key}")
    check(log.get("initial") in (f"0,{target}", f"3,{target}"), "Unexpected initial clock")
    for key in ("attached", "usb", "low", "high"):
        check(log.get(key) == f"3,{target}", f"Clock changed or unknown at {key}")
    for key, delta in (("usb", 0), ("low", -OFFSET), ("high", OFFSET)):
        center, fs, bw, _gain, path = map(int, log[key + "_setup"].split(","))
        rate, seconds = (10_000_000, cfg["seconds"]) if not delta else (RATE, SECONDS)
        check(abs(center - cfg["hz"] - delta) <= 10 and fs == rate, "Wrong center/rate")
        check(path == int(cfg["filter"] != "bypass") and bw >= 500000, "Wrong path/bandwidth")
        check(int(log[key + "_count"]) == rate * seconds, "Short RX stream")
        elapsed = float(log[key + "_s"])
        check(0.95 * seconds <= elapsed <= 1.15 * seconds + 5, "RX timing outside guard")
    check(log.get("done") == "1", "Incomplete RX run")


def peak(iq, center, hz):
    """One second, 1 Hz bins. Signed I+jQ, local search, log-parabolic peak."""
    check(iq.shape == (RATE, 2), "Short IQ window")
    check(not np.any((iq <= -2048) | (iq >= 2047)), "Clipped or invalid SC16 Q11")
    x = iq[:, 0].astype(np.float32) + 1j * iq[:, 1]
    x -= x.mean()
    x *= np.hanning(RATE).astype(np.float32)
    spec = np.abs(np.fft.fft(x))
    # Search only a signed +/-5 kHz neighborhood of the expected off-DC tone.
    bins = np.arange(hz - center - 5000, hz - center + 5001)
    band = spec[bins].astype(float)
    p = int(band.argmax())
    check(6 <= p < len(band) - 6 and band[p] > 0, "Missing tone or search-edge peak")
    snr = 20 * math.log10(band[p] / max(1e-12, float(np.median(band))))
    other = np.max(np.r_[band[: p - 4], band[p + 5 :]])
    check(snr >= 25, "Weak tone (<25 dB above median bin)")
    check(other <= band[p] * 10 ** (-12 / 20), "Ambiguous or modulated carrier")
    a, b, c = np.log(np.maximum(band[p - 1 : p + 2], 1e-12))
    check(a - 2 * b + c < 0, "Flat peak")
    frac = float(0.5 * (a - c) / (a - 2 * b + c))
    return float(center + bins[p] - hz + frac), snr


def measure(folder, log, cfg):
    errors, levels = [], []
    for key in ("low", "high"):
        path = folder / (key + ".iq")
        check(path.stat().st_size == RATE * SECONDS * 4, "Wrong IQ byte count")
        center = int(log[key + "_setup"].split(",")[0])
        with path.open("rb") as f:
            f.seek(RATE * 4)  # discard the first second after retuning
            for _ in range(SECONDS - 1):
                e, snr = peak(
                    np.fromfile(f, dtype=np.int16, count=2 * RATE).reshape(-1, 2), center, cfg["hz"]
                )
                errors.append(e)
                levels.append(snr)
    mid = float(np.median(errors))
    span = max(errors) - min(errors)
    check(span <= 3, f"Carrier spread {span:.2f} Hz exceeds 3 Hz across retunes")
    return dict(
        errors=errors,
        hz=mid,
        ppm=mid * 1e6 / cfg["hz"],
        span=span,
        guard=cfg["uncertainty"] + 2 + max(abs(e - mid) for e in errors),
        snr=min(levels),
    )


def check_config(cfg):
    hz = cfg["hz"]
    ranges = {
        "50": (50, 54),
        "144": (144, 148),
        "222": (222, 225),
        "custom": (1, 299),
        "bypass": (301, 3700),
    }
    lo, hi = ranges[cfg["filter"]]
    check(type(hz) is int and lo * 1e6 <= hz <= hi * 1e6, f"Choose {lo}–{hi} MHz for this path")
    check(
        type(cfg["seconds"]) is int
        and type(cfg["gain"]) is int
        and cfg["seconds"] in (10, 60)
        and 5 <= cfg["gain"] <= 60,
        "Invalid duration/gain",
    )
    check(0 < cfg["limit"] <= 10 and 0 <= cfg["uncertainty"] <= 5000, "Invalid tolerance")
    check(
        cfg["source"].isprintable() and 2 <= len(cfg["source"]) <= 150 and cfg["source"].strip(),
        "Give a short carrier identification",
    )


def manual(cfg, phase):
    print(f"""
{phase.upper()}  |  {cfg["hz"]} Hz  |  {cfg["filter"]}  |  {cfg["source"]}
Before powering up, confirm the following
  * Classic x40/x115 stacked with XB-200. J62 physically OPEN throughout.
    RXANT J12 to antenna, J3 RXIF to lower RX J53, TX sockets unused.
    For custom, J9 to J8 via jumper or suitable filter. USB 3 direct.
  * Before mating J71, scope a dedicated buffered 1.8 V logic branch at
    the receiver end under equivalent load. Correctly terminate the Bodnar
    side. Never apply raw GPSDO, 3.3 V or a pad alone. Include transients
    and measurement error. If unsure, STOP. Wire only with power off,
    pin 2 ground, pin 1 signal. Check pin mark, clearance and no backfeed.
  * Same conditioned 10 MHz square wave present in BOTH runs. Confirm
    GPS fix, GPS lock, PLL lock, output enabled and stable, no holdover.
    Inspect sdrbox gpsdo status separately. No other SDR clients or TX.
  * Warm stable board, no ppm correction, same independent unmodulated
    RF reference and cabling. No shared GPSDO harmonic or local spur.
    Tamer must already be {"Disabled" if phase == "before" else "10 MHz and settled"}.
""")
    check(sys.stdin.isatty(), "Live mode requires a terminal")
    check(
        input("Type J62 OPEN to confirm ALL checks above > ").strip() == "J62 OPEN",
        "Manual safety checks not confirmed",
    )
    lo, hi = map(float, input("Scoped minimum and maximum volts including margins > ").split())
    check(0 <= lo < hi <= 1.8, "J71 voltage outside 0 to 1.8 V. STOP")
    notes = input("Bodnar model, output, drive, buffer, termination and scope > ").strip()
    check(notes.isprintable() and 5 <= len(notes) <= 200, "Missing scope/GPSDO record")
    check(
        input("Confirm valid 1.8 V logic, 10 MHz and GPS + PLL lock. Type LOCKED > ") == "LOCKED",
        "Reference unconfirmed",
    )
    cmd = input("To initialize XB-200 and reserve its driver, type xb 200 enable > ")
    check(cmd == "xb 200 enable", "No manual expansion request")
    return {"min": lo, "max": hi, "setup": notes, "at": now()}, cmd


def parse(raw):
    log = {}
    for line in raw.splitlines():
        k, sep, v = line.partition("=")
        check(sep and k and k not in log, "Malformed or duplicate device response")
        log[k] = v
    return log


def helper(args, *, input_text, cwd, env, timeout):
    """Share one deadline and byte budget across the child and both output pipes."""
    deadline = time.monotonic() + timeout
    remaining = DIAGNOSTIC_BYTES
    # A small regular file avoids blocking on stdin while the child writes diagnostics.
    with tempfile.TemporaryFile(dir=cwd) as src, selectors.DefaultSelector() as poll:
        src.write(input_text.encode())
        src.seek(0)
        with subprocess.Popen(
            args,
            stdin=src,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            cwd=cwd,
            env=env,
        ) as proc:
            try:
                out, err = bytearray(), bytearray()
                poll.register(proc.stdout, selectors.EVENT_READ, out)
                poll.register(proc.stderr, selectors.EVENT_READ, err)
                while poll.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0 or not (events := poll.select(left)):
                        raise subprocess.TimeoutExpired(args, timeout)
                    for key, _ in events:
                        chunk = os.read(key.fd, min(8192, remaining + 1))
                        if not chunk:
                            poll.unregister(key.fd)
                            continue
                        remaining -= len(chunk)
                        check(remaining >= 0, "Helper output exceeds 64 KiB")
                        key.data.extend(chunk)
                status = proc.wait(timeout=max(0, deadline - time.monotonic()))
                return subprocess.CompletedProcess(
                    args, status, out.decode(), err.decode(errors="replace")
                )
            except BaseException:
                # The compiler may have started an assembler or linker.
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                raise


def capture(exe, folder, cfg, phase, serial, cmd, record, env):
    mode = {"before": "0", "after": "2", "inspect": "-1"}[phase]
    if phase == "inspect":
        cfg = dict(hz=145000000, filter="144", gain=30, seconds=10)  # unused, no RX
    args = [
        str(exe),
        serial,
        mode,
        str(cfg["hz"]),
        str(FILTERS.index(cfg["filter"])),
        str(cfg["gain"]),
        str(cfg["seconds"]),
    ]
    try:
        proc = helper(
            args,
            input_text=cmd + "\n",
            timeout=2 * cfg["seconds"] + 90,
            cwd=folder,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Device timeout. Stop, inspect USB and restart the phase") from exc
    record["log"] = log = parse(proc.stdout)
    check(
        proc.returncode == 0,
        proc.stderr.strip()[-550:].replace(serial, "[redacted]")
        or f"Capture failed with exit {proc.returncode}",
    )
    if phase == "inspect":
        return
    validate(log, cfg, phase)
    record["stream_ok"] = True
    record["measure"] = measure(folder, log, cfg)


def live(cfg, phase, serial, record):
    if phase == "inspect":
        check(sys.stdin.isatty(), "Live mode requires a terminal")
        print("Idle Classic only. Keep J62 unplugged. Leave J71 disconnected unless already")
        print("safely conditioned and scoped under load at 0 to 1.8 V. No TX or other clients.")
        check(input("Confirm these checks by typing J62 OPEN > ") == "J62 OPEN", "Stopped")
        cmd = ""
    else:
        safety, cmd = manual(cfg, phase)
        record["manual"] = safety
    with tempfile.TemporaryDirectory(prefix="brf-") as td:
        folder = Path(td).resolve()
        # Keep libbladeRF's configuration search away from station settings.
        (folder / "bladeRF.conf").write_text("# RX qualification only\n")
        env = dict(
            HOME=str(folder),
            BLADERF_SEARCH_DIR=str(folder),
            LC_ALL="C",
            PATH="/usr/bin:/bin",
            TMPDIR=str(folder),
        )
        exe = folder / "read_rx"
        proc = helper(
            [
                "/usr/bin/cc",
                "-std=c11",
                "-O2",
                "-Wall",
                "-x",
                "c",
                "-",
                "-o",
                str(exe),
                "-lbladeRF",
            ],
            input_text=C,
            cwd=folder,
            env=env,
            timeout=45,
        )
        check(proc.returncode == 0, "Compiler or libbladeRF-dev error. " + proc.stderr[-400:])
        print("Starting bounded RX check. Keep the radio and GPSDO stable.", flush=True)
        capture(exe, folder, cfg, phase, serial, cmd, record, env)
        if phase == "inspect":
            return
        check(
            input("GPS and PLL remained locked and RF source unchanged? Type YES > ") == "YES",
            "GPSDO or RF stability not confirmed",
        )
        safety["end"] = now()


def compare(before, after, cfg):
    for r in (before, after):
        check(r.get("ok") and r.get("manual", {}).get("end"), "Incomplete phase")
    for k in ("fw", "fpga", "size", "lib", "usb_setup", "low_setup", "high_setup"):
        check(before["log"][k] == after["log"][k], f"Hardware or settings changed ({k})")
    a, b = before["measure"], after["measure"]
    improvement = abs(a["hz"]) - abs(b["hz"])
    limit = cfg["hz"] * cfg["limit"] * 1e-6
    if abs(b["hz"]) - b["guard"] > limit:
        result = "OUTSIDE TARGET"
    elif abs(b["hz"]) + b["guard"] > limit:
        result = "INCONCLUSIVE — guard overlaps target"
    elif improvement <= a["guard"] + b["guard"]:
        result = "INCONCLUSIVE — after within target, no resolved improvement"
    else:
        result = "MEASURED IMPROVEMENT — after within target"
    return result, improvement, limit


def clean(x):
    return re.sub(r"[\x00-\x1f|<>*_\x60\\\[\]]", " ", str(x))[:550]


def markdown(data):
    cfg = data.get("config")
    demo = data["kind"] == "simulation"
    b, a = data.get("before", {}), data.get("after", {})
    lines = ["# bladeRF Classic + XB-200 receive qualification", ""]
    add = lines.append
    if "inspect" in data:
        rec = data["inspect"]
        log = rec.get("log", {})
        speed = {"2": "SuperSpeed", "1": "High Speed"}.get(log.get("speed"), "Unknown")
        add(
            "**Inventory only** · "
            + ("Completed" if rec.get("ok") else clean(rec.get("error", "Pending")))
            + "\n"
        )
        add(f"{rec['start']} · {data['id']} · {clean(data['host'])}\n")
        add("| Item | Reading |\n|---|---|")
        for label, key in [
            ("Classic FPGA size (KLE)", "size"),
            ("libbladeRF", "lib"),
            ("FX3 firmware", "fw"),
            ("FPGA configured (1 = yes)", "loaded"),
            ("FPGA version", "fpga"),
            ("USB bus/device", "bus"),
        ]:
            add(f"| {label} | {clean(log.get(key, 'Unknown'))} |")
        add(f"| USB link | {speed} |")
        add(f"| Selection | {selection(log.get('initial'))} |\n")
        add(
            "No RX stream or carrier comparison. Signal presence and discipline remain unverified. "
            "Leave J62 disconnected with XB-200 fitted.\n"
        )
        add(f"[Issue #11]({BASE}/issues/11) · [Cabling]({BASE}/blob/{REV}/docs/bladerf.md)\n")
        return "\n".join(lines)
    if demo:
        add("> **SIMULATION ONLY** · Synthetic responses and IQ. No hardware was tested.\n")
    verdict = "PENDING — both valid phases required"
    delta = ""
    if b.get("ok") and a.get("ok"):
        try:
            verdict, imp, bound = compare(b, a, cfg)
            delta = (
                f"Absolute error reduction **{imp:+.3f} Hz**. "
                f"After-run limit ±{bound:.3f} Hz. "
                f"Signed change {a['measure']['hz'] - b['measure']['hz']:+.3f} Hz."
            )
        except ValueError as exc:
            verdict = "INCONCLUSIVE — " + str(exc)
    elif any(r.get("error") for r in (b, a)):
        verdict = "STOP — incomplete or invalid measurement"
    add(f"**{'Simulated outcome' if demo else 'Carrier result'}** · {verdict}\n")
    if delta:
        add(delta + "\n")
    add(
        "**Receiver lock remains unverified.** Classic reports selection only. "
        "A repeatable reduction against an independent carrier supports frequency discipline "
        "during the observation. It cannot establish continuous tracking or prove causation.\n"
    )
    add(
        f"[Issue #11]({BASE}/issues/11) · [PR #230]({BASE}/pull/230) · "
        f"[Kit baseline {REV[:10]}]({BASE}/tree/{REV})\n"
    )
    if cfg:
        add(
            f"Device fingerprint {data['id']} · {clean(data['host'])} · "
            f"{cfg['seconds']} s {'quick screen' if cfg['seconds'] == 10 else 'stream test'} per phase\n"
        )
        add(
            f"**Independent carrier** · {clean(cfg['source'])}, {cfg['hz']:,} Hz, "
            f"supplied uncertainty ±{cfg['uncertainty']} Hz. Filter/path {cfg['filter']}, "
            f"requested gain {cfg['gain']} dB. Engineering target ±{cfg['limit']} ppm.\n"
        )
    add("## Observations\n")
    add("| Evidence | Before | After |")
    add("|---|---|---|")

    def row(label, fn):
        out = []
        for r in (b, a):
            try:
                out.append(clean(fn(r, r.get("log", {}))))
            except (KeyError, ValueError, TypeError, IndexError, ZeroDivisionError):
                out.append("—")
        add(f"| {label} | {out[0]} | {out[1]} |")

    row("Run", lambda r, log: "Complete" if r.get("ok") else r.get("error", "Pending"))
    row("Start UTC", lambda r, log: r["start"])
    row("End confirmation UTC", lambda r, log: r["manual"]["end"])
    row("Classic / libbladeRF", lambda r, log: f"x{log['size']} / {log['lib']}")
    row("FX3 firmware", lambda r, log: log["fw"])
    row(
        "FPGA configured / version",
        lambda r, log: (
            {"0": "No", "1": "Yes"}.get(log["loaded"], "Unknown")
            + " / "
            + log.get("fpga", "unknown")
        ),
    )
    row(
        "FPGA load source",
        lambda r, log: {"0": "Unknown", "1": "SPI flash", "2": "USB host"}[log["origin"]],
    )
    row(
        "USB speed · bus/device",
        lambda r, log: (
            {"2": "SuperSpeed", "1": "High Speed", "0": "Unknown"}[log["speed"]]
            + " · "
            + log["bus"]
        ),
    )
    row("Selection at open", lambda r, log: selection(log["initial"]))
    row("After manual XB enable", lambda r, log: selection(log["attached"]))
    for k in ("usb", "low", "high"):
        row(f"Selection after {k} capture", lambda r, log, k=k: selection(log[k]))
    row("USB test samples", lambda r, log: f"{int(log['usb_count']):,}")
    row("USB elapsed", lambda r, log: log["usb_s"] + " s")
    row(
        "Delivered complex payload",
        lambda r, log: (
            f"{int(log['usb_count']) / float(log['usb_s']) / 1e6:.3f} MS/s · {int(log['usb_count']) * 4 / float(log['usb_s']) / 1e6:.2f} MB/s"
        ),
    )
    row(
        "Continuity and counts",
        lambda r, log: "PASS · no gaps or overruns" if r.get("stream_ok") else "Not validated",
    )
    for k in ("usb", "low", "high"):
        row(
            k.upper() + " · center Hz / S/s / BW Hz / dB / path",
            lambda r, log, k=k: " / ".join(
                [
                    *log[k + "_setup"].split(",")[:4],
                    "Mixer" if log[k + "_setup"].endswith(",1") else "Bypass",
                ]
            ),
        )
    row("Operator · J62 open, wiring checked", lambda r, log: "Yes" if r["manual"] else "Unknown")
    row("Bodnar output and conditioning", lambda r, log: r["manual"]["setup"])
    row("J71 scoped min / max", lambda r, log: f"{r['manual']['min']} / {r['manual']['max']} V")
    row(
        "Operator · GPS + PLL, 10 MHz",
        lambda r, log: "Confirmed through end" if r["manual"]["end"] else "Unknown",
    )
    row(
        "Six signed errors (Hz)",
        lambda r, log: ", ".join(f"{n:+.3f}" for n in r["measure"]["errors"]),
    )
    row("Median RF estimate", lambda r, log: f"{cfg['hz'] + r['measure']['hz']:.3f} Hz")
    row(
        "Median signed error",
        lambda r, log: f"{r['measure']['hz']:+.3f} Hz · {r['measure']['ppm']:+.6f} ppm",
    )
    row(
        "Peak-to-peak spread / guard",
        lambda r, log: f"{r['measure']['span']:.3f} / {r['measure']['guard']:.3f} Hz",
    )
    row("Minimum peak above median bin", lambda r, log: f"{r['measure']['snr']:.1f} dB")
    add("\n## Interpretation and remaining evidence\n")
    add(
        "The 10 MS/s test counts SC16 Q11 payload only. The two 2 MS/s retunes place the carrier "
        "on opposite sides of DC. Each contributes three one-second Hann FFT estimates after settling. "
        "Error equals indicated RF minus nominal RF. Positive means the carrier appears high. "
        "The decision guard adds source uncertainty, 2 Hz for readback and estimator resolution, "
        "and the largest deviation from the median. This is a screening rule, not a calibrated uncertainty budget.\n"
    )
    add(
        "Keep J62 open with the XB-200 fitted. J71 pin 1 requires conditioned 1.8 V logic, pin 2 ground. "
        "Manually verify 0–1.8 V under load including all excursions before connecting. "
        "GPSDO indicators, scope values and source independence are operator observations.\n"
    )
    add("- [ ] Confirm installation checks, reboot and direct USB 3 connection.")
    add(
        "- [ ] Record the installed bitstream identity separately. Version and load source cannot prove image provenance."
    )
    add(
        "- [ ] Record the separate project device check and OpenWebRX+ observations on 2 m, 70 cm and 6 m."
    )
    add(
        "- [ ] Review and redact doctor output before attaching manually to #11. No TX is covered or authorized."
    )
    add(
        f"\n[Cabling]({BASE}/blob/{REV}/docs/bladerf.md) · [Device check]({BASE}/blob/{REV}/scripts/02-check-devices.sh) · [Clock interpretation]({BASE}/blob/{REV}/docs/clock-reference.md)\n"
    )
    return "\n".join(lines)


def simulate():
    """Generate native int16 IQ with deterministic noise and known frequency errors."""
    cfg = dict(
        hz=145000000,
        filter="144",
        source="Synthetic independent CW",
        limit=0.1,
        uncertainty=0.25,
        seconds=60,
        gain=30,
    )
    data = dict(kind="simulation", config=cfg, id="DEMO", host="simulator")
    rng = np.random.default_rng(230)
    for phase, t, error in (("before", 0, -91.4), ("after", 2, -1.25)):
        log = dict(
            size="115",
            speed="2",
            bus="1/3",
            loaded="1",
            origin="2",
            fw="2.4.0",
            fpga="0.15.3",
            lib="2.6.0",
            initial=f"0,{t}",
            attached=f"3,{t}",
            done="1",
        )
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            for key, offset in (("usb", 0), ("low", -OFFSET), ("high", OFFSET)):
                rate, secs = (RATE, SECONDS) if offset else (10_000_000, 60)
                center = cfg["hz"] + offset
                log[key] = f"3,{t}"
                log[key + "_count"] = str(rate * secs)
                log[key + "_s"] = str(secs + 0.01)
                log[key + "_setup"] = f"{center},{rate},1500000,30,1"
                if offset:
                    with (folder / (key + ".iq")).open("wb") as f:
                        for j in range(SECONDS):
                            freq = error - offset + (j - 2) * 0.08
                            x = np.exp((2j * np.pi * freq / RATE) * np.arange(RATE))
                            signal = 420 * x.view(np.float64).reshape(-1, 2)
                            np.rint(signal + rng.normal(0, 16, signal.shape)).astype(
                                np.int16
                            ).tofile(f)
            validate(log, cfg, phase)
            result = measure(folder, log, cfg)
            check(abs(result["hz"] - error) < 0.05, "Synthetic frequency check failed")
        data[phase] = dict(
            log=log,
            start="Simulated",
            ok=True,
            stream_ok=True,
            measure=result,
            manual=dict(end="Simulated", min=0.04, max=1.76, setup="Example only"),
        )
    return data


def save(path, data):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        try:
            f.write(data)
            f.flush()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def read_session(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        check(stat.S_ISREG(os.fstat(src.fileno()).st_mode), "Expected a regular session file")
        raw = src.read(SESSION_BYTES + 1)
    check(len(raw) <= SESSION_BYTES, "Session exceeds 64 KiB")
    return json.loads(raw)


def run():
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="demo and template never open a device."
    )
    cmds = parser.add_subparsers(dest="mode", required=True)
    for mode in ["demo", "template", "inspect", "before", "after"]:
        p = cmds.add_parser(mode)
        p.add_argument(
            "--out", type=Path, required=True, help="New run directory, reused only for after"
        )
        if mode in ("inspect", "before", "after"):
            p.add_argument("--serial", required=True, help="Full 32-hex-digit Classic serial")
        if mode == "before":
            p.add_argument(
                "--carrier-hz", type=int, required=True, help="Known, independent, unmodulated RF"
            )
            p.add_argument(
                "--source", required=True, help="Short independent carrier identification"
            )
            p.add_argument(
                "--uncertainty-hz", type=float, required=True, help="Bound including drift"
            )
            p.add_argument("--filter", choices=FILTERS, required=True)
            p.add_argument("--limit-ppm", default=0.10, type=float)
            p.add_argument("--gain", default=30, type=int, help="RX gain in dB, 5 to 60")
            p.add_argument("--quick", action="store_true", help="10 s USB screen instead of 60 s")
    args = parser.parse_args()
    mode, folder = args.mode, args.out
    os.umask(0o077)
    check(not folder.is_symlink(), "Choose a real directory")
    path, report = folder / "session.json", folder / "report.md"
    if mode in ("demo", "template"):
        folder.mkdir(mode=0o700)
        data = simulate() if mode == "demo" else dict(kind="template")
        save(report, markdown(data))
        print(report)
        return 0
    serial = args.serial.lower()
    check(re.fullmatch("[0-9a-f]{32}", serial), "Full board serial required")
    ident = hashlib.sha256(serial.encode()).hexdigest()[:16]
    host = f"{platform.system()} {platform.release()} {platform.machine()}"
    if mode == "inspect":
        folder.mkdir(mode=0o700)
        cfg = None
        data = dict(kind="inventory", id=ident, host=host, rev=REV)
    elif mode == "before":
        cfg = dict(
            hz=args.carrier_hz,
            filter=args.filter,
            gain=args.gain,
            limit=args.limit_ppm,
            uncertainty=args.uncertainty_hz,
            source=args.source,
            seconds=10 if args.quick else 60,
        )
        check_config(cfg)
        folder.mkdir(mode=0o700)
        data = dict(kind="live", config=cfg, id=ident, host=host, rev=REV)
    else:
        check(path.is_file() and not path.is_symlink(), "Missing live session")
        data = read_session(path)
        check(
            data["kind"] == "live"
            and data["rev"] == REV
            and data["id"] == ident
            and data["host"] == host
            and data["before"]["ok"],
            "Need matching successful live baseline",
        )
        check(not data.get("after", {}).get("ok"), "Already complete. Use a new directory")
        cfg = data["config"]
        check_config(cfg)
        validate(data["before"]["log"], cfg, "before")
    r = data[mode] = dict(ok=False, start=now())
    save(path, json.dumps(data, indent=2))
    save(report, markdown(data))
    try:
        live(cfg, mode, serial, r)
        r["ok"] = True
        if mode == "inspect":
            print(selection(r["log"]["initial"]), "· signal and lock unverified")
            return 0
        if mode == "after":
            outcome = compare(data["before"], r, cfg)[0]
            print(outcome)
            return 0 if outcome.startswith("MEASURED") else 3
        print("Baseline complete. No clock settings changed by the script.")
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        r["ok"] = False
        r["error"] = clean(str(exc).replace(serial, "[redacted]") or "Interrupted")
        print("STOP", r["error"], file=sys.stderr)
        return 2
    finally:
        save(path, json.dumps(data, indent=2, allow_nan=False))
        save(report, markdown(data))
        print(report)


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"STOP {exc}")
