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
check "panel=spi turns SPI on and loads the overlay (touch options from before on its end)" bash -c \
  "grep -qx dtparam=spi=on '$SDR_KIOSK_BOOT/config.txt' && grep -qx dtoverlay=piscreen,speed=24000000,rotate=90,invx,invy '$SDR_KIOSK_BOOT/config.txt' \
   && ! grep -q ili9881 '$SDR_KIOSK_BOOT/config.txt'"

printf 'panel=auto\n' >> "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot 2>/dev/null
check "back to panel=auto: the block is gone, config.txt as before" cmp "$W/config.orig" "$SDR_KIOSK_BOOT/config.txt"

# Every panel in the catalogue renders; its overlay line gets touch_params.
bad=""
while read -r name kind _; do
  [[ $name == spi || $name == custom ]] && continue
  printf 'kiosk=on\npanel=%s\ntouch_params=invx\n' "$name" > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
  out="$(setup --dry-run 2>&1)"
  if grep -q 'unknown panel' <<<"$out"; then bad+=" $name"; fi
  if [[ $kind == dsi || $kind == dpi || $kind == spi ]] && ! grep -qE '^dtoverlay=.*,invx$' <<<"$out"; then bad+=" $name(touch_params)"; fi
done < <("$K/sdr-kiosk" --list-panels)
check "every panel in panels.txt renders its config.txt lines" test -z "$bad"
[[ -z "$bad" ]] || echo "    panels: $bad"
check "the catalogue has the common kinds" bash -c \
  "'$K/sdr-kiosk' --list-panels | awk '{print \$2}' | sort -u | tr '\n' ' ' | grep -q 'auto custom dpi dsi hdmi spi'"

printf 'panel=no-such-panel\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
check "an unknown panel writes nothing and says so" bash -c \
  "'$K/sdr-kiosk-setup' --no-reboot 2>&1 | grep -q 'unknown panel=no-such-panel' && cmp '$W/config.orig' '$SDR_KIOSK_BOOT/config.txt'"

printf 'panel=custom\noverlays=vc4-kms-dsi-generic,hactive=800,vactive=480;goodix,interrupt=4\ntouch_params=invy\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "panel=custom writes each overlay, touch options on the last" bash -c \
  "grep -qx 'dtoverlay=vc4-kms-dsi-generic,hactive=800,vactive=480' '$SDR_KIOSK_BOOT/config.txt' && grep -qx 'dtoverlay=goodix,interrupt=4,invy' '$SDR_KIOSK_BOOT/config.txt'"

# HDMI panels: the mode goes on the kernel command line, forced on.
echo 'console=serial0,115200 console=tty1 root=PARTUUID=abc rootwait quiet' > "$SDR_KIOSK_BOOT/cmdline.txt"
cp "$SDR_KIOSK_BOOT/cmdline.txt" "$W/cmdline.orig"
printf 'panel=hdmi-1024x600\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "panel=hdmi-1024x600 forces the mode on HDMI-A-1, keeps the rest" bash -c \
  "grep -qx '$(cat "$W/cmdline.orig") video=HDMI-A-1:1024x600@60D' '$SDR_KIOSK_BOOT/cmdline.txt' && grep -qx hdmi_force_hotplug=1 '$SDR_KIOSK_BOOT/config.txt'"
printf 'panel=hdmi\nvideo_mode=800x480@60\noutput=HDMI-A-2\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "video_mode and output=HDMI-A-2 replace it" bash -c \
  "grep -qx '$(cat "$W/cmdline.orig") video=HDMI-A-2:800x480@60D' '$SDR_KIOSK_BOOT/cmdline.txt'"
printf 'panel=auto\noutput=auto\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "back to auto: cmdline.txt and config.txt as before" bash -c \
  "cmp '$W/cmdline.orig' '$SDR_KIOSK_BOOT/cmdline.txt' && cmp '$W/config.orig' '$SDR_KIOSK_BOOT/config.txt'"

# Touch that does not line up with the picture: a calibration rule.
export SDR_KIOSK_UDEV="$W/udev/71-sdr-kiosk-touch.rules"
printf 'touch_matrix=-1 0 1 0 1 0\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "touch_matrix writes a libinput calibration rule" \
  grep -q 'ENV{LIBINPUT_CALIBRATION_MATRIX}="-1 0 1 0 1 0"' "$SDR_KIOSK_UDEV"
printf 'touch_matrix=1 0 0 0 1 0; rm -rf /\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot 2>/dev/null
check "a bad matrix is refused, the last good one stays" \
  grep -q 'MATRIX}="-1 0 1 0 1 0"' "$SDR_KIOSK_UDEV"
printf 'touch_matrix=\n' > "$SDR_KIOSK_BOOT/sdrbox-kiosk.txt"
setup --no-reboot
check "touch_matrix= empty removes the rule" bash -c "! test -e '$SDR_KIOSK_UDEV'"
unset SDR_KIOSK_UDEV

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
mkdir -p "$SDR_KIOSK_SYS/class/drm/card1-HDMI-A-2"; echo connected > "$SDR_KIOSK_SYS/class/drm/card1-HDMI-A-2/status"
printf 'kiosk=on\n' > "$SDR_KIOSK_CONF"
check "a DSI panel and an HDMI screen: the panel shows the kiosk" bash -c "'$K/sdr-kiosk' --status | grep -qx 'shows on: DSI-1'"
printf 'kiosk=on\noutput=HDMI-A-2\n' > "$SDR_KIOSK_CONF"
check "output= picks another screen" bash -c "'$K/sdr-kiosk' --status | grep -qx 'shows on: HDMI-A-2'"
# Touch controllers, through a stand-in udevadm that reads each device's properties.
mkdir -p "$W/fakebin"
printf '#!/bin/sh\n# udevadm info -q property -p DEVICE\ncat "$5/props" 2>/dev/null\n' > "$W/fakebin/udevadm"; chmod +x "$W/fakebin/udevadm"
mkdir -p "$SDR_KIOSK_SYS/class/input/event3/device" "$SDR_KIOSK_SYS/class/input/event4/device"
printf 'ID_INPUT=1\nID_INPUT_TABLET=1\nID_BUS=usb\n' > "$SDR_KIOSK_SYS/class/input/event3/props"
echo "eGalax Inc. USB TouchController" > "$SDR_KIOSK_SYS/class/input/event3/device/name"
printf 'ID_INPUT=1\nID_INPUT_MOUSE=1\nID_BUS=usb\n' > "$SDR_KIOSK_SYS/class/input/event4/props"
echo "USB mouse" > "$SDR_KIOSK_SYS/class/input/event4/device/name"
printf 'kiosk=auto\n' > "$SDR_KIOSK_CONF"
check "kiosk=auto: a USB touch controller that reports as a tablet counts, a mouse does not" bash -c \
  "PATH='$W/fakebin':\$PATH '$K/sdr-kiosk' --status | grep -qx 'touch screens: eGalax Inc. USB TouchController' && PATH='$W/fakebin':\$PATH '$K/sdr-kiosk' --check"
rm -rf "$SDR_KIOSK_SYS/class/input/event3" "$SDR_KIOSK_SYS/class/drm/card1-HDMI-A-2"
printf 'kiosk=on\nmode=screensaver\nslides=map,decodes\ncontrol=0\ndim=22-6\n' > "$SDR_KIOSK_CONF"
check "address carries the settings, never the token" bash -c \
  "[[ \$('$K/sdr-kiosk' --print-url) == 'https://127.0.0.1:8080/kiosk?mode=screensaver&idle=120&slide=12&slides=map,decodes&control=0&dim=22-6&cursor=0' ]]"
echo 'abcdefgh12345678' > "$W/token"; chmod 0644 "$W/token"
printf 'kiosk=on\ntoken_file=%s\n' "$W/token" > "$SDR_KIOSK_CONF"
check "token passed to this box's page" bash -c "'$K/sdr-kiosk' --status | grep -qx 'token: passed from $W/token'"
printf 'kiosk=on\nurl=http://sdrbox2.local:8080/kiosk\n' > "$SDR_KIOSK_CONF"
check "this box's own token is not sent to another box" bash -c "'$K/sdr-kiosk' --status | grep -q '^token: not passed: url is another box'"
printf 'kiosk=on\nurl=http://sdrbox2.local:8080/kiosk\ntoken_file=%s\n' "$W/token" > "$SDR_KIOSK_CONF"
check "another box's token, when token_file names it" bash -c "'$K/sdr-kiosk' --status | grep -qx 'token: passed from $W/token'"
mkdir -p "$W/browser-bin" "$W/browser-home"
cat > "$W/browser-bin/chromium" <<'EOF'
#!/bin/sh
printf '%s\n' "$@" > "$SDR_BROWSER_ARGS"
EOF
chmod +x "$W/browser-bin/chromium"
printf 'kiosk=on\nbrowser=chromium\ntoken_file=%s\n' "$W/token" > "$SDR_KIOSK_CONF"
export SDR_BROWSER_ARGS="$W/browser.args"
check "Chromium argv never contains the dashboard token" bash -c \
  "HOME='$W/browser-home' PATH='$W/browser-bin':\$PATH SDR_KIOSK_PYTHON=/bin/false '$K/sdr-kiosk' --inside 2>'$W/browser.err' &&
   ! grep -F 'abcdefgh12345678' '$W/browser.args' && grep -q 'log in manually or use browser=webkit' '$W/browser.err'"
unset SDR_BROWSER_ARGS

# First boot can start the kiosk before sdrbox has generated its managed TLS
# certificate. The readiness loop must discover the certificate without a
# manual kiosk restart.
mkdir -p "$W/late-bin"
cat > "$W/late-bin/curl" <<'EOF'
#!/bin/sh
printf '%s\n' "$@" >> "$SDR_LATE_CURL_ARGS"
if [ ! -f "$SDR_LATE_CURL_STATE" ]; then
  : > "$SDR_LATE_CURL_STATE"
  printf '%s\n' certificate > "$SDR_LATE_CERT"
  exit 1
fi
case " $* " in
  *" --cacert $SDR_LATE_CERT "*) exit 0 ;;
  *) exit 2 ;;
esac
EOF
cat > "$W/late-bin/cage" <<'EOF'
#!/bin/sh
printf '%s\n' "$@" > "$SDR_LATE_CAGE_ARGS"
EOF
cat > "$W/late-bin/chromium" <<'EOF'
#!/bin/sh
exit 0
EOF
cat > "$W/late-bin/sleep" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$W/late-bin/"*
export SDR_LATE_CERT="$W/late.crt" SDR_LATE_CURL_STATE="$W/late.state"
export SDR_LATE_CURL_ARGS="$W/late-curl.args" SDR_LATE_CAGE_ARGS="$W/late-cage.args"
printf 'kiosk=on\nbrowser=chromium\ntls_ca_file=%s\n' "$SDR_LATE_CERT" > "$SDR_KIOSK_CONF"
check "readiness retry picks up a certificate provisioned after kiosk start" bash -c \
  "PATH='$W/late-bin':\$PATH SDR_KIOSK_PYTHON=/bin/false '$K/sdr-kiosk' &&
   grep -q -- '--cacert' '$SDR_LATE_CURL_ARGS' && test -s '$SDR_LATE_CAGE_ARGS'"
unset SDR_LATE_CERT SDR_LATE_CURL_STATE SDR_LATE_CURL_ARGS SDR_LATE_CAGE_ARGS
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
check "kiosk pins the local TLS certificate without a global bypass" bash -c \
  '! grep -q -- "--ignore-certificate-errors " /usr/lib/sdr-box/kiosk/sdr-kiosk &&
   grep -q -- "--ignore-certificate-errors-spki-list" /usr/lib/sdr-box/kiosk/sdr-kiosk &&
   grep -q -- "--cacert" /usr/lib/sdr-box/kiosk/sdr-kiosk'
check "settings in /etc/sdr-box/kiosk.conf" grep -qx 'kiosk=auto' /etc/sdr-box/kiosk.conf
check "kiosk service runs as sdr on tty7, enabled" bash -c \
  'grep -qx User=sdr /etc/systemd/system/sdr-kiosk.service && grep -qx TTYPath=/dev/tty7 /etc/systemd/system/sdr-kiosk.service \
   && test -L /etc/systemd/system/multi-user.target.wants/sdr-kiosk.service \
   && test -L /etc/systemd/system/multi-user.target.wants/sdr-kiosk-setup.service'
check "units pass systemd-analyze verify (no unknown or bad settings)" bash -c \
  '! systemd-analyze verify /etc/systemd/system/sdr-kiosk.service /etc/systemd/system/sdr-kiosk-setup.service 2>&1 \
     | grep -iE "unknown (key|section)|invalid|failed to parse"'
check "udev rule starts the kiosk when a touch screen or display appears" bash -c \
  "grep -q 'SYSTEMD_WANTS}+=\"sdr-kiosk.service\"' /etc/udev/rules.d/70-sdr-kiosk.rules \
   && { ! udevadm verify --help >/dev/null 2>&1 || udevadm verify /etc/udev/rules.d/70-sdr-kiosk.rules; }"
check "panel catalogue installed" bash -c "/usr/lib/sdr-box/kiosk/sdr-kiosk --list-panels | grep -q '^dsi7 '"
check "user sdr in group video" bash -c 'id -nG sdr | tr " " "\n" | grep -qx video'
check "status runs" /usr/lib/sdr-box/kiosk/sdr-kiosk --status
check "re-run keeps the settings" bash -c \
  "sed -i s/^idle=.*/idle=33/ /etc/sdr-box/kiosk.conf && '$REPO/scripts/07-kiosk.sh' install --user sdr && grep -qx idle=33 /etc/sdr-box/kiosk.conf"

# ------------------------------------------------------------------ 4. end to end
info "cage (headless) + sdr-kiosk-web open the kiosk page"
SITE="$W/site"; mkdir -p "$SITE/api" "$SITE/static"
# .html, so the stand-in server sends it as text/html like sdrbox does.
cp "$REPO/sdrbox/src/sdrbox/static/kiosk.html" "$SITE/kiosk.html"
# Serve the same shared scripts as the dashboard's /static mount.
cp "$REPO/sdrbox/src/sdrbox/static/"*.js "$SITE/static/"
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
check "the shared login helper loaded" grep -qE 'GET /static/login.js HTTP/[^ ]+" 200' "$W/http.log"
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
