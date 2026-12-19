#!/usr/bin/env bash
# CI checks for the ADS-B station (docs/adsb.md). No radio is needed.
#
#   adsb-test.sh build   06-adsb.sh --no-map builds the pinned readsb (run as
#                        root in a debian:trixie or ubuntu:26.04 container)
#   adsb-test.sh map     on a runner with Docker and sdrbox installed: the
#                        readsb command line sdrbox writes is accepted by the
#                        real readsb, and the pinned tar1090 map starts, reads
#                        readsb's Beast port and serves its page
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
REPO=$PWD
SUDO=""; [[ $EUID -eq 0 ]] || SUDO="sudo"

build() {
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends ca-certificates git >/dev/null
  scripts/06-adsb.sh --no-map
  readsb --version
  readsb --help 2>&1 | grep -- '--hackrf-vgagain' >/dev/null || { echo "FAIL: readsb built without HackRF support" >&2; exit 1; }
  # A second run finds it installed and builds nothing.
  again=$(scripts/06-adsb.sh --no-map)
  echo "$again"
  [[ $again == *"already installed"* ]] || { echo "FAIL: second run rebuilt readsb" >&2; exit 1; }
  # airspy_adsb: pinned download, checksum, runs on this system's glibc.
  scripts/06-adsb.sh --no-map --airspy
  airspy_adsb -h 2>&1 | grep -- "-m <mlat_freq>" >/dev/null || { echo "FAIL: airspy_adsb does not run" >&2; exit 1; }
  [[ $(scripts/06-adsb.sh --no-map --airspy) == *"airspy_adsb already installed"* ]] \
    || { echo "FAIL: second run reinstalled airspy_adsb" >&2; exit 1; }
  # bladeRF_adsb: Nuand's host program, pinned commit, built against this
  # system's libbladeRF. Without a radio it stops at "Could not connect"
  # (no readsb here) or "Couldn't open device".
  scripts/06-adsb.sh --no-map --bladerf
  out=$(timeout 10 bladeRF_adsb 2>&1 || true)
  echo "$out"
  [[ $out == *"Could not connect"* || $out == *"Couldn't open device"* ]] \
    || { echo "FAIL: bladeRF_adsb does not run" >&2; exit 1; }
  echo "readsb builds and installs; airspy_adsb installs and runs; bladeRF_adsb builds"
}

map() {
  $SUDO scripts/06-adsb.sh --no-map
  tmp=$(mktemp -d)
  trap '(cd "$REPO/adsb" && docker compose down -v >/dev/null 2>&1) || true; kill "${rpid:-0}" "${apid:-0}" "${bpid:-0}" 2>/dev/null || true; rm -rf "$tmp"' EXIT
  cat > "$tmp/stations.yaml" <<'EOF'
devices:
  rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}, ppm: 1.5}
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, gain: 38.6, bias_tee: true}
  adsb-airspy: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, gain: 17, bias_tee: true, autostart: false}
  adsb-hackrf: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, gain: 24, vga_gain: 40, amp: true, bias_tee: true, autostart: false}
  adsb-bladerf: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, lna: max, vga1: 12, vga2: 6, fpga_dir: /tmp/adsb-ci/bladerf, autostart: false}
location: {lat: 45.0, lon: 7.0, alt: 400}
EOF
  # 1. sdrbox's readsb command line, run by the real readsb: every option
  #    must be known (it then fails only because no stick is plugged in).
  mapfile -t argv < <(python3 - "$tmp/stations.yaml" <<'EOF'
import sys
from pathlib import Path
from sdrbox import commands, config
from sdrbox.inventory import Device
conf = config.load(sys.argv[1])
st = conf.stations["adsb"]
dev = Device("rtlsdr", "00001090", "test stick")
s = commands.Settings(data_dir=Path("/tmp/adsb-ci"), location=commands.location_of(conf.sections))
print("\n".join(commands.build(st, dev, conf.devices["rtl-adsb"], s)))
EOF
)
  echo "sdrbox runs: ${argv[*]}"
  mkdir -p /tmp/adsb-ci/decoded/adsb
  out=$(timeout 20 "${argv[@]}" 2>&1 || true)
  echo "$out" | tail -n 5
  if grep -qiE "unrecognized option|invalid option|unknown option|Try .readsb --help" <<<"$out"; then
    echo "FAIL: readsb rejected an option sdrbox passes" >&2; exit 1
  fi
  # 1a. On a HackRF: readsb's own driver, every option known (then it fails
  #     only because no HackRF is plugged in).
  mapfile -t argv < <(python3 - "$tmp/stations.yaml" <<'EOF'
import sys
from pathlib import Path
from sdrbox import commands, config
from sdrbox.inventory import Device
conf = config.load(sys.argv[1])
st = conf.stations["adsb-hackrf"]
s = commands.Settings(data_dir=Path("/tmp/adsb-ci"), location=commands.location_of(conf.sections))
print("\n".join(commands.build(st, Device("hackrf", "0000000000000000457863c8"), conf.devices["rtl-adsb"], s)))
EOF
)
  echo "sdrbox runs (HackRF): ${argv[*]}"
  out=$(timeout 20 "${argv[@]}" 2>&1 || true)
  echo "$out" | tail -n 5
  if grep -qiE "unrecognized option|invalid option|unknown option|Try .readsb --help|not supported|unknown device type" <<<"$out"; then
    echo "FAIL: readsb rejected the HackRF options sdrbox passes" >&2; exit 1
  fi
  # 1b. The Airspy pair (airspy_adsb into readsb): both accept every option
  #     (airspy_adsb then stops because no Airspy is plugged in).
  $SUDO scripts/06-adsb.sh --no-map --airspy
  script=$(python3 - "$tmp/stations.yaml" <<'EOF'
import sys
from pathlib import Path
from sdrbox import commands, config
from sdrbox.inventory import Device
conf = config.load(sys.argv[1])
st = conf.stations["adsb-airspy"]
s = commands.Settings(data_dir=Path("/tmp/adsb-ci"), location=commands.location_of(conf.sections))
print(commands.build(st, Device("airspy", "a74068c82f531693"), conf.devices["rtl-adsb"], s)[2])
EOF
)
  echo "sdrbox runs (Airspy): $script"
  out=$(timeout 20 bash -c "$script" 2>&1 || true)
  echo "$out" | tail -n 8
  if grep -qiE "unrecognized option|invalid option|unknown option|Display this help screen" <<<"$out"; then
    echo "FAIL: readsb or airspy_adsb rejected an option sdrbox passes" >&2; exit 1
  fi
  # 1c. The bladeRF pair: readsb listens for AVR frames on 30001, and
  #     bladeRF_adsb connects to it before it looks for a bladeRF (so
  #     "Couldn't open device", not "Could not connect", proves the wiring).
  $SUDO scripts/06-adsb.sh --no-map --bladerf
  mkdir -p /tmp/adsb-ci/bladerf /tmp/adsb-ci/decoded/adsb-bladerf
  : > /tmp/adsb-ci/bladerf/adsbx115.rbf
  script=$(python3 - "$tmp/stations.yaml" <<'EOF'
import sys
from pathlib import Path
from sdrbox import commands, config
from sdrbox.inventory import Device
conf = config.load(sys.argv[1])
st = conf.stations["adsb-bladerf"]
s = commands.Settings(data_dir=Path("/tmp/adsb-ci"), location=commands.location_of(conf.sections))
print(commands.build(st, Device("bladerf", "f12ce1037830a1b27f3ceeba1f521413"), conf.devices["rtl-adsb"], s)[2])
EOF
)
  echo "sdrbox runs (bladeRF): $script"
  out=$(timeout 20 bash -c "$script" 2>&1 || true)
  echo "$out" | tail -n 8
  if grep -qiE "unrecognized option|invalid option|unknown option|Could not connect" <<<"$out"; then
    echo "FAIL: readsb rejected an option, or bladeRF_adsb could not reach readsb on 30001" >&2; exit 1
  fi
  grep -q "Couldn't open device" <<<"$out" \
    || { echo "FAIL: bladeRF_adsb did not get as far as opening the radio" >&2; exit 1; }
  # 2. Two receivers merged: two network-only readsb stand in for two radios
  #    (each serving Beast on its own port, as sdrbox's stations do), the
  #    merged readsb with the exact command line sdrbox gives it reads both
  #    and serves 30005. A different aircraft goes into each receiver; the
  #    merged aircraft.json must hold both, and `sdrbox adsb compare` must
  #    see one aircraft only receiver A heard and one only B heard.
  rm -rf /tmp/adsb-ci/rx-a /tmp/adsb-ci/rx-b /tmp/adsb-ci/merged
  mkdir -p /tmp/adsb-ci/rx-a /tmp/adsb-ci/rx-b /tmp/adsb-ci/merged
  readsb --net-only --quiet --lat 45 --lon 7 --net-ri-port 30211 --net-bo-port 30200 --write-json /tmp/adsb-ci/rx-a & apid=$!
  readsb --net-only --quiet --lat 45 --lon 7 --net-ri-port 30212 --net-bo-port 30201 --write-json /tmp/adsb-ci/rx-b & bpid=$!
  mapfile -t argv < <(python3 - <<'EOF'
from pathlib import Path
from sdrbox import adsb
print("\n".join(adsb.hub_command([30200, 30201, 30202], Path("/tmp/adsb-ci/merged"), (45.0, 7.0))))
EOF
)
  echo "sdrbox runs (merged readsb): ${argv[*]}"
  "${argv[@]}" & rpid=$!
  sleep 3
  avr() { for _ in 1 2 3 4; do printf '%s\n' "$2" > "/dev/tcp/127.0.0.1/$1"; sleep 0.3; done; }
  avr 30211 '*8D4840D6202CC371C32CE0576098;'   # aircraft 4840d6, identity
  avr 30212 '*8D40621D58C382D690C8AC2863A7;'   # aircraft 40621d, position
  sleep 3
  for hex in 4840d6 40621d; do
    grep -q "\"$hex\"" /tmp/adsb-ci/merged/aircraft.json \
      || { cat /tmp/adsb-ci/merged/aircraft.json; echo "FAIL: merged readsb lacks $hex" >&2; exit 1; }
  done
  sdrbox --config "$tmp/stations.yaml" adsb compare --seconds 0 --json \
    --source a=/tmp/adsb-ci/rx-a --source b=/tmp/adsb-ci/rx-b > /tmp/adsb-ci/compare.json
  python3 - <<'EOF'
import json
rep = json.load(open("/tmp/adsb-ci/compare.json"))
only = {r["name"]: r["only"] for r in rep["receivers"]}
assert only == {"a": 1, "b": 1}, only
assert rep["merged"]["seen"] == 2, rep["merged"]
print("merged readsb holds both receivers' aircraft; compare sees each one's own")
EOF
  kill "$apid" "$bpid" 2>/dev/null || true
  # 3. The map: the pinned tar1090 container reading the merged readsb's
  #    Beast port, the page served on 8078.
  sdrbox --config "$tmp/stations.yaml" adsb env --write "$REPO/adsb/.env" --tz UTC
  grep -q '^LAT=45.00000$' "$REPO/adsb/.env"
  (cd "$REPO/adsb" && RETRY_ON_FAIL="docker logout" "$REPO/scripts/ci/retry.sh" docker compose pull --quiet && docker compose up -d --quiet-pull)
  for _ in $(seq 1 60); do
    curl -fsS -o /dev/null http://127.0.0.1:8078/ && \
      curl -fsS http://127.0.0.1:8078/data/aircraft.json | grep '"aircraft"' >/dev/null && break
    sleep 3
  done
  curl -fsS http://127.0.0.1:8078/ | grep -i tar1090 >/dev/null || { docker logs tar1090 | tail -n 40; echo "FAIL: no map page" >&2; exit 1; }
  curl -fsS http://127.0.0.1:8078/data/aircraft.json | grep '"aircraft"' >/dev/null || { docker logs tar1090 | tail -n 40; echo "FAIL: no aircraft.json" >&2; exit 1; }
  docker logs tar1090 2>&1 | grep -i "30005\|beast" | tail -n 3 || true
  echo "map serves its page and aircraft.json"
}

case "${1:-}" in
  build) build ;;
  map) map ;;
  *) sed -n '2,9p' "$0"; exit 2 ;;
esac
