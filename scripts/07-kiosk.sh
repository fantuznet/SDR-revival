#!/usr/bin/env bash
# Touch kiosk: the sdrbox dashboard full screen on a display attached to the
# box (Raspberry Pi 7" panel, HDMI or SPI touch screen, or any monitor), with
# an idle screensaver that cycles live data. Installs cage, a web view
# (WebKitGTK) and the kiosk service. The Raspberry Pi images have it built in. Safe to re-run.
# Details: docs/kiosk.md.
#
# Usage: sudo ./07-kiosk.sh [install] [--user NAME] [--browser auto|webkit|chromium|cog] [--no-enable]
#        sudo ./07-kiosk.sh remove     services and files off (settings kept)
#        ./07-kiosk.sh status          settings, screens, touch, service state
#        ./07-kiosk.sh --dry-run       what install would do
#   --user NAME   who runs the browser (default: SDRBOX_USER, the sudo caller)
#   --browser     auto/webkit: sdr-kiosk-web (WebKitGTK), the same everywhere;
#                 chromium: also install Chromium (Debian, Raspberry Pi OS) and use it
#   --no-enable   install only; sudo systemctl enable sdr-kiosk-setup sdr-kiosk later
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh
REPO="$(cd .. && pwd)"
LIB=/usr/lib/sdr-box/kiosk
CONF=/etc/sdr-box/kiosk.conf
UNITS=(sdr-kiosk-setup.service sdr-kiosk.service)

action=install; user=""; browser=auto; enable=1; dry=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    install|remove|status) action=$1 ;;
    --user) user="${2:?}"; shift ;;
    --browser) browser="${2:?}"; shift ;;
    --no-enable) enable=0 ;;
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^set -euo/{/^set -euo/d;s/^# \{0,1\}//;p}' "$0"; exit 0 ;;
    *) die "Unknown option $1 (see --help)" ;;
  esac
  shift
done
[[ "$browser" =~ ^(auto|webkit|chromium|cog)$ ]] || die "--browser must be auto, webkit, chromium or cog"
[[ -n "$user" ]] || user="$(target_user)"
[[ "$user" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$user" != root ]] || die "Bad --user: $user (not root)"
detect_distro

# Extra package for a browser other than the built-in web view.
browser_pkg() {
  case "$browser" in
    chromium)
      [[ $DISTRO != ubuntu ]] || die "Ubuntu's chromium is a snap; use --browser auto (WebKitGTK)"
      echo chromium ;;
    cog) echo cog ;;
  esac
}
booted() { [[ -d /run/systemd/system ]]; }

if [[ $action == status ]]; then
  if [[ -x $LIB/sdr-kiosk ]]; then "$LIB/sdr-kiosk" --status
  else echo "kiosk not installed (sudo $0 install)"; fi
  if booted; then
    for u in "${UNITS[@]}"; do
      printf '%-24s enabled: %-9s active: %s\n' "$u" "$(systemctl is-enabled "$u" 2>/dev/null || true)" "$(systemctl is-active "$u" 2>/dev/null || true)"
    done
  fi
  exit 0
fi

if [[ $action == remove ]]; then
  [[ $dry == 1 ]] && { echo "systemctl disable --now ${UNITS[*]}; rm $LIB and the units (keeps $CONF)"; exit 0; }
  need_root
  systemctl disable "${UNITS[@]}" >/dev/null 2>&1 || true
  booted && systemctl stop sdr-kiosk.service >/dev/null 2>&1 || true
  rm -f "${UNITS[@]/#//etc/systemd/system/}" /etc/udev/rules.d/70-sdr-kiosk.rules
  rm -rf "$LIB"
  booted && systemctl daemon-reload || true
  ok "kiosk removed (settings kept in $CONF)"
  exit 0
fi

pkgs=()
while read -r p; do pkgs+=("$p"); done < <(pkglist kiosk)
extra="$(browser_pkg)"; [[ -z "$extra" ]] || pkgs+=("$extra")
if [[ $dry == 1 ]]; then
  info "Dry run: nothing is changed"
  echo "apt-get install ${pkgs[*]}"
  echo "install $REPO/image/kiosk/{sdr-kiosk,sdr-kiosk-setup,sdr-kiosk-web,kiosk-common.sh,kiosk.conf,panels.txt} to $LIB"
  echo "install $CONF (if missing)"
  echo "install ${UNITS[*]} to /etc/systemd/system (User=$user), 70-sdr-kiosk.rules to /etc/udev/rules.d"
  echo "usermod -aG video,render,input $user"
  [[ $enable == 1 ]] && echo "systemctl enable ${UNITS[*]}"
  exit 0
fi
need_root
id "$user" >/dev/null 2>&1 || die "No user $user (--user NAME)"

info "Kiosk packages: ${pkgs[*]}"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# No recommends: chromium would pull in a desktop's worth of extras.
APT_EXTRA="--no-install-recommends" install_each "${pkgs[@]}"
have cage || die "cage did not install"
"${SDR_KIOSK_PYTHON:-/usr/bin/python3}" -c 'import gi; gi.require_version("WebKit2", "4.1"); gi.require_version("Gtk", "3.0")' \
  || die "WebKitGTK for Python did not install (python3-gi gir1.2-webkit2-4.1)"
[[ -z "$extra" ]] || have "$extra" || warn "$extra did not install; the kiosk uses the built-in web view"

info "Kiosk service for $user"
install -d -m 0755 "$LIB"
install -m 0755 "$REPO/image/kiosk/sdr-kiosk" "$REPO/image/kiosk/sdr-kiosk-setup" "$REPO/image/kiosk/sdr-kiosk-web" "$LIB/"
install -m 0644 "$REPO/image/kiosk/kiosk-common.sh" "$REPO/image/kiosk/kiosk.conf" "$REPO/image/kiosk/panels.txt" "$LIB/"
if [[ ! -f $CONF ]]; then
  install -D -m 0644 "$REPO/image/kiosk/kiosk.conf" "$CONF"
  [[ $browser == auto ]] || sed -i "s/^browser=.*/browser=$browser/" "$CONF"
  ok "settings in $CONF"
else
  ok "keeping the settings in $CONF"
fi
sed "s/@USER@/$user/" "$REPO/systemd/sdr-kiosk.service" > /etc/systemd/system/sdr-kiosk.service
install -m 0644 "$REPO/systemd/sdr-kiosk-setup.service" /etc/systemd/system/
# Start it when a touch screen or display shows up after boot.
install -D -m 0644 "$REPO/image/kiosk/70-sdr-kiosk.rules" /etc/udev/rules.d/70-sdr-kiosk.rules
chmod 0644 /etc/systemd/system/sdr-kiosk.service
for g in video render input; do
  getent group "$g" >/dev/null && usermod -aG "$g" "$user"
done
if [[ $enable == 1 ]]; then
  systemctl enable "${UNITS[@]}" >/dev/null 2>&1
  ok "enabled: it starts at boot when a touch screen is connected (kiosk=auto)"
fi
if booted; then
  systemctl daemon-reload || true
  udevadm control --reload-rules 2>/dev/null || true
fi
ok "kiosk installed; show it now with: sudo systemctl start sdr-kiosk (set kiosk=on first for a screen without touch)"
