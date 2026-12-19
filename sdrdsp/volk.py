"""Keep GNU Radio's VOLK profiled for the CPU it is running on.

VOLK (Vector-Optimized Library of Kernels) holds a generic, SSE, AVX, AVX2,
AVX-512 and NEON version of every vector kernel GNU Radio's blocks call, and
picks one at run time. Without a profile it guesses; `volk_profile` times
them all on this CPU and writes the winners to a volk_config file.

A live USB stick or a disk moved between PCs meets a different CPU, so
profiles are kept per CPU fingerprint:

    /var/lib/sdrdsp/volk/<fingerprint>/volk/volk_config
    /var/lib/sdrdsp/volk/current -> <fingerprint>     (this boot's CPU)

sdrdsp-volk.service runs `sdrdsp volk profile --if-needed --link` at every
boot at idle priority (a few seconds on a PC, a few minutes on a Pi 3), so
nothing waits for it. sdrdsp itself sets $VOLK_CONFIGPATH to this CPU's
profile before GNU Radio loads; shells and GNU Radio Companion get
VOLK_CONFIGPATH=/var/lib/sdrdsp/volk/current from /etc/profile.d and
environment.d. A $VOLK_CONFIGPATH you set yourself always wins. Without a
profile VOLK keeps its own defaults: nothing breaks, it is only slower.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import procio

SYSTEM_DIR = Path("/var/lib/sdrdsp/volk")
# volk_profile's -i: VOLK's default (~1000) takes minutes on a PC and most of
# an hour on a Pi 3; 200 picks the same winners for the kernels GNU Radio's
# receive chains use and takes ~20 s on a PC, a few minutes on a Pi 3.
DEFAULT_ITERATIONS = 200
LIB_GLOBS = (
    "/usr/lib/*/libvolk.so.*",
    "/usr/lib/libvolk.so.*",
    "/usr/local/lib/libvolk.so.*",
    "/usr/local/lib/*/libvolk.so.*",
)


def library_version(globs=LIB_GLOBS) -> str | None:
    """libvolk's version from its file name (no process started): "3.1.2"."""
    best = None
    for pattern in globs:
        for path in glob.glob(pattern):
            ver = path.rsplit(".so.", 1)[-1]
            if ver and (best is None or len(ver) > len(best)):
                best = ver
    return best


def fingerprint(cpuinfo: str | None = None, lib: str | None = None) -> str:
    """Same CPU model, same flags and same VOLK version give the same profile."""
    from .hostcaps import _read, parse_cpuinfo

    text = _read(Path("/proc/cpuinfo")) if cpuinfo is None else cpuinfo
    info = parse_cpuinfo(text)
    lib = library_version() if lib is None else lib
    key = "|".join(
        [
            platform.machine(),
            info["model"],
            ",".join(sorted(info["parts"])),
            " ".join(sorted(info["flags"])),
            lib or "",
        ]
    )
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def user_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "sdrdsp" / "volk"


def state_dirs() -> list[Path]:
    env = os.environ.get("SDRDSP_VOLK_DIR", "").strip()
    if env:
        return [Path(env)]
    return [SYSTEM_DIR, user_dir()]


def config_file(base: Path) -> Path:
    """VOLK reads $VOLK_CONFIGPATH/volk/volk_config."""
    return base / "volk" / "volk_config"


def find_profile(fp: str | None = None) -> Path | None:
    """The VOLK_CONFIGPATH holding this CPU's profile, if one exists."""
    fp = fp or fingerprint()
    for d in state_dirs():
        if config_file(d / fp).is_file():
            return d / fp
    return None


def apply_env(environ: dict | None = None) -> str | None:
    """Point VOLK at this CPU's profile before GNU Radio loads.

    Leaves a VOLK_CONFIGPATH the user set alone; replaces the generic
    `current` link (set for shells) with the exact profile when there is one.
    Returns the path used, or None. Never raises: it runs for every command.
    """
    env = os.environ if environ is None else environ
    try:
        have = env.get("VOLK_CONFIGPATH", "")
        if have and Path(have).name != "current":
            return have
        found = find_profile()
        if found is not None:
            env["VOLK_CONFIGPATH"] = str(found)
            return str(found)
    except Exception:  # pragma: no cover - only a broken /proc gets here
        return None
    return have or None


def _run(argv, timeout=10) -> str:
    try:
        return procio.run_bounded(argv, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def status() -> dict:
    tool = shutil.which("volk_profile")
    info_tool = shutil.which("volk-config-info")
    fp = fingerprint()
    st: dict = {
        "installed": bool(tool or info_tool or library_version()),
        "profile_tool": bool(tool),
        "version": library_version(),
        "fingerprint": fp,
    }
    if info_tool:
        st["machine"] = _run([info_tool, "--machine"])
    found = find_profile(fp)
    st["profiled"] = found is not None
    if found is not None:
        st["config"] = str(config_file(found))
        try:
            st["info"] = json.loads((found / "info.json").read_text())
        except (OSError, ValueError):
            st["info"] = {}
    cur = state_dirs()[0] / "current"
    st["current_link_ok"] = cur.is_symlink() and os.readlink(cur) == fp
    return st


def writable_dir() -> Path:
    for d in state_dirs():
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        if os.access(d, os.W_OK):
            return d
    raise PermissionError(f"no writable VOLK profile folder ({', '.join(map(str, state_dirs()))})")


def link_current(base: Path, fp: str) -> None:
    """base/current -> fp, replaced atomically."""
    link = base / "current"
    tmp = base / f".current.{os.getpid()}"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(fp)
    os.replace(tmp, link)


def profile(
    iterations: int = DEFAULT_ITERATIONS,
    if_needed: bool = False,
    link: bool = False,
    runner=None,
    log=lambda m: print(m, file=sys.stderr, flush=True),
) -> Path | None:
    """Run volk_profile for this CPU into its own folder. Returns the VOLK_CONFIGPATH."""
    fp = fingerprint()
    found = find_profile(fp)
    if if_needed and found is not None:
        log(f"VOLK already profiled for this CPU ({config_file(found)})")
        if link:
            try:
                link_current(found.parent, fp)
            except OSError as e:
                log(f"could not update {found.parent / 'current'}: {e}")
        return found
    tool = shutil.which("volk_profile")
    if tool is None:
        log("volk_profile not found (apt install libvolk-bin); VOLK keeps its defaults")
        return None
    base = writable_dir()
    final = base / fp
    work = Path(tempfile.mkdtemp(prefix=f".{fp}.", dir=base))
    t0 = time.monotonic()
    log(f"Profiling VOLK for this CPU ({iterations} iterations per kernel)...")
    # No deadline: a profile legitimately takes minutes. Only stderr's last
    # line is shown on failure. Keep its tail while draining all output.
    # Success requires both a zero exit code and a written volk_config.
    r = (runner or procio.run_bounded)(
        [tool, "-i", str(iterations), "-p", str(work / "volk")],
        timeout=None,
        stdout_limit=None,
        truncate=True,
    )
    if r.returncode != 0 or not config_file(work).is_file():
        shutil.rmtree(work, ignore_errors=True)
        tail = ((r.stderr or "").strip().splitlines() or [f"exit code {r.returncode}"])[-1]
        raise RuntimeError(f"volk_profile failed: {tail}")
    from .hostcaps import cpu_report

    cpu = cpu_report()
    (work / "info.json").write_text(
        json.dumps(
            {
                "date": time.strftime("%Y-%m-%d %H:%M", time.gmtime()) + " UTC",
                "seconds": round(time.monotonic() - t0, 1),
                "iterations": iterations,
                "cpu": cpu["model"],
                "level": cpu["level"],
                "volk": library_version(),
                "fingerprint": fp,
            },
            indent=2,
        )
        + "\n"
    )
    os.chmod(work, 0o755)
    if final.exists():
        shutil.rmtree(final, ignore_errors=True)
    os.replace(work, final)
    if link:
        link_current(base, fp)
    log(f"VOLK profile written: {config_file(final)} ({time.monotonic() - t0:.0f} s)")
    return final


def cmd_volk(args) -> int:
    if args.action == "status":
        st = status()
        if args.json:
            json.dump(st, sys.stdout, indent=2)
            print()
        else:
            if not st["installed"]:
                print("VOLK:        not installed (apt install gnuradio)")
                return 1
            print(f"VOLK:        {st.get('version') or '?'}, machine {st.get('machine') or '?'}")
            print(f"CPU id:      {st['fingerprint']}")
            if st["profiled"]:
                i = st.get("info", {})
                print(
                    f"Profile:     {st['config']} ({i.get('date', '?')}, "
                    f"{i.get('iterations', '?')} iterations, {i.get('seconds', '?')} s)"
                )
            else:
                print("Profile:     none for this CPU yet (sudo sdrdsp volk profile)")
        return 0 if st["profiled"] else 1
    if args.action == "path":
        found = find_profile()
        if found is None:
            return 1
        print(found)
        return 0
    try:
        got = profile(iterations=args.iterations, if_needed=args.if_needed, link=args.link)
    except (RuntimeError, PermissionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0 if got is not None else 1


def add_parser(sub) -> None:
    p = sub.add_parser("volk", help="profile GNU Radio's VOLK kernels for this CPU")
    p.add_argument("action", choices=["status", "profile", "path"], nargs="?", default="status")
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"per kernel (default {DEFAULT_ITERATIONS}; VOLK's own is ~1000)",
    )
    p.add_argument("--if-needed", action="store_true", help="only when this CPU has no profile yet")
    p.add_argument(
        "--link", action="store_true", help="point /var/lib/sdrdsp/volk/current at this CPU"
    )
    p.set_defaults(fn=lambda a: sys.exit(cmd_volk(a)))
