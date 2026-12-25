#!/usr/bin/env bash
# CI check for the AIS and ACARS decoders (docs/ais-acars.md). No radio is
# needed. Run as root in a debian:trixie or ubuntu:26.04 container:
#   10-ais-acars.sh builds the pinned AIS-catcher, libacars and acarsdec, a
#   second run builds nothing, AIS-catcher decodes a synthetic recording
#   (sdrdsp testsignal --ais) and acarsdec decodes the real messages of its own
#   test recording from IQ on stdin, as sdrbox gives it.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  ca-certificates git python3 python3-numpy >/dev/null
scripts/10-ais-acars.sh
again=$(scripts/10-ais-acars.sh)
echo "$again"
[[ $(grep -c "already installed" <<<"$again") == 2 ]] || { echo "FAIL: second run rebuilt something" >&2; exit 1; }
# (Both print their help and build on stderr and exit non-zero.)
ais_build=$(AIS-catcher -L 2>&1 || true)
grep -E "SDR support: RTLSDR AIRSPY .*HACKRF" <<<"$ais_build" \
  || { echo "FAIL: AIS-catcher lacks a radio driver: $ais_build" >&2; exit 1; }
acars_help=$(acarsdec -h 2>&1 || true)
grep -q -- "--airspy" <<<"$acars_help" || { echo "FAIL: acarsdec built without Airspy support" >&2; exit 1; }
grep -q "(libacars" <<<"$acars_help" || { echo "FAIL: acarsdec built without libacars" >&2; exit 1; }

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
python3 -m sdrdsp testsignal "$tmp/ais" --ais 6 --rate 288k --snr 25 >/dev/null
n=$(AIS-catcher -r CS16 "$tmp/ais.sigmf-data" -s 288000 -o 5 2>/dev/null | grep -c '"mmsi":26900000' || true)
[[ $n == 6 ]] || { echo "FAIL: AIS-catcher decoded $n of 6 synthetic reports" >&2; exit 1; }
# Seven messages from four aircraft on four channels, each with a good checksum.
python3 scripts/ci/acars_iq.py /opt/sdr-box/src/acarsdec/test.wav "$tmp/acars.iq" \
  576000 131675000 131525000 131725000 131825000 131850000
acarsdec --output json:file -i ci --iqfile file=/dev/stdin,sr=576000,format=S16 \
  -c 131.675 131.525 131.725 131.825 131.850 <"$tmp/acars.iq" >"$tmp/acars.json" 2>"$tmp/acars.log"
grep -q "decoding 4 channels" "$tmp/acars.log" \
  || { echo "FAIL: acarsdec did not read IQ on stdin: $(cat "$tmp/acars.log")" >&2; exit 1; }
n=$(grep -c '"error":0,.*"tail":"[A-Z]' "$tmp/acars.json" || true)
[[ $n == 7 ]] || { echo "FAIL: acarsdec decoded $n of 7 recorded messages" >&2; exit 1; }
echo "AIS-catcher and acarsdec build; AIS-catcher decodes 6 of 6 synthetic reports, acarsdec 7 of 7 recorded messages"
