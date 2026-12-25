#!/usr/bin/env bash
# Automatic security updates for a system nobody logs in to every week: the
# Raspberry Pi images, and what `sdrbox-live install` puts on a PC (the live
# session itself never runs them, image/live/files/sdr-box-live-generator).
# Runs as root inside the image, or on the Pi at its first boot.
#
# Security updates only: Debian's own default also takes the other changes of a
# point release. Ubuntu's default is its security archive already. Never a
# restart of the box by itself: a station may be recording.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
CONF="${SDRBOX_APT_CONF:-/etc/apt/apt.conf.d/52sdr-box-security-updates}"

command -v unattended-upgrade >/dev/null || apt-get install -y -q unattended-upgrades

{
  cat <<'CONF'
// Installed by the SDR box image (image/common/security-updates.sh).
// Off: sudo systemctl disable --now apt-daily-upgrade.timer
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";
CONF
  if grep -qE '^ID=(debian|raspbian)$' "${SDRBOX_OS_RELEASE:-/etc/os-release}"; then
    cat <<'CONF'
// Debian's security archive and nothing else.
#clear Unattended-Upgrade::Origins-Pattern;
Unattended-Upgrade::Origins-Pattern {
  "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
};
CONF
  fi
} > "$CONF"

# apt reads it, and says what this system will take.
[[ "$(apt-config dump APT::Periodic::Unattended-Upgrade)" == 'APT::Periodic::Unattended-Upgrade "1";' ]] ||
  { echo "FAIL: apt does not see $CONF" >&2; exit 1; }
echo "automatic security updates on, from:"
apt-config dump | grep -E '^Unattended-Upgrade::(Origins-Pattern|Allowed-Origins)::' | sed 's/^/  /'
