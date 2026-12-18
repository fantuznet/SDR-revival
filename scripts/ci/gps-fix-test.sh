#!/usr/bin/env bash
# CI check for GPS (docs/gps.md) on a real recording: GNSS-SDR's public test
# file, 100 s of GPS L1 recorded on a roof at CTTC (Castelldefels) on
# 2013-04-04 with a USRP at 4 MS/s, 16-bit I/Q. No radio is needed.
# Run as root in a debian:trixie or ubuntu:26.04 container:
#   - the packaged gnss-sdr runs on the first 70 s through `sdrdsp gps fix`
#     and must land within 50 m of the roof;
#   - `sdrdsp gps satellites` then uses the ephemeris that fix decoded and
#     must find the receiver's clock error (-5.26 ppm) with the satellites
#     agreeing to a few hertz.
# Set GPS_DATA to a folder that already holds the .tar.gz to skip the download.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

URL="https://sourceforge.net/projects/gnss-sdr/files/data/2013_04_04_GNSS_SIGNAL_at_CTTC_SPAIN.tar.gz/download"
SHA256="d5b926aefe7462ca4211bcae2129591a810fa4960a214f35d056a883aa2af3ff"
NAME="2013_04_04_GNSS_SIGNAL_at_CTTC_SPAIN"
SECONDS_USED=70
START="2013-04-04T06:23:07Z"   # UTC of the first sample (from GNSS-SDR's own fixes)

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates curl gnss-sdr python3 python3-numpy >/dev/null
fi
gnss-sdr --version 2>&1 | tail -1

data=${GPS_DATA:-$(mktemp -d)}
tmp=$(mktemp -d)
tgz="$data/$NAME.tar.gz"
partial="$data/.$NAME.tar.gz.partial.$$"
cleanup() {
  rm -rf "$tmp"
  rm -f "$partial"
}
trap cleanup EXIT

# SourceForge occasionally closes this 1.1 GiB transfer early. Retry every
# transport error, but never expose a partial file under the cache name. A
# corrupt cache entry is replaced rather than causing every later run to fail.
if [[ ! -s $tgz ]] || ! echo "$SHA256  $tgz" | sha256sum -c - >/dev/null 2>&1; then
  rm -f "$partial"
  curl --fail --location --silent --show-error \
    --retry 5 --retry-all-errors --retry-delay 10 --retry-max-time 900 \
    --connect-timeout 30 --max-time 900 \
    -o "$partial" "$URL"
  echo "$SHA256  $partial" | sha256sum -c -
  mv -f "$partial" "$tgz"
fi
echo "$SHA256  $tgz" | sha256sum -c -
# 4 MS/s x 4 bytes: only the first SECONDS_USED seconds are unpacked.
tar xzOf "$tgz" "$NAME/$NAME.dat" | head -c $((SECONDS_USED * 4000000 * 4)) > "$tmp/cttc.dat" || true
[[ $(stat -c %s "$tmp/cttc.dat") == $((SECONDS_USED * 16000000)) ]] || { echo "FAIL: short extract" >&2; exit 1; }

meta=$(python3 -m sdrdsp gps wrap "$tmp/cttc.dat" --rate 4M --format ci16_le --time "$START" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["path"])')
python3 -m sdrdsp gps fix "$meta" --workdir "$tmp/fix" > "$tmp/fix.json" || true
python3 - "$tmp/fix.json" <<'PY'
import json, math, sys
r = json.load(open(sys.argv[1]))
print(json.dumps({k: r.get(k) for k in ("ok", "position", "tracked", "why")}, indent=1))
assert r["ok"], r.get("why")
p = r["position"]
d = math.hypot((p["lat"] - 41.27485) * 111320, (p["lon"] - 1.98770) * 111320 * math.cos(math.radians(41.27)))
print(f"fix {d:.1f} m from the roof, {p['fixes']} fixes, spread {p['spread_m']} m")
assert d < 50, d
assert r["nav_files"], "GNSS-SDR left no RINEX navigation file"
PY
python3 -m sdrdsp gps satellites "$meta" --nav "$tmp/fix" --lat 41.27485 --lon 1.98770 --alt 75 \
  > "$tmp/sat.json"
python3 - "$tmp/sat.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
c = r["clock"]
print(json.dumps(c, indent=1))
print("heard:", [(s["prn"], round(s["cn0_dbhz"], 1)) for s in r["satellites"] if not s["weak"]])
assert c["method"] == "ephemeris", c
assert c["satellites"] >= 4, c
assert abs(c["ppm"] + 5.26) < 0.02, c
assert c["spread_hz"] < 5, c
PY
echo "GPS fix and clock on the CTTC recording: OK"
