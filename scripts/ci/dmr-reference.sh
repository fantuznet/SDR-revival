#!/usr/bin/env bash
# CI check for the DMR monitor (docs/dmr.md) against an independent decoder:
# DSDcc, from the distribution's own package. It must read the colour code
# and the slot types of sdrdsp's made-up signal, and both must agree on the
# off-air sample in DSDcc's source package (tests/test_dmr_networks.py, -k
# dsdcc). Slot types and colour codes are compared, nothing else; audio
# output is off, nothing is received and nothing is decrypted.
# Run as root in a debian:trixie or ubuntu:26.04 container.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

SAMPLE_SHA256=92c82c2fd682ece25bbba536cd1f02f703058c6b73ccd8c36cab48a2f89af3c9

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/*.sources
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
  ca-certificates curl dsdcc flac vorbis-tools python3 python3-numpy python3-pytest python3-hypothesis >/dev/null
chmod 0755 "$tmp"
(cd "$tmp" && apt-get source -qq --download-only dsdcc)
tar -xzf "$tmp"/dsdcc_*.orig.tar.gz -C "$tmp" --strip-components=2 --wildcards '*/samples/dmr_it_8.dis'
echo "$SAMPLE_SHA256  $tmp/dmr_it_8.dis" | sha256sum --check --quiet
export DMR_SAMPLE="$tmp/dmr_it_8.dis"

out=$(python3 -m pytest -q -p no:cacheprovider tests/test_dmr_networks.py -k dsdcc -rs 2>&1) || {
  echo "$out"
  exit 1
}
echo "$out"
# A skip would mean DSDcc or its sample was not found: only a pass counts.
grep -q "4 passed" <<<"$out" && ! grep -q "skipped" <<<"$out"
