#!/usr/bin/env bash
# The root-run helpers treat /etc/sdr-box.conf as data, never as shell code.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# A match in the first line must not close a large reply early under
# pipefail. A failed query must still fail even if it returned a match.
(
  dpkg-query() {
    case "${!#}" in
      present) awk 'BEGIN {print "ii "; for(i=0;i<100000;i++) print "rc "}' ;;
      absent) echo "rc " ;;
      failed) echo "ii "; return 2 ;;
    esac
  }
  package_installed present
  if package_installed absent || package_installed failed; then
    echo "FAIL: invalid dpkg query treated as installed" >&2
    exit 1
  fi
)

# A package takeover removes only known old shortcuts and exact copies.
# Preserve local edits and links to other tools for the operator to review.
(
  packaged() { [[ -e $1 ]]; }
  echo packaged > "$WORK/helper"
  cp "$WORK/helper" "$WORK/sdr-record"
  drop_shadow "$WORK/sdr-record" "$WORK/helper" >/dev/null
  [[ ! -e $WORK/sdr-record ]]
  ln -s /opt/sdr-box/scripts/record-iq.sh "$WORK/sdr-record"
  drop_shadow "$WORK/sdr-record" "$WORK/helper" >/dev/null
  [[ ! -L $WORK/sdr-record ]]
  ln -s /opt/sdr-box/scripts/local.sh "$WORK/sdr-check"
  if drop_shadow "$WORK/sdr-check" "$WORK/helper" >/dev/null; then exit 1; fi
  [[ -L $WORK/sdr-check ]]
  echo changed > "$WORK/override"
  if drop_shadow "$WORK/override" "$WORK/helper" >/dev/null; then exit 1; fi
  [[ $(<"$WORK/override") == changed ]]
)

cat > "$WORK/valid.conf" <<'EOF'
# Whitespace, both quote styles and inline comments are accepted.
SDR_DATA = '/srv/sdr-data'
IQ_RETENTION_DAYS=14
DECODED_RETENTION_DAYS="180"
SDR_OFFLOAD=auto # platform default
SDR_DISK_HINT=1
MIN_FREE_GB=20
CPU_PERFORMANCE=0
SDR_FIREWALL=1
SDR_ALLOWED_NETS="192.168.0.0/16 fd00::/8" # LANs
SDR_FIREWALL_PORTS='8073 8080 30200-30399'
SDR_SOAPYREMOTE_NETS="192.0.2.10/32 2001:db8::10/128"
SDR_OFFLOAD=0
EOF
load_sdr_box_conf "$WORK/valid.conf"
[[ $SDR_DATA == /srv/sdr-data ]]
[[ $IQ_RETENTION_DAYS == 14 && $DECODED_RETENTION_DAYS == 180 ]]
[[ $SDR_OFFLOAD == 0 && $SDR_DISK_HINT == 1 && $MIN_FREE_GB == 20 ]]
[[ $CPU_PERFORMANCE == 0 && $SDR_FIREWALL == 1 ]]
[[ $SDR_ALLOWED_NETS == "192.168.0.0/16 fd00::/8" ]]
[[ $SDR_FIREWALL_PORTS == "8073 8080 30200-30399" ]]
[[ $SDR_SOAPYREMOTE_NETS == "192.0.2.10/32 2001:db8::10/128" ]]

cat > "$WORK/code.conf" <<'EOF'
SDR_DATA=$(>/tmp/sdrbox-config-parser-executed)
EOF
rm -f /tmp/sdrbox-config-parser-executed
if load_sdr_box_conf "$WORK/code.conf" 2> "$WORK/code.err"; then
  echo "FAIL: shell expansion was accepted" >&2
  exit 1
fi
[[ ! -e /tmp/sdrbox-config-parser-executed ]]
grep -q "shell expansion is not valid" "$WORK/code.err"

cat > "$WORK/unknown.conf" <<'EOF'
BASH_ENV=/tmp/attacker
EOF
if load_sdr_box_conf "$WORK/unknown.conf" 2> "$WORK/unknown.err"; then
  echo "FAIL: unknown setting was accepted" >&2
  exit 1
fi
grep -q "unknown setting BASH_ENV" "$WORK/unknown.err"

cat > "$WORK/malformed.conf" <<'EOF'
SDR_ALLOWED_NETS="192.168.0.0/16" trailing
EOF
if load_sdr_box_conf "$WORK/malformed.conf" 2> "$WORK/malformed.err"; then
  echo "FAIL: malformed quoted assignment was accepted" >&2
  exit 1
fi
grep -q "text after quoted value" "$WORK/malformed.err"

cat > "$WORK/bad-firewall.conf" <<'EOF'
SDR_FIREWALL=perhaps
EOF
if load_sdr_box_conf "$WORK/bad-firewall.conf" 2> "$WORK/firewall.err"; then
  echo "FAIL: invalid firewall switch was accepted" >&2
  exit 1
fi
grep -q "SDR_FIREWALL must be 0 or 1" "$WORK/firewall.err"

cat > "$WORK/broad-soapy.conf" <<'EOF'
SDR_SOAPYREMOTE_NETS="192.168.50.0/24"
EOF
if load_sdr_box_conf "$WORK/broad-soapy.conf" 2> "$WORK/broad-soapy.err"; then
  echo "FAIL: a broad SoapyRemote network was accepted" >&2
  exit 1
fi
grep -q "exact IPv4 /32 or IPv6 /128" "$WORK/broad-soapy.err"

cat > "$WORK/no-soapy.conf" <<'EOF'
SDR_FIREWALL=1
SDR_SOAPYREMOTE_NETS=""
EOF
if SDR_BOX_CONF="$WORK/no-soapy.conf" "$REPO/scripts/soapyremote-guard.sh" --quiet --require-peer 2> "$WORK/no-soapy.err"; then
  echo "FAIL: SoapyRemote activation without a trusted peer was accepted" >&2
  exit 1
fi
grep -q "REFUSING SoapyRemote" "$WORK/no-soapy.err"

cat > "$WORK/exact-soapy.conf" <<'EOF'
SDR_FIREWALL=1
SDR_SOAPYREMOTE_NETS="192.0.2.10/32 2001:db8::10/128"
EOF
SDR_BOX_CONF="$WORK/exact-soapy.conf" "$REPO/scripts/soapyremote-guard.sh" --quiet --require-peer

# Isolated Python validation must not import an attacker-controlled module
# from an inherited root service environment.
mkdir "$WORK/pythonpath"
cat > "$WORK/pythonpath/ipaddress.py" <<EOF
from pathlib import Path
Path("$WORK/pythonpath-executed").touch()
raise RuntimeError("attacker-controlled module imported")
EOF
PYTHONPATH="$WORK/pythonpath" PYTHONHOME="$WORK/pythonpath" \
  SDR_BOX_CONF="$WORK/exact-soapy.conf" "$REPO/scripts/soapyremote-guard.sh" --quiet --require-peer
[[ ! -e $WORK/pythonpath-executed ]]

cat > "$WORK/firewall-off.conf" <<'EOF'
SDR_FIREWALL=0
SDR_SOAPYREMOTE_NETS="192.0.2.10/32"
EOF
if SDR_BOX_CONF="$WORK/firewall-off.conf" "$REPO/scripts/soapyremote-guard.sh" --quiet 2> "$WORK/firewall-off.err"; then
  echo "FAIL: SoapyRemote activation with its firewall disabled was accepted" >&2
  exit 1
fi
grep -q "SDR_FIREWALL is disabled" "$WORK/firewall-off.err"

# The actual root helper must stop before touching nftables when its file is
# invalid. A typo therefore cannot remove an already-active firewall table.
mkdir "$WORK/bin"
cat > "$WORK/bin/nft" <<EOF
#!/bin/sh
touch "$WORK/nft-was-called"
exit 0
EOF
chmod +x "$WORK/bin/nft"
if PATH="$WORK/bin:$PATH" SDR_BOX_CONF="$WORK/bad-firewall.conf" \
  "$REPO/scripts/firewall.sh" apply 2> "$WORK/helper.err"; then
  echo "FAIL: firewall helper accepted invalid configuration" >&2
  exit 1
fi
[[ ! -e $WORK/nft-was-called ]]
grep -q "SDR_FIREWALL must be 0 or 1" "$WORK/helper.err"

# Upgrade compatibility: old files commonly listed 55132 among broad web
# ports. The file remains valid, but that entry cannot grant LAN radio access.
cat > "$WORK/legacy-soapy.conf" <<'EOF'
SDR_FIREWALL=1
SDR_ALLOWED_NETS="192.168.0.0/16"
SDR_FIREWALL_PORTS="8080 55132"
EOF
SDR_BOX_CONF="$WORK/legacy-soapy.conf" "$REPO/scripts/firewall.sh" render > "$WORK/legacy.nft"
grep -q 'web_ports.*{ 8080 }' "$WORK/legacy.nft"
grep -q 'dport 55132 counter drop' "$WORK/legacy.nft"
if grep 'web_ports' "$WORK/legacy.nft" | grep 55132 >/dev/null; then
  echo "FAIL: legacy broad policy still grants port 55132" >&2
  exit 1
fi

SDR_BOX_CONF="$WORK/exact-soapy.conf" "$REPO/scripts/firewall.sh" render > "$WORK/exact.nft"
grep -q 'dport 55132 ip saddr { 192.0.2.10 } counter accept' "$WORK/exact.nft"
grep -q 'dport 55132 ip6 saddr { 2001:db8::10 } counter accept' "$WORK/exact.nft"
grep -q 'dport 55132 counter drop' "$WORK/exact.nft"

# Disabling or removing the table under a running server would expose 55132.
# The test-only flag can only force the conservative "active" result.
rm -f "$WORK/nft-was-called"
if PATH="$WORK/bin:$PATH" SDR_BOX_CONF="$WORK/firewall-off.conf" \
  SDRBOX_TEST_SOAPYREMOTE_ACTIVE=1 "$REPO/scripts/firewall.sh" apply 2> "$WORK/active-apply.err"; then
  echo "FAIL: firewall was disabled under active SoapyRemote" >&2
  exit 1
fi
[[ ! -e $WORK/nft-was-called ]]
grep -q 'stop the radio server first' "$WORK/active-apply.err"
if PATH="$WORK/bin:$PATH" SDR_BOX_CONF="$WORK/exact-soapy.conf" \
  SDRBOX_TEST_SOAPYREMOTE_ACTIVE=1 "$REPO/scripts/firewall.sh" remove 2> "$WORK/active-remove.err"; then
  echo "FAIL: firewall was removed under active SoapyRemote" >&2
  exit 1
fi
[[ ! -e $WORK/nft-was-called ]]
grep -q 'stop the radio server first' "$WORK/active-remove.err"

echo "configuration parser: safe and valid"
