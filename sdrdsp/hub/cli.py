"""`sdrdsp hub`: fetch public data, export your own, share it when you choose to.

python3 -m sdrdsp hub sources
python3 -m sdrdsp hub fetch swpc-xray --format jsonl
python3 -m sdrdsp hub fetch wspr --set call=N0CALL --set hours=24 --out wspr.jsonl
python3 -m sdrdsp hub fetch sondehub --set near=46.5:7.0 --format geojson --out sondes.geojson
python3 -m sdrdsp hub fetch aprs-is --set near=46.5:7.0 --set count=20
python3 -m sdrdsp hub export aprs /var/log/direwolf.log --format geojson
python3 -m sdrdsp hub share wsprnet ALL_WSPR.TXT            # dry run: shows what it would send
python3 -m sdrdsp hub share aprs_is direwolf.log --send     # only if enabled in sharing.toml
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import config, records, sinks, sources


def _opts(pairs) -> dict:
    out = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit(f"--set wants KEY=VALUE, got {p!r}")
        out[k.strip()] = v.strip()
    return out


def _emit(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text)
        print(f"wrote {out}", file=sys.stderr)
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _local(kind: str, path: str, cfg) -> list:
    from ..inventions import wspr

    text_lines = Path(path).read_text(errors="replace").splitlines()
    if kind in ("wspr", "wsprnet"):
        return wspr.load(path, cfg.callsign, cfg.locator)
    return text_lines


def cmd_hub(args) -> int:
    cfg = config.load(args.config)
    opts = _opts(args.set)
    if args.action == "sources":
        for s in sources.SOURCES.values():
            print(f"{s.name:10} {s.help}")
        print(
            f"{'aprs-is':10} Live APRS packets near a point, listen only (near=lat:lon, km=50, count=50)"
        )
        return 0
    if args.action == "fetch":
        if args.name == "aprs-is":
            lines = sources.aprs_is_lines(
                cfg.aprs_server, opts["near"], float(opts.get("km", 50)), int(opts.get("count", 50))
            )
            recs = records.from_aprs(lines, source="aprs-is")
        elif args.name in sources.SOURCES:
            if args.name == "aprs-fi":
                opts.setdefault("key", cfg.aprsfi_key)
                if not opts["key"]:
                    print("aprs-fi needs aprs_fi.api_key in the sharing config", file=sys.stderr)
                    return 2
            recs = sources.fetch(args.name, **opts)
        else:
            print(f"unknown source {args.name!r}; see `sdrdsp hub sources`", file=sys.stderr)
            return 2
        _emit(records.write(recs, args.format), args.out)
        return 0
    if not args.input:
        print(f"{args.action} needs an input file", file=sys.stderr)
        return 2
    if args.action == "export":
        if args.name == "wspr":
            recs = records.from_wspr(_local("wspr", args.input, cfg))
        elif args.name == "aprs":
            recs = records.from_aprs(_local("aprs", args.input, cfg))
        else:
            print("export knows wspr and aprs", file=sys.stderr)
            return 2
        _emit(records.write(recs, args.format), args.out)
        return 0
    # share
    if args.name not in sinks_names():
        print(f"unknown sink {args.name!r}; one of {', '.join(sinks_names())}", file=sys.stderr)
        return 2
    res = sinks.share(args.name, _local(args.name, args.input, cfg), cfg, send=args.send)
    print(json.dumps(res, indent=2))
    return 0


def sinks_names() -> tuple[str, ...]:
    return config.SINKS


def _entry(args) -> None:
    import urllib.error

    try:
        rc = cmd_hub(args)
    except (urllib.error.URLError, OSError) as exc:
        print(f"network error: {exc}", file=sys.stderr)
        rc = 1
    if rc:
        raise SystemExit(rc)


def add_parser(sub) -> None:
    p = sub.add_parser(
        "hub",
        help="fetch public radio data, export and (opt-in) share yours (docs/data-sharing.md)",
    )
    p.add_argument("action", choices=["sources", "fetch", "export", "share"])
    p.add_argument(
        "name",
        nargs="?",
        default="",
        help="source, export kind (wspr, aprs) or sink (wsprnet, aprs_is)",
    )
    p.add_argument("input", nargs="?", help="local file for export and share")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="source parameters")
    p.add_argument("--format", choices=["jsonl", "geojson", "csv"], default="jsonl")
    p.add_argument("--out", help="write here instead of the screen")
    p.add_argument("--config", help="sharing config (default /etc/sdrbox/sharing.toml)")
    p.add_argument(
        "--send",
        action="store_true",
        help="really upload (also needs the sink enabled in the config)",
    )
    p.set_defaults(fn=_entry)
