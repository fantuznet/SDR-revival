#!/usr/bin/env bash
# Network filter for the box's web ports (nftables).
#
# The dashboard (8080), OpenWebRX+ (8073), the aircraft map (8078), the AIS
# ship map (8100), the merged readsb (Beast 30005, Beast input 30004, SBS
# 30003) and each ADS-B receiver's own ports (30200-30399) should only answer
# the local network. SoapyRemote (55132) has a separate exact-peer allowlist:
# unlike the web UI, it has no login and can operate TX-capable radios. ufw
# cannot do this for OpenWebRX+: Docker writes
# its own forwarding rules and published container ports skip ufw's chains.
# This table filters in the prerouting hook at priority -150, before Docker's
# port forwarding (-100), so it covers containers and host services alike.
# Everything else (SSH included) is left alone.
#
# Settings in /etc/sdr-box.conf (or the environment):
#   SDR_FIREWALL=1                       0 removes the table only when SoapyRemote is stopped
#   SDR_ALLOWED_NETS="192.168.0.0/16 ..." networks that may connect (IPv4 and IPv6)
#   SDR_FIREWALL_PORTS="8073 8080 8078 8100 30003 30004 30005 30200-30399"
#   SDR_SOAPYREMOTE_NETS="10.8.0.2/32" exact management/VPN peers for 55132
#
# Usage: firewall.sh render     print the nft rules (no root needed)
#        sudo firewall.sh apply  load them (sdr-box-firewall.service runs this)
#        sudo firewall.sh remove
#        sudo firewall.sh show
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

CONF="${SDR_BOX_CONF:-/etc/sdr-box.conf}"
load_sdr_box_conf "$CONF"
SDR_FIREWALL="${SDR_FIREWALL:-1}"
SDR_ALLOWED_NETS="${SDR_ALLOWED_NETS:-10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 fe80::/10 fc00::/7}"
SDR_FIREWALL_PORTS="${SDR_FIREWALL_PORTS:-8073 8080 8078 8100 30003 30004 30005 30200-30399}"
SDR_SOAPYREMOTE_NETS="${SDR_SOAPYREMOTE_NETS:-}"
_sdr_box_conf_validate "$CONF" 0 SDR_FIREWALL "$SDR_FIREWALL"
_sdr_box_conf_validate "$CONF" 0 SDR_ALLOWED_NETS "$SDR_ALLOWED_NETS"
_sdr_box_conf_validate "$CONF" 0 SDR_FIREWALL_PORTS "$SDR_FIREWALL_PORTS"
_sdr_box_conf_validate "$CONF" 0 SDR_SOAPYREMOTE_NETS "$SDR_SOAPYREMOTE_NETS"
TABLE="sdr_box"

join() { local IFS=,; echo "$*"; }

soapyremote_active() {
  # The test switch can only make removal stricter; it cannot bypass policy.
  [[ ${SDRBOX_TEST_SOAPYREMOTE_ACTIVE:-0} == 1 ]] && return 0
  [[ -d /run/systemd/system && -x /usr/bin/systemctl ]] \
    && /usr/bin/systemctl is-active --quiet sdr-soapyremote.service
}

refuse_removal_with_active_soapyremote() {
  if soapyremote_active; then
    echo "firewall: refusing to remove policy while sdr-soapyremote.service is active; stop the radio server first" >&2
    return 1
  fi
}

render() {
  local v4=() v6=() ports=() soapy4=() soapy6=() n p first last
  local soapy_rules="" web_sets="" web_rules=""
  for n in $SDR_ALLOWED_NETS; do
    [[ "$n" =~ ^[0-9A-Fa-f:.]+/[0-9]{1,3}$ ]] || {
      echo "firewall: network '$n' is not an IPv4/IPv6 prefix" >&2
      exit 2
    }
    if [[ "$n" == *:* ]]; then v6+=("$n"); else v4+=("$n"); fi
  done
  for p in $SDR_FIREWALL_PORTS; do
    [[ "$p" =~ ^[0-9]+(-[0-9]+)?$ ]] || { echo "firewall: port '$p' is not a number or a range (30200-30399)" >&2; exit 2; }
    # 55132 used to be in this broad list. Keep old configurations working,
    # but never let that legacy entry override the exact SoapyRemote policy.
    if [[ $p == 55132 ]]; then continue; fi
    first=${p%%-*}; last=${p##*-}
    if (( 10#$first <= 55132 && 10#$last >= 55132 )); then
      echo "firewall: SDR_FIREWALL_PORTS range '$p' includes reserved SoapyRemote port 55132; split the range and use SDR_SOAPYREMOTE_NETS" >&2
      exit 2
    fi
    ports+=("$p")
  done
  for n in $SDR_SOAPYREMOTE_NETS; do
    # load_sdr_box_conf validates file values. Keep environment overrides just
    # as strict because this helper runs as root from systemd.
    if [[ $n == *:* ]]; then
      [[ $n == */128 ]] || { echo "firewall: SoapyRemote IPv6 peer '$n' must be an exact /128" >&2; exit 2; }
      soapy6+=("${n%/*}")
    else
      [[ $n == */32 ]] || { echo "firewall: SoapyRemote IPv4 peer '$n' must be an exact /32" >&2; exit 2; }
      soapy4+=("${n%/*}")
    fi
  done
  [[ ${#v4[@]} -gt 0 ]] || v4=("127.0.0.0/8")
  [[ ${#v6[@]} -gt 0 ]] || v6=("::1/128")
  if [[ ${#ports[@]} -gt 0 ]]; then
    web_sets="  set web_ports { type inet_service; flags interval; elements = { $(join "${ports[@]}") } }"$'\n'
    web_sets+="  set lan4 { type ipv4_addr; flags interval; elements = { $(join "${v4[@]}") } }"$'\n'
    web_sets+="  set lan6 { type ipv6_addr; flags interval; elements = { $(join "${v6[@]}") } }"$'\n'
    web_rules="    meta l4proto { tcp, udp } th dport @web_ports ip saddr != @lan4 counter drop"$'\n'
    web_rules+="    meta l4proto { tcp, udp } th dport @web_ports ip6 saddr != @lan6 counter drop"$'\n'
  fi
  if [[ ${#soapy4[@]} -gt 0 ]]; then
    soapy_rules+="    meta l4proto { tcp, udp } th dport 55132 ip saddr { $(join "${soapy4[@]}") } counter accept"$'\n'
  fi
  if [[ ${#soapy6[@]} -gt 0 ]]; then
    soapy_rules+="    meta l4proto { tcp, udp } th dport 55132 ip6 saddr { $(join "${soapy6[@]}") } counter accept"$'\n'
  fi
  cat <<NFT
# Generated by firewall.sh from $CONF. Reload: sudo systemctl restart sdr-box-firewall
table inet $TABLE
delete table inet $TABLE
table inet $TABLE {
${web_sets}  chain prerouting {
    type filter hook prerouting priority -150; policy accept;
    iifname "lo" accept
${soapy_rules}    meta l4proto { tcp, udp } th dport 55132 counter drop
${web_rules}  }
}
NFT
}

case "${1:-}" in
  render) render ;;
  apply)
    if [[ "$SDR_FIREWALL" != 0 && "$SDR_FIREWALL" != 1 ]]; then
      echo "firewall: SDR_FIREWALL must be 0 or 1" >&2
      exit 2
    fi
    if [[ "$SDR_FIREWALL" == 0 ]]; then
      refuse_removal_with_active_soapyremote
      nft list table inet "$TABLE" >/dev/null 2>&1 && nft delete table inet "$TABLE"
      echo "firewall: SDR_FIREWALL=$SDR_FIREWALL, table removed"
      exit 0
    fi
    render | nft -f -
    echo "firewall: web-port policy applied for $SDR_FIREWALL_PORTS to $SDR_ALLOWED_NETS (55132 is always separate)"
    if [[ -n $SDR_SOAPYREMOTE_NETS ]]; then
      echo "firewall: SoapyRemote 55132 open to exact peers $SDR_SOAPYREMOTE_NETS (and loopback)"
    else
      echo "firewall: SoapyRemote 55132 is loopback-only; set SDR_SOAPYREMOTE_NETS to exact /32 or /128 peers"
    fi
    ;;
  remove)
    refuse_removal_with_active_soapyremote
    nft list table inet "$TABLE" >/dev/null 2>&1 && nft delete table inet "$TABLE"
    true
    ;;
  show) nft list table inet "$TABLE" ;;
  *) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
