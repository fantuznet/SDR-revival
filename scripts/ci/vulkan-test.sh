#!/usr/bin/env bash
# Build the sdrdsp-vulkan package, install it with sdrdsp in a clean Debian 13
# or Ubuntu 26.04 system (amd64 or arm64), check that the GPU path works on
# lavapipe (Mesa's software Vulkan: runners have no GPU) and that sdrdsp falls
# back to the CPU without it, then purge. Run as root in a throwaway container:
#
#   docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/vulkan-test.sh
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
  else fail "$what"; sed 's/^/    /' /tmp/check.out | tail -n 40; FAILS=$((FAILS + 1)); fi
}

detect_distro
info "Vulkan package test on $PRETTY_NAME ($(dpkg --print-architecture))"
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  make gcc libc6-dev libvulkan-dev glslang-tools mesa-vulkan-drivers vulkan-tools \
  python3-pytest python3-hypothesis python3-numpy python3-scipy >/tmp/apt.log 2>&1 || { tail -n 30 /tmp/apt.log; die "build tools"; }

info "Build: library self-test, then the packages"
check "C self-test on the first Vulkan device (lavapipe)" make -C "$REPO/native/vulkan" test
rm -rf "$REPO/native/vulkan/build"  # the tests below must use the installed library
"$REPO/scripts/build-debs.sh" --out /tmp/dist --vulkan
ARCH=$(dpkg --print-architecture)
VK_DEB=(/tmp/dist/sdrdsp-vulkan_*_"$ARCH".deb)
check "one sdrdsp-vulkan package for $ARCH" test "${#VK_DEB[@]}" -eq 1 -a -f "${VK_DEB[0]}"
check "it depends on libvulkan1 and this exact sdrdsp" bash -c \
  "dpkg-deb -f '${VK_DEB[0]}' Depends | grep -q 'libvulkan1' && dpkg-deb -f '${VK_DEB[0]}' Depends | grep -q 'sdrdsp (= '"

check "the library is stripped and fully RELRO (lintian clean)" bash -c "
  set -e
  dpkg-deb -x '${VK_DEB[0]}' /tmp/vkdeb
  ! readelf -S /tmp/vkdeb/usr/lib/sdrdsp/libsdrdsp-vk.so | grep -q '\.debug_'
  readelf -d /tmp/vkdeb/usr/lib/sdrdsp/libsdrdsp-vk.so | grep -q 'BIND_NOW'"
if [[ "${SDRBOX_LINTIAN:-1}" == 1 ]]; then
  apt-get install -y -qq --no-install-recommends lintian >/dev/null
  # Same suppressions as the other packages (scripts/ci/install-test.sh).
  check "lintian: no errors or warnings in sdrdsp-vulkan" lintian --fail-on error,warning --tag-display-limit 0 \
    --suppress-tags initial-upload-closes-no-bugs,changelog-file-missing-in-native-package,debian-changelog-file-missing-or-wrong-name \
    "${VK_DEB[0]}"
  sed 's/^/    /' /tmp/check.out | head -n 20
fi

info "apt install sdrdsp and sdrdsp-vulkan"
apt-get install -y -q /tmp/dist/sdrdsp_*_all.deb "${VK_DEB[0]}" >/tmp/apt.log 2>&1 \
  || { tail -n 40 /tmp/apt.log; die "apt install failed"; }
check "library installed" test -f /usr/lib/sdrdsp/libsdrdsp-vk.so
check "library links only the Vulkan loader and libc" bash -c \
  "! ldd /usr/lib/sdrdsp/libsdrdsp-vk.so | grep -q 'not found' && ldd /usr/lib/sdrdsp/libsdrdsp-vk.so | grep -q libvulkan.so.1"
check "vulkaninfo sees lavapipe" bash -c "vulkaninfo --summary 2>/dev/null | grep -qi llvmpipe"

cd /tmp  # import the installed sdrdsp, not the checkout
export SDRDSP_VULKAN_SOFTWARE=1
check "sdrdsp accel: GPU path matches the CPU on lavapipe" sdrdsp accel --require-gpu
sdrdsp accel || true
check "sdrdsp accel --json names the device" bash -c "sdrdsp accel --json --no-check | grep -q '\"selected\": {'"
check "...with its ids and memory, and the PCI/driver report" bash -c \
  "sdrdsp accel --json --no-check | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d[\"selected\"][\"vram\"] > 0 and \"gpus\" in d[\"hardware\"], d'"
check "sdrdsp accel --sweep runs" bash -c "sdrdsp accel --sweep | grep -q '^Sweep:'"
check "without software Vulkan, auto mode keeps the CPU path" bash -c \
  "SDRDSP_VULKAN_SOFTWARE=0 sdrdsp accel --no-check | grep -q 'GNU Radio per-channel filters'"
# The accel tests against the installed package: a copy of them outside the
# checkout, without conftest.py's path to the source tree.
mkdir -p /tmp/vktests
cp "$REPO/tests/test_accel.py" /tmp/vktests/
grep -v 'sys.path.insert' "$REPO/tests/conftest.py" > /tmp/vktests/conftest.py
check "tests on the installed package (GPU tests may not skip)" env SDRDSP_REQUIRE_VULKAN=1 \
  SDRDSP_VK_LIB=/usr/lib/sdrdsp/libsdrdsp-vk.so QT_QPA_PLATFORM=offscreen \
  python3 -m pytest -q -p no:cacheprovider /tmp/vktests
check "...and they used the installed sdrdsp" bash -c \
  "cd /tmp/vktests && python3 -c 'import sdrdsp; assert sdrdsp.__file__.startswith(\"/usr/lib/python3/dist-packages/\"), sdrdsp.__file__'"
check "multi-channel receiver runs its channelizer on Vulkan" bash -c "
  set -e
  python3 - <<'PY'
from pathlib import Path
from sdrdsp.testsignal import write_test_recording
write_test_recording(Path('/tmp/vk/a'), 'nbfm', seconds=0.5, rate=2.4e6, center=145e6, offset=-400e3, tone=700)
Path('/tmp/vk/rx.toml').write_text('''
[[receiver]]
device = \"file:/tmp/vk/a.sigmf-meta\"
  [[receiver.channel]]
  freq = \"144.6M\"
  mode = \"nbfm\"
  out = \"wav:/tmp/vk/s20.wav\"
  [[receiver.channel]]
  freq = \"145.1M\"
  mode = \"nbfm\"
  out = \"null\"
''')
PY
  sdrdsp multi /tmp/vk/rx.toml --accel vulkan 2>&1 | tee /dev/stderr | grep -q 'shared channelizer on vulkan'
  test -s /tmp/vk/s20.wav"

info "apt purge"
check "purge sdrdsp removes sdrdsp-vulkan too" apt-get purge -y -q sdrdsp
check "library gone" test ! -e /usr/lib/sdrdsp/libsdrdsp-vk.so
check "dpkg knows neither" bash -c '! dpkg -l sdrdsp sdrdsp-vulkan 2>/dev/null | grep -E "^(ii|rc)"'

[[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
ok "sdrdsp-vulkan works on $PRETTY_NAME ($ARCH)"
