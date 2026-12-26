#!/usr/bin/env bash
# CI check for the FT8, FT4 and WSPR squares on the Map (docs/traffic-map.md)
# against the real WSJT-X: the distribution's package decodes recordings from
# its own simulators in a virtual screen and writes ALL.TXT, and the box must
# show the stations and locators that WSJT-X reports (scripts/ci/wsjtx_log.py).
# Run as root in a debian:trixie (WSJT-X 2.7) or ubuntu:26.04 (3.0) container.
# About two minutes, most of it the installation. No radio and no sound card.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1

if [[ $(id -u) == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    wsjtx xvfb xdotool python3 python3-numpy python3-yaml >/dev/null
fi
wsjtx_app_version --version 2>/dev/null || true

export PYTHONPATH=sdrbox/src:.
# A program with windows can miss a key on a busy runner: a second run settles it.
python3 scripts/ci/wsjtx_log.py || {
  echo "Once more:"
  python3 scripts/ci/wsjtx_log.py
}
