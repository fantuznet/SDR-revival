#!/usr/bin/env bash
# Proves scripts/firewall.sh does what docs/security.md says, in two network
# namespaces joined by a veth pair: the web ports answer a LAN address, are
# dropped for a public address, and other ports stay open to everyone.
# Needs root, ip (iproute2), nft, python3 and curl. Leaves nothing behind.
#
# Usage: sudo scripts/ci/firewall-test.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
BOX=sdrfw-box LAN=sdrfw-lan BAD=""
# Include every web port exercised below.  The legacy 55132 entry verifies
# migration compatibility, while firewall.sh must still remove it from the
# broad web set and apply the exact-peer SoapyRemote policy.
WEB_PORTS="8073 8080 30200-30399 55132"
cleanup() {
  ip netns pids "$BOX" 2>/dev/null | xargs -r kill 2>/dev/null || true
  ip netns del "$BOX" 2>/dev/null || true
  ip netns del "$LAN" 2>/dev/null || true
  [[ -z $BAD ]] || rm -f "$BAD"
}
trap cleanup EXIT
cleanup
ip netns add "$BOX"; ip netns add "$LAN"
ip link add v-box type veth peer name v-lan
ip link set v-box netns "$BOX"; ip link set v-lan netns "$LAN"
inbox() { ip netns exec "$BOX" "$@"; }
inlan() { ip netns exec "$LAN" "$@"; }
inbox ip addr add 192.168.50.1/24 dev v-box
inbox ip addr add 203.0.113.1/24 dev v-box
inlan ip addr add 192.168.50.2/24 dev v-lan
inlan ip addr add 192.168.50.3/24 dev v-lan
inlan ip addr add 203.0.113.2/24 dev v-lan
inbox ip link set lo up; inbox ip link set v-box up
inlan ip link set lo up; inlan ip link set v-lan up

inbox python3 -m http.server 8080 --bind 0.0.0.0 >/dev/null 2>&1 &
inbox python3 -m http.server 9000 --bind 0.0.0.0 >/dev/null 2>&1 &
inbox python3 -m http.server 30250 --bind 0.0.0.0 >/dev/null 2>&1 &
inbox python3 -m http.server 55132 --bind 0.0.0.0 >/dev/null 2>&1 &
sleep 1
# A legacy broad-port entry for 55132 must not grant the whole LAN access.
SDR_BOX_CONF=/nonexistent SDR_ALLOWED_NETS="192.168.50.0/24 fd00::/8" \
  SDR_FIREWALL_PORTS="$WEB_PORTS" SDR_SOAPYREMOTE_NETS="" \
  inbox scripts/firewall.sh apply

get() { inlan curl --silent --output /dev/null --max-time 3 --interface "$1" "http://$2/"; }
fails=0
check() {
  local what=$1 want=$2; shift 2
  if "$@"; then got=open; else got=blocked; fi
  if [[ $got == "$want" ]]; then echo "ok   $what: $got"; else echo "FAIL $what: $got, want $want"; fails=1; fi
}
check "dashboard port from the LAN"      open    get 192.168.50.2 192.168.50.1:8080
check "dashboard port from a public IP"  blocked get 203.0.113.2  203.0.113.1:8080
check "other port from a public IP"      open    get 203.0.113.2  203.0.113.1:9000
check "ADS-B receiver port (a range) from the LAN"     open    get 192.168.50.2 192.168.50.1:30250
check "ADS-B receiver port (a range) from a public IP" blocked get 203.0.113.2  203.0.113.1:30250
check "box itself (loopback)"            open    inbox curl --silent --output /dev/null --max-time 3 http://127.0.0.1:8080/
check "SoapyRemote from the LAN with no peer allowlist" blocked get 192.168.50.2 192.168.50.1:55132
check "SoapyRemote on loopback with no peer allowlist" open inbox curl --silent --output /dev/null --max-time 3 http://127.0.0.1:55132/

# Only one explicit management host may reach SoapyRemote. Another address on
# the same otherwise-trusted web LAN remains blocked.
SDR_BOX_CONF=/nonexistent SDR_ALLOWED_NETS="192.168.50.0/24 fd00::/8" \
  SDR_FIREWALL_PORTS="$WEB_PORTS" SDR_SOAPYREMOTE_NETS="192.168.50.2/32" \
  inbox scripts/firewall.sh apply
check "SoapyRemote from the exact trusted peer" open    get 192.168.50.2 192.168.50.1:55132
check "SoapyRemote from another host on the same LAN" blocked get 192.168.50.3 192.168.50.1:55132
check "SoapyRemote from a public address" blocked get 203.0.113.2 203.0.113.1:55132

# Invalid policy stops before nft, retaining the last known-good rules.
BAD=$(mktemp)
cat > "$BAD" <<'EOF'
SDR_FIREWALL=1
SDR_ALLOWED_NETS="192.168.50.0/24"
SDR_FIREWALL_PORTS="8073 30200-30399"
SDR_SOAPYREMOTE_NETS="192.168.50.0/24"
EOF
if SDR_BOX_CONF="$BAD" inbox scripts/firewall.sh apply >/dev/null 2>&1; then
  echo "FAIL malformed SoapyRemote network was accepted"
  fails=1
fi
check "exact peer remains open after malformed reload" open get 192.168.50.2 192.168.50.1:55132
check "other LAN host remains blocked after malformed reload" blocked get 192.168.50.3 192.168.50.1:55132
check "dashboard remains private after malformed reload" blocked get 203.0.113.2 203.0.113.1:8080

SDR_BOX_CONF=/nonexistent inbox scripts/firewall.sh remove
check "dashboard from a public IP after remove" open get 203.0.113.2 203.0.113.1:8080
exit "$fails"
