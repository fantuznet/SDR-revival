#!/usr/bin/env bash
# CI: the Raspberry Pi edge-node install (scripts/01-install.sh --edge) in a
# clean Debian 13 or Ubuntu 26.04 arm64 container, as image/pi/chroot-setup.sh
# runs it inside the Pi images. Run as root in a throwaway container:
#
#   docker run --rm --platform linux/arm64 -v "$PWD:/src" -w /src debian:trixie scripts/ci/edge-test.sh
#
# No radios are needed: device checks use --simulate.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
need_root
export DEBIAN_FRONTEND=noninteractive
FAILS=0
check() { # check <description> <command...>
  local what="$1"; shift
  if "$@" >/tmp/check.out 2>&1; then ok "$what"
  else fail "$what"; sed 's/^/    /' /tmp/check.out | tail -n 30; FAILS=$((FAILS + 1)); fi
}
detect_distro
info "Edge-node install test on $PRETTY_NAME ($(uname -m))"

# The image creates the login user before the packages, so does this test.
apt-get update -qq
# A Pi image has systemd; a bare container does not.
apt-get install -y -qq --no-install-recommends passwd systemd >/dev/null
id sdr >/dev/null 2>&1 || useradd -m -s /bin/bash sdr

# ADS-B, AIS/ACARS and the kiosk have their own CI jobs (and the Pi image
# build installs them); sdrdsp with GNU Radio and the decoders come here.
SKIP=adsb,ais-acars,kiosk
SDRBOX_YES=1 SDRBOX_USER=sdr "$REPO/scripts/01-install.sh" --edge --with-debs --skip-extras "$SKIP"

info "What the edge node has, and what it leaves out"
check "sdrbox installed" dpkg -s sdrbox
check "sdrdsp and GNU Radio (components.txt: sdrdsp is a Pi default)" \
  bash -c 'dpkg -s sdrdsp gnuradio >/dev/null && command -v sdrdsp && sdrdsp --help >/dev/null'
check "sdrdsp gadgets and experiments run" bash -c 'sdrdsp invent list >/dev/null && sdrdsp gadget --help >/dev/null'
check "no sdr-box metapackage (the PC set)" bash -c '! dpkg -l sdr-box 2>/dev/null | grep -q "^ii"'
check "the Pi's default components are installed" sdrbox extras check --platform pi --skip "$SKIP"
check "no Docker" bash -c '! command -v docker'
check "SoapySDRServer, rtl_433, direwolf, bladeRF-cli on PATH" \
  bash -c 'command -v SoapySDRServer && command -v rtl_433 && command -v direwolf && command -v bladeRF-cli'
check "SoapySDR modules for all four radios" \
  bash -c 'SoapySDRUtil --info | grep -q rtlsdr && SoapySDRUtil --info | grep -q airspy &&
           SoapySDRUtil --info | grep -q hackrf && SoapySDRUtil --info | grep -q bladerf'
check "sdr-soapyremote.service installed but disabled without an exact peer" bash -c \
  'test -f /etc/systemd/system/sdr-soapyremote.service && ! systemctl is-enabled --quiet sdr-soapyremote.service'
check "SoapyRemote stop/restart lifecycle is bound to its firewall" bash -c \
  'grep -qx "BindsTo=sdr-box-firewall.service" /etc/systemd/system/sdr-soapyremote.service &&
   grep -qx "PartOf=sdr-box-firewall.service" /etc/systemd/system/sdr-soapyremote.service'
check "SoapyRemote guard permits only local use with the default empty allowlist" \
  /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet
check "automatic activation refuses the default empty allowlist" bash -c \
  '! /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet --require-peer'
check "distribution SoapyRemote units disabled" bash -c \
  '! systemctl is-enabled --quiet soapyremote-server.service && ! systemctl is-enabled --quiet SoapySDRServer.service'
check "sdr-box firewall enabled" test -L /etc/systemd/system/multi-user.target.wants/sdr-box-firewall.service
check "usbfs limit lifted at boot" grep -q usbfs_memory_mb /etc/tmpfiles.d/sdr-edge.conf
check "socket buffers for SoapyRemote" test -f /etc/sysctl.d/60-sdr-soapyremote.conf
check "kernel driver blacklist" test -f /etc/modprobe.d/sdr-box-blacklist.conf
check "blacklist keeps the kernel Airspy driver off" grep -qx "blacklist airspy" /etc/modprobe.d/sdr-box-blacklist.conf
check "health-check timer enabled" test -L /etc/systemd/system/timers.target.wants/sdr-healthcheck.timer
check "user sdr in group plugdev" bash -c 'id -nG sdr | grep -qw plugdev'
check "first-boot unit present" test -f /usr/lib/systemd/system/sdrbox-firstboot.service
check "boot-time profile unit present" test -f /usr/lib/systemd/system/sdrbox-profile.service
check "data disk rule present" test -f /usr/lib/udev/rules.d/61-sdr-box-storage.rules
check "zram swap configured" test -f /usr/lib/systemd/zram-generator.conf.d/50-sdr-box.conf
if have systemd-analyze; then
  check "systemd-analyze verify sdr-soapyremote.service" \
    systemd-analyze verify /etc/systemd/system/sdr-soapyremote.service
fi

info "Deliberate SoapyRemote activation"
sed -i 's|^SDR_SOAPYREMOTE_NETS=.*|SDR_SOAPYREMOTE_NETS="192.0.2.10/32"|' /etc/sdr-box.conf
SDRBOX_YES=1 SDRBOX_USER=sdr "$REPO/scripts/01-install.sh" --edge --no-extras
check "exact peer lets a deliberate reinstall enable SoapyRemote" \
  systemctl is-enabled --quiet sdr-soapyremote.service
check "installed guard accepts the exact peer" \
  /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet --require-peer
check "01-install.sh --edge --check: nothing missing" \
  env SDRBOX_USER=sdr "$REPO/scripts/01-install.sh" --edge --with-debs --skip-extras "$SKIP" --check

info "Edge profile in sdrbox"
cat > /tmp/radios.yaml <<'EOF'
- {driver: rtlsdr, serial: "00000001", label: "Generic RTL2832U OEM :: 00000001"}
- {driver: rtlsdr, serial: "00000002", label: "NooElec NESDR :: 00000002"}
- {driver: rtlsdr, serial: "00000003", label: "RTL2838 :: 00000003"}
- {driver: airspy, serial: a7, label: "AirSpy R2"}
- {driver: bladerf, serial: b1, label: "bladeRF"}
EOF
for b in pi3 pi4; do
  check "setup on a $b: edge stations, no OpenWebRX+, wideband radios shared" bash -c "
    SDRBOX_BOARD=$b sdrbox --config /tmp/$b.yaml setup --yes --simulate /tmp/radios.yaml >/tmp/$b.out &&
    sdrbox --config /tmp/$b.yaml check && ! grep -q 'run: openwebrx' /tmp/$b.yaml &&
    grep -q 'airspy-shared' /tmp/$b.yaml && grep -q 'bladerf-shared' /tmp/$b.yaml"
  check "sdrbox board on a $b: the proposed stations fit" \
    env SDRBOX_BOARD=$b sdrbox --config /tmp/$b.yaml --simulate /tmp/radios.yaml board
done
check "a Pi 3 autostarts two RTL decoders, a Pi 4 three" bash -c \
  '! grep -q direwolf /tmp/pi3.yaml && grep -q direwolf /tmp/pi4.yaml'

echo
[[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
ok "All edge-node checks passed ($PRETTY_NAME)"
