#!/usr/bin/env bash
# CI: the touch kiosk (scripts/07-kiosk.sh, image/kiosk/) in a clean Debian 13
# or Ubuntu 26.04 container, as the Raspberry Pi images install it. Run as
# root in a throwaway container:
#
#   docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/kiosk-test.sh
#
# 1. sdr-kiosk-setup: boot-partition settings, config.txt block per panel,
#    bad values refused, one reboot per change at most.
# 2. sdr-kiosk --check / --print-url against a fake /sys.
# 3. 07-kiosk.sh install: packages, files, units.
# 4. End to end: cage (headless) with sdr-kiosk-web opens the kiosk page and
#    its script runs (the page's API calls reach a stand-in server).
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
info "Kiosk test on $PRETTY_NAME ($(uname -m))"
apt-get update -qq
apt-get install -y -qq --no-install-recommends passwd systemd python3 >/dev/null
K="$REPO/image/kiosk"
W="$(mktemp -d)"; chmod 0755 "$W"   # the sdr user runs cage in here

# ------------------------------------------------------------------ 1. setup
info "sdr-kiosk-setup"
export SDR_KIOSK_BOOT="$W/boot" SDR_KIOSK_STATE="$W/state" SDR_KIOSK_CONF="$W/etc/kiosk.conf"
mkdir -p "$SDR_KIOSK_BOOT" "$W/bin"
# A fake systemctl records the reboot instead of doing it.
printf '#!/bin/sh\necho "$@" >> %s/reboots\n' "$W" > "$W/bin/systemctl"; chmod +x "$W/bin/systemctl"
export PATH="$W/bin:$PATH"
printf '[all]\ndtoverlay=vc4-kms-v3d\ndisplay_auto_detect=1\n' > "$SDR_KIOSK_BOOT/config.txt"
cp "$SDR_KIOSK_BOOT/config.txt" "$W/config.orig"
install -m 0644 "$K/sdrbox-kiosk.txt" "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup() { "$K/sdr-kiosk-setup" "$@"; }
reboots() { [[ -f "$W/reboots" ]] && wc -l < "$W/reboots" || echo 0; }

check "boot file and kiosk.conf list the same settings" bash -c \
  "diff <(sed -n 's/^\([a-z_]*\)=.*/\1/p' '$K/kiosk.conf') <(sed -n 's/^#\([a-z_]*\)=.*/\1/p' '$K/sdrbox-kiosk.txt')"
setup
check "untouched boot file: config.txt unchanged, no reboot" bash -c \
  "cmp '$W/config.orig' '$SDR_KIOSK_BOOT/config.txt' && [[ \$(cat '$W/reboots' 2>/dev/null | wc -l) == 0 ]]"
check "kiosk.conf written from the boot file" grep -qx 'kiosk=auto' "$SDR_KIOSK_CONF"

cat >> "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt" <<'EOF'
kiosk=on
panel=dsi7-v2
touch_params=invx,invy
rotate=90
idle=45
url=http://sdrbox.local:8080/kiosk
dim=23-7
mode=$(touch /tmp/pwned)
spi_overlay=a;b
EOF
setup 2>"$W/setup.err"
check "panel=dsi7-v2 writes the Touch Display 2 overlay with touch options" \
  grep -qx 'dtoverlay=vc4-kms-dsi-ili9881-7inch,invx,invy' "$SDR_KIOSK_BOOT/config.txt"
check "the block turns auto-detection off after the distro's own line" bash -c \
  "tail -n 4 '$SDR_KIOSK_BOOT/config.txt' | grep -qx 'display_auto_detect=0'"
check "the rest of config.txt is kept, backup made" bash -c \
  "head -n 3 '$SDR_KIOSK_BOOT/config.txt' | cmp - '$W/config.orig' && test -f '$SDR_KIOSK_BOOT/config.txt.sdr-kiosk.bak'"
check "one reboot asked for" bash -c "[[ \$(wc -l < '$W/reboots') == 1 ]] && grep -q reboot '$W/reboots'"
check "settings taken: kiosk, rotate, idle, url, dim" bash -c \
  "grep -qx kiosk=on '$SDR_KIOSK_CONF' && grep -qx rotate=90 '$SDR_KIOSK_CONF' && grep -qx idle=45 '$SDR_KIOSK_CONF' \
   && grep -qx url=http://sdrbox.local:8080/kiosk '$SDR_KIOSK_CONF' && grep -qx dim=23-7 '$SDR_KIOSK_CONF'"
check "bad values refused and reported, never run" bash -c \
  "grep -qx mode=ui '$SDR_KIOSK_CONF' && grep -qx spi_overlay= '$SDR_KIOSK_CONF' && ! test -e /tmp/pwned \
   && grep -q 'bad value for mode' '$W/setup.err' && grep -q 'bad value for spi_overlay' '$W/setup.err'"
setup
check "same settings again: no change, no second reboot" bash -c "[[ \$(wc -l < '$W/reboots') == 1 ]]"
check "exactly one block" bash -c "[[ \$(grep -c '^# >>> sdr-box kiosk' '$SDR_KIOSK_BOOT/config.txt') == 1 ]]"

printf 'panel=spi\nspi_overlay=piscreen,speed=24000000,rotate=90\n' >> "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "panel=spi turns SPI on and loads the overlay" bash -c \
  "grep -qx dtparam=spi=on '$SDR_KIOSK_BOOT/config.txt' && grep -qx dtoverlay=piscreen,speed=24000000,rotate=90 '$SDR_KIOSK_BOOT/config.txt' \
   && ! grep -q ili9881 '$SDR_KIOSK_BOOT/config.txt'"

printf 'panel=auto\n' >> "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot 2>/dev/null
check "back to panel=auto: the block is gone, config.txt as before" cmp "$W/config.orig" "$SDR_KIOSK_BOOT/config.txt"

# A card that does not keep what was written must not reboot in a loop.
printf 'panel=dsi7\n' >> "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
before=$(reboots)
setup; cp "$W/config.orig" "$SDR_KIOSK_BOOT/config.txt"   # "lost" the write
setup
check "a lost write reboots once, not again" bash -c "[[ \$(wc -l < '$W/reboots') == $((before + 1)) ]]"
check "not a Pi (no config.txt): settings only, no error" bash -c \
  "rm -f '$SDR_KIOSK_BOOT/config.txt' && '$K/sdr-kiosk-setup'"

# ------------------------------------------------------------------ 2. launcher
info "sdr-kiosk --check / --print-url"
export SDR_KIOSK_SYS="$W/sys" SDR_KIOSK_WAIT=2
mkdir -p "$SDR_KIOSK_SYS/class/drm/card0-DSI-1" "$SDR_KIOSK_SYS/class/drm/card0-HDMI-A-1" "$SDR_KIOSK_SYS/class/input"
echo connected > "$SDR_KIOSK_SYS/class/drm/card0-DSI-1/status"
echo disconnected > "$SDR_KIOSK_SYS/class/drm/card0-HDMI-A-1/status"
printf 'kiosk=auto\n' > "$SDR_KIOSK_CONF"
check "kiosk=auto without a touch screen: does not start" bash -c "! '$K/sdr-kiosk' --check"
printf 'kiosk=off\n' > "$SDR_KIOSK_CONF"
check "kiosk=off: does not start" bash -c "! '$K/sdr-kiosk' --check"
printf 'kiosk=on\nmode=screensaver\nslides=map,decodes\ncontrol=0\ndim=22-6\n' > "$SDR_KIOSK_CONF"
check "kiosk=on: starts" "$K/sdr-kiosk" --check
check "address carries the settings, never the token" bash -c \
  "[[ \$('$K/sdr-kiosk' --print-url) == 'http://127.0.0.1:8080/kiosk?mode=screensaver&idle=120&slide=12&slides=map,decodes&control=0&dim=22-6&cursor=0' ]]"
echo 'abcdefgh12345678' > "$W/token"; chmod 0644 "$W/token"
printf 'kiosk=on\ntoken_file=%s\n' "$W/token" > "$SDR_KIOSK_CONF"
check "token passed to this box's page" bash -c "'$K/sdr-kiosk' --status | grep -qx 'token: passed from $W/token'"
printf 'kiosk=on\nurl=http://sdrbox2.local:8080/kiosk\n' > "$SDR_KIOSK_CONF"
check "this box's own token is not sent to another box" bash -c "'$K/sdr-kiosk' --status | grep -q '^token: not passed: url is another box'"
printf 'kiosk=on\nurl=http://sdrbox2.local:8080/kiosk\ntoken_file=%s\n' "$W/token" > "$SDR_KIOSK_CONF"
check "another box's token, when token_file names it" bash -c "'$K/sdr-kiosk' --status | grep -qx 'token: passed from $W/token'"
unset SDR_KIOSK_WAIT

# ------------------------------------------------------------------ 3. install
info "07-kiosk.sh install"
unset SDR_KIOSK_CONF SDR_KIOSK_SYS SDR_KIOSK_BOOT SDR_KIOSK_STATE
export PATH="${PATH#"$W/bin:"}"
id sdr >/dev/null 2>&1 || useradd -m -s /bin/bash sdr
rm -f /etc/sdr-box/kiosk.conf   # (a re-run on the same machine starts clean too)
"$REPO/scripts/07-kiosk.sh" --dry-run --user sdr > "$W/dry.txt"
check "dry run lists the packages" grep -q 'gir1.2-webkit2-4.1' "$W/dry.txt"
"$REPO/scripts/07-kiosk.sh" install --user sdr
check "cage and wlr-randr on PATH" bash -c 'command -v cage && command -v wlr-randr'
check "WebKitGTK for the distro's Python" /usr/bin/python3 -c \
  'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1"); from gi.repository import WebKit2'
check "kiosk files in /usr/lib/sdr-box/kiosk" bash -c \
  'for f in sdr-kiosk sdr-kiosk-setup sdr-kiosk-web; do test -x /usr/lib/sdr-box/kiosk/$f || exit 1; done; test -f /usr/lib/sdr-box/kiosk/kiosk-common.sh'
check "settings in /etc/sdr-box/kiosk.conf" grep -qx 'kiosk=auto' /etc/sdr-box/kiosk.conf
check "kiosk service runs as sdr on tty7, enabled" bash -c \
  'grep -qx User=sdr /etc/systemd/system/sdr-kiosk.service && grep -qx TTYPath=/dev/tty7 /etc/systemd/system/sdr-kiosk.service \
   && test -L /etc/systemd/system/multi-user.target.wants/sdr-kiosk.service \
   && test -L /etc/systemd/system/multi-user.target.wants/sdr-kiosk-setup.service'
check "units pass systemd-analyze verify (no unknown or bad settings)" bash -c \
  '! systemd-analyze verify /etc/systemd/system/sdr-kiosk.service /etc/systemd/system/sdr-kiosk-setup.service 2>&1 \
     | grep -iE "unknown (key|section)|invalid|failed to parse"'
check "user sdr in group video" bash -c 'id -nG sdr | tr " " "\n" | grep -qx video'
check "status runs" /usr/lib/sdr-box/kiosk/sdr-kiosk --status
check "re-run keeps the settings" bash -c \
  "sed -i s/^idle=.*/idle=33/ /etc/sdr-box/kiosk.conf && '$REPO/scripts/07-kiosk.sh' install --user sdr && grep -qx idle=33 /etc/sdr-box/kiosk.conf"

# ------------------------------------------------------------------ 4. end to end
info "cage (headless) + sdr-kiosk-web open the kiosk page"
SITE="$W/site"; mkdir -p "$SITE/api"
# .html, so the stand-in server sends it as text/html like sdrbox does.
cp "$REPO/sdrbox/src/sdrbox/static/kiosk.html" "$SITE/kiosk.html"
echo '{"required": false, "ok": true}' > "$SITE/api/auth"
port=18081
(cd "$SITE" && exec python3 -m http.server "$port" --bind 127.0.0.1) > "$W/http.log" 2>&1 &
http=$!
TOKEN=kiosktoken0123456789; echo "$TOKEN" > "$W/token"; chmod 0644 "$W/token"
printf 'kiosk=on\nurl=http://127.0.0.1:%s/kiosk.html\ntoken_file=%s\n' "$port" "$W/token" > /etc/sdr-box/kiosk.conf
run="$W/xdg"; install -d -m 0700 -o sdr "$run"
su sdr -s /bin/bash -c "export HOME=/home/sdr XDG_RUNTIME_DIR=$run WLR_BACKENDS=headless WLR_RENDERER=pixman \
  WLR_LIBINPUT_NO_DEVICES=1 LIBGL_ALWAYS_SOFTWARE=1; timeout 60 /usr/lib/sdr-box/kiosk/sdr-kiosk" > "$W/kiosk.log" 2>&1 &
kiosk=$!
for _ in $(seq 60); do grep -q 'GET /api/auth' "$W/http.log" && break; sleep 1; done
check "the page loaded and its script called /api/auth" grep -q 'GET /api/auth' "$W/http.log"
check "the page swapped the token for a login" grep -q 'POST /api/login' "$W/http.log"
check "the token is not on any command line" bash -c \
  "! grep -qsF -f '$W/token' /proc/[0-9]*/cmdline && pgrep -u sdr -f sdr-kiosk-web >/dev/null"
check "it went on to the status API" bash -c "sleep 3; grep -qE 'GET /api/(status|events|feed)' '$W/http.log'"
kill "$kiosk" 2>/dev/null || true; pkill -u sdr cage 2>/dev/null || true; kill "$http" 2>/dev/null || true
wait 2>/dev/null || true
if [[ $FAILS -gt 0 ]]; then
  echo "--- kiosk log"; tail -n 40 "$W/kiosk.log"; echo "--- http log"; tail -n 20 "$W/http.log"
fi

echo
[[ $FAILS -eq 0 ]] && ok "kiosk: all checks passed" || die "kiosk: $FAILS check(s) failed"
