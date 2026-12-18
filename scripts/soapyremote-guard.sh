#!/usr/bin/env bash
# Activation guard for SoapyRemote. Its protocol has no authentication and a
# remote Soapy client talks to the hardware directly, outside sdrbox's TX
# interlock. A broad LAN allowlist is therefore not an activation boundary.
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

QUIET=0
REQUIRE_PEER=0
for arg in "$@"; do
  case "$arg" in
    --quiet) QUIET=1 ;;
    --require-peer) REQUIRE_PEER=1 ;;
    *) echo "usage: ${0##*/} [--quiet] [--require-peer]" >&2; exit 2 ;;
  esac
done

refuse() {
  cat >&2 <<EOF
REFUSING SoapyRemote: $1
SoapyRemote has no authentication and can operate TX-capable radios outside
sdrbox's TX guard. Keep it behind the sdr-box firewall and set exact trusted
management/VPN peers, for example SDR_SOAPYREMOTE_NETS="10.8.0.2/32" (or an
IPv6 /128), in /etc/sdr-box.conf. Never use a whole LAN prefix.
EOF
  exit 1
}

CONF="${SDR_BOX_CONF:-/etc/sdr-box.conf}"
if ! load_sdr_box_conf "$CONF"; then
  refuse "$CONF is invalid"
fi
[[ ${SDR_FIREWALL:-1} == 1 ]] || refuse "SDR_FIREWALL is disabled"
SDR_SOAPYREMOTE_NETS="${SDR_SOAPYREMOTE_NETS:-}"
if ! _sdr_box_conf_validate "$CONF" 0 SDR_SOAPYREMOTE_NETS "$SDR_SOAPYREMOTE_NETS"; then
  refuse "SDR_SOAPYREMOTE_NETS is invalid"
fi
if [[ -z ${SDR_SOAPYREMOTE_NETS:-} ]]; then
  [[ $REQUIRE_PEER != 1 ]] || refuse "SDR_SOAPYREMOTE_NETS is empty"
  if [[ $QUIET != 1 ]]; then
    echo "SoapyRemote has no remote peer: port 55132 is loopback-only, but every local process can access the radio server" >&2
  fi
  exit 0
fi

if [[ $QUIET != 1 ]]; then
  echo "SoapyRemote activation accepted for exact peers: $SDR_SOAPYREMOTE_NETS"
fi
