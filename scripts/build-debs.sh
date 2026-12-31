#!/usr/bin/env bash
# Build the SDR box .deb packages into dist/:
#   sdr-box_<v>_all.deb   metapackage: drivers (config/packages/base.list),
#                         kernel blacklist, daily health-check timer
#   sdrbox_<v>_all.deb    controller, dashboard, systemd units, user `sdr`,
#                         udev access, first-boot setup, /etc/sdrbox/stations.yaml
#   sdrdsp_<v>_all.deb    GNU Radio command-line tools and flowgraphs
#   sdrdsp-vulkan_<v>_<arch>.deb
#                         optional GPU accelerator (native/vulkan), for this
#                         machine's architecture (amd64, arm64...)
#
# Usage: scripts/build-debs.sh [--out DIR] [--version-suffix SUFFIX] [--vulkan|--no-vulkan|--vulkan-only] [--install]
#   --out DIR              where the .deb files go (default: dist/ in the repo)
#   --version-suffix S     appended to the version, e.g. "~git20261212.abc1234"
#   --vulkan               sdrdsp-vulkan is required (fail without its build tools)
#   --no-vulkan            only the architecture-independent packages
#   --vulkan-only          only sdrdsp-vulkan (release builds, one per architecture)
#   --install              then apt install what was built (asks for sudo), from
#                          a copy in /tmp that apt's _apt user can read
#   By default sdrdsp-vulkan is built when its tools are installed:
#   make, cc, glslangValidator and the Vulkan headers
#   (apt install build-essential glslang-tools libvulkan-dev).
#
# Needs only dpkg-deb, gzip and coreutils, so it runs on any Debian or Ubuntu
# host (no debhelper or build-dependencies). The version comes from
# sdrbox/pyproject.toml. Builds are reproducible: file times are clamped to
# SOURCE_DATE_EPOCH (default: the last commit time), owners are root:root and
# file order is fixed, so two builds of one commit give identical files.
#
# Install: scripts/build-debs.sh --install selects only this build, even
# if dist/ contains other versions or a previous Vulkan build.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
# shellcheck source=lib.sh
source "$REPO/scripts/lib.sh"

OUT="$REPO/dist"; SUFFIX=""; VULKAN=auto; INSTALL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;
    --version-suffix) SUFFIX="$2"; shift 2 ;;
    --vulkan) VULKAN=yes; shift ;;
    --no-vulkan) VULKAN=no; shift ;;
    --vulkan-only) VULKAN=only; shift ;;
    --install) INSTALL=1; shift ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done
have dpkg-deb || die "dpkg-deb not found (apt install dpkg)"

MAINTAINER="Massimiliano Fantuzzi HB9GUS <7545138+fantuz@users.noreply.github.com>"
HOMEPAGE="https://github.com/fantuznet/sdr-revival"
PYTHON_SITE=usr/lib/python3/dist-packages

UPSTREAM=$(sed -nE 's/^version *= *"([^"]+)".*/\1/p' "$REPO/sdrbox/pyproject.toml" | head -n1)
[[ -n "$UPSTREAM" ]] || die "No version in sdrbox/pyproject.toml"
INIT=$(sed -nE 's/^__version__ *= *"([^"]+)".*/\1/p' "$REPO/sdrbox/src/sdrbox/__init__.py")
[[ "$INIT" == "$UPSTREAM" ]] || die "sdrbox/__init__.py says $INIT, pyproject.toml says $UPSTREAM"
# A build between releases gets the commit's time and hash in its version
# (0.10.0+git20261217.134512.ge1b094d: after 0.10.0, before 0.11.0), so
# `dpkg -l` and upgrades tell a fresh build of main from the release. The
# commit time (UTC) leads because it only grows on main; the older
# +gitN.gHASH (commits since the tag) went backwards when the tag arrived
# after the version bump, or between branches. A tagged checkout, a shallow
# clone without tags, or --version-suffix keep the plain version.
if [[ -z "$SUFFIX" ]] && desc=$(git -C "$REPO" describe --tags --long --match 'v[0-9]*' 2>/dev/null); then
  n=$(sed -E 's/.*-([0-9]+)-g[0-9a-f]+$/\1/' <<<"$desc"); h=$(sed -E 's/.*-g([0-9a-f]+)$/\1/' <<<"$desc")
  if [[ "$n" =~ ^[0-9]+$ && "$n" -gt 0 ]]; then
    t=$(TZ=UTC0 git -C "$REPO" log -1 --format=%cd --date=format-local:%Y%m%d.%H%M%S)
    SUFFIX="+git${t}.g${h}"
  fi
fi
VERSION="${UPSTREAM}${SUFFIX}"

if [[ -z "${SOURCE_DATE_EPOCH:-}" ]]; then
  SOURCE_DATE_EPOCH=$(git -C "$REPO" log -1 --format=%ct 2>/dev/null || stat -c %Y "$REPO/sdrbox/pyproject.toml")
fi
export SOURCE_DATE_EPOCH
COMMIT=$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
BUILD_DATE=$(LC_ALL=C date -u -d "@$SOURCE_DATE_EPOCH" -R)

umask 022
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"
BUILT=()

# Package names from a config/packages list, comma-separated, minus any given.
deps_from() { # deps_from <list> [exclude...]
  local list="$1"; shift
  local ex=" $* " out=() p
  while read -r p; do [[ "$ex" == *" $p "* ]] || out+=("$p"); done < <(pkglist "$list")
  local IFS=,; echo "${out[*]}" | sed 's/,/, /g'
}

# Firmware and FPGA "downloader" packages fetch from nuand.com at install time,
# and soapyremote-server is optional: recommended rather than required.
DOWNLOADERS="bladerf-firmware-fx3 bladerf-fpga-hostedx115"
BASE_DEPENDS=$(deps_from base $DOWNLOADERS soapyremote-server)
RECOMMENDS="${DOWNLOADERS// /, }, soapyremote-server, rtl-433, multimon-ng, direwolf, sox, chrony, nftables, uhubctl"
SUGGESTS="$(deps_from decoders rtl-433 multimon-ng direwolf sox), $(deps_from desktop), docker.io"

stage_doc() { # stage_doc <root> <package>
  local doc="$1/usr/share/doc/$2"
  install -d "$doc"
  install -m 0644 "$REPO/packaging/deb/copyright" "$doc/copyright"
  printf '%s (%s) unstable; urgency=medium\n\n  * Built by scripts/build-debs.sh from commit %s.\n\n -- %s  %s\n' \
    "$2" "$VERSION" "$COMMIT" "$MAINTAINER" "$BUILD_DATE" | gzip -9n > "$doc/changelog.gz"
}

copy_python() { # copy_python <src-dir> <dest-dir>: sources and data, no bytecode
  install -d "$2"
  (cd "$1" && find . -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -name '.*' -print0 | sort -z) |
    while IFS= read -r -d '' f; do install -D -m 0644 "$1/$f" "$2/$f"; done
}

build() { # build <package> <root> [arch]
  local pkg="$1" root="$2" arch="${3:-all}" ctl="$2/DEBIAN" f size
  install -d "$ctl"
  for f in postinst prerm postrm preinst; do
    [[ -f "$REPO/packaging/deb/$pkg/$f" ]] && install -m 0755 "$REPO/packaging/deb/$pkg/$f" "$ctl/$f"
  done
  if [[ -d "$root/etc" ]]; then
    (cd "$root" && find etc -type f | sort | sed 's|^|/|') > "$ctl/conffiles"
  fi
  (cd "$root" && find . -path ./DEBIAN -prune -o -type f -print0 | sort -z | xargs -0r md5sum | sed 's|  \./|  |') > "$ctl/md5sums"
  # Counted like dpkg-gencontrol: the same on every file system. apt takes one
  # version with two sizes for two packages and would offer the released one again.
  size=$(find "$root" -path "$ctl" -prune -o -printf '%y %s\n' |
    awk '{ n += $1 ~ /[fl]/ ? int(($2 + 1023) / 1024) : 1 } END { print n }')
  sed -e "s|@VERSION@|$VERSION|g" -e "s|@MAINTAINER@|$MAINTAINER|g" -e "s|@HOMEPAGE@|$HOMEPAGE|g" \
      -e "s|@INSTALLED_SIZE@|$size|g" -e "s|@BASE_DEPENDS@|$BASE_DEPENDS|g" \
      -e "s|@RECOMMENDS@|$RECOMMENDS|g" -e "s|@SUGGESTS@|$SUGGESTS|g" -e "s|@ARCH@|$arch|g" \
      "$REPO/packaging/deb/$pkg/control.in" > "$ctl/control"
  find "$root" -exec touch --no-dereference -d "@$SOURCE_DATE_EPOCH" {} +
  local deb="$OUT/${pkg}_${VERSION}_${arch}.deb"
  dpkg-deb --root-owner-group -Zxz --build "$root" "$deb" >/dev/null
  BUILT+=("$deb")
  ok "$(basename "$deb")  $(du -h "$deb" | cut -f1)"
}

vulkan_tools() { have make && have cc && have strip && have glslangValidator && [[ -f /usr/include/vulkan/vulkan.h ]]; }

# ------------------------------------------------------------ sdrdsp-vulkan
if [[ $VULKAN == yes || $VULKAN == only ]] || { [[ $VULKAN == auto ]] && vulkan_tools; }; then
  vulkan_tools || die "sdrdsp-vulkan needs make, cc, glslangValidator and libvulkan-dev (apt install build-essential glslang-tools libvulkan-dev)"
  ARCH=$(dpkg --print-architecture)
  VKB="$WORK/vk-build"
  # Same bytes from any checkout: no temporary paths in the debug info.
  # Hardened like a Debian build (full RELRO, stack protector, fortify), then
  # stripped as dh_strip does: lintian errors on an unstripped library.
  make -s -C "$REPO/native/vulkan" BUILD="$VKB" \
    CPPFLAGS="-D_FORTIFY_SOURCE=2" LDFLAGS="-Wl,-z,relro,-z,now" \
    CFLAGS="-O2 -g -fstack-protector-strong -ffile-prefix-map=$VKB=build -ffile-prefix-map=$REPO/=" >/dev/null
  R="$WORK/sdrdsp-vulkan"
  install -D -m 0644 "$VKB/libsdrdsp-vk.so" "$R/usr/lib/sdrdsp/libsdrdsp-vk.so"
  strip --strip-unneeded --remove-section=.comment --remove-section=.note "$R/usr/lib/sdrdsp/libsdrdsp-vk.so"
  stage_doc "$R" sdrdsp-vulkan
  build sdrdsp-vulkan "$R" "$ARCH"
elif [[ $VULKAN == auto ]]; then
  info "sdrdsp-vulkan skipped (no Vulkan build tools; apt install build-essential glslang-tools libvulkan-dev)"
fi
if [[ $VULKAN == only ]]; then exit 0; fi

# ------------------------------------------------------------------- sdrbox
R="$WORK/sdrbox"
copy_python "$REPO/sdrbox/src/sdrbox" "$R/$PYTHON_SITE/sdrbox"
# Which commit this package was built from (perf reports, `sdrbox doctor`).
printf '%s\n' "$COMMIT" > "$R/$PYTHON_SITE/sdrbox/BUILD_COMMIT"
DI="$R/$PYTHON_SITE/sdrbox-$UPSTREAM.dist-info"
install -d "$DI"
printf 'Metadata-Version: 2.1\nName: sdrbox\nVersion: %s\nSummary: %s\nHome-page: %s\nRequires-Python: >=3.11\nRequires-Dist: pyyaml>=6\nProvides-Extra: web\nRequires-Dist: fastapi>=0.110; extra == "web"\nRequires-Dist: uvicorn>=0.29; extra == "web"\n' \
  "$UPSTREAM" "$(sed -nE 's/^description *= *"([^"]+)".*/\1/p' "$REPO/sdrbox/pyproject.toml")" "$HOMEPAGE" > "$DI/METADATA"
printf '[console_scripts]\nsdrbox = sdrbox.cli:main\n' > "$DI/entry_points.txt"
printf 'sdrbox\n' > "$DI/top_level.txt"
printf 'debian\n' > "$DI/INSTALLER"
install -d "$R/usr/bin"
cat > "$R/usr/bin/sdrbox" <<'EOF'
#!/usr/bin/python3
import sys

from sdrbox.cli import main

sys.exit(main())
EOF
chmod 0755 "$R/usr/bin/sdrbox"
install -d "$R/usr/lib/sdr-box/scripts"
for s in lib.sh record-iq.sh 02-check-devices.sh firewall.sh soapyremote-guard.sh 08-nvidia.sh 09-sd-card.sh 13-voice-codecs.sh suite-restart.sh; do
  install -m 0755 "$REPO/scripts/$s" "$R/usr/lib/sdr-box/scripts/$s"
done
chmod 0644 "$R/usr/lib/sdr-box/scripts/lib.sh"
install -m 0644 "$REPO/scripts/direwolf-rx.conf" "$R/usr/lib/sdr-box/scripts/direwolf-rx.conf"
ln -s ../lib/sdr-box/scripts/record-iq.sh "$R/usr/bin/sdr-record"
ln -s ../lib/sdr-box/scripts/02-check-devices.sh "$R/usr/bin/sdr-check"
ln -s ../lib/sdr-box/scripts/09-sd-card.sh "$R/usr/bin/sdr-sd-card"
install -D -m 0644 "$REPO/systemd/sdrbox.service" "$R/usr/lib/systemd/system/sdrbox.service"
install -D -m 0644 "$REPO/systemd/sdrbox-firstboot.service" "$R/usr/lib/systemd/system/sdrbox-firstboot.service"
# Profiles applied at boot, and the external data disk (docs/storage-and-profiles.md).
for u in sdrbox-profile.service sdrbox-profile-packages.service sdr-box-storage@.service sdrbox-gpu.service \
         sdrbox-openwebrx-restart.path sdrbox-openwebrx-restart.service \
         sdrbox-suite-restart.path sdrbox-suite-restart.service sdrbox-find-radios.path \
         sdrbox-archive.socket sdrbox-archive@.service sdrbox-clean.service sdrbox-clean.timer; do
  install -D -m 0644 "$REPO/systemd/$u" "$R/usr/lib/systemd/system/$u"
done
install -D -m 0644 "$REPO/system/udev-61-sdr-box-storage.rules" "$R/usr/lib/udev/rules.d/61-sdr-box-storage.rules"
# Compressed swap in RAM, used when systemd-zram-generator is installed (Recommends).
install -D -m 0644 "$REPO/system/zram-sdr-box.conf" "$R/usr/lib/systemd/zram-generator.conf.d/50-sdr-box.conf"
# Socket buffer ceilings for network IQ streams, and the NVIDIA GPU settings
# applied at boot by sdrbox-gpu.service (docs/system-tuning.md, docs/nvidia.md).
install -D -m 0644 "$REPO/system/sysctl-sdr-box.conf" "$R/usr/lib/sysctl.d/60-sdr-box.conf"
install -D -m 0644 "$REPO/system/default-sdrbox-gpu" "$R/etc/default/sdrbox-gpu"
# Not enabled by the package: `sudo systemctl enable --now sdr-box-firewall sdrbox-backup.timer`
# (04-workstation.sh enables both). See docs/security.md.
install -D -m 0644 "$REPO/systemd/sdr-box-firewall.service" "$R/usr/lib/systemd/system/sdr-box-firewall.service"
install -D -m 0644 "$REPO/systemd/sdrbox-backup.service" "$R/usr/lib/systemd/system/sdrbox-backup.service"
install -D -m 0644 "$REPO/systemd/sdrbox-backup.timer" "$R/usr/lib/systemd/system/sdrbox-backup.timer"
install -D -m 0644 "$REPO/system/sysusers-sdrbox.conf" "$R/usr/lib/sysusers.d/sdrbox.conf"
install -D -m 0644 "$REPO/system/tmpfiles-sdrbox.conf" "$R/usr/lib/tmpfiles.d/sdrbox.conf"
# Data folders, log folder and USB tuning with the default retention from
# config/sdr-box.conf. 04-workstation.sh writes /etc/tmpfiles.d/sdr-box.conf
# from the same template with your settings, which replaces this file.
(
  # shellcheck source=../config/sdr-box.conf
  source "$REPO/config/sdr-box.conf"
  sed -e '1s|.*|# Installed by the sdrbox package; /etc/tmpfiles.d/sdr-box.conf (from 04-workstation.sh) replaces it.|' \
      -e "s|@SDR_DATA@|$SDR_DATA|g" -e "s|@IQ_RETENTION_DAYS@|$IQ_RETENTION_DAYS|g" \
      -e "s|@DECODED_RETENTION_DAYS@|$DECODED_RETENTION_DAYS|g" \
      "$REPO/system/tmpfiles-sdr-box.conf.in" > "$R/usr/lib/tmpfiles.d/sdr-box.conf"
)
install -D -m 0644 "$REPO/system/udev-60-sdr-box.rules" "$R/usr/lib/udev/rules.d/60-sdr-box.rules"
install -D -m 0644 "$REPO/system/logrotate-sdr-box" "$R/etc/logrotate.d/sdr-box"
install -D -m 0644 "$REPO/sdrbox/examples/stations.yaml" "$R/etc/sdrbox/stations.yaml"
install -D -m 0644 "$REPO/sdrbox/examples/stations.yaml" "$R/usr/share/sdrbox/stations.example.yaml"
# For updates with apt (docs/apt-repository.md). The source stays off until somebody
# copies it to /etc/apt/sources.list.d; the images do. The key follows package updates.
install -D -m 0644 "$REPO/packaging/apt/sdr-box-archive-keyring.asc" "$R/usr/share/keyrings/sdr-box-archive-keyring.asc"
install -D -m 0644 "$REPO/packaging/apt/sdr-box.sources" "$R/usr/share/sdrbox/sdr-box.sources"
stage_doc "$R" sdrbox
install -m 0644 "$REPO/sdrbox/README.md" "$R/usr/share/doc/sdrbox/README.md"
build sdrbox "$R"

# ------------------------------------------------------------------- sdrdsp
R="$WORK/sdrdsp"
copy_python "$REPO/sdrdsp" "$R/$PYTHON_SITE/sdrdsp"
install -d "$R/usr/bin"
cat > "$R/usr/bin/sdrdsp" <<'EOF'
#!/bin/sh
# TX band limits: $SDRDSP_TX_BANDS, else /etc/sdrdsp/tx-bands.toml, else built in.
if [ -z "${SDRDSP_TX_BANDS:-}" ] && [ -f /etc/sdrdsp/tx-bands.toml ]; then
  SDRDSP_TX_BANDS=/etc/sdrdsp/tx-bands.toml
  export SDRDSP_TX_BANDS
fi
exec /usr/bin/python3 -m sdrdsp "$@"
EOF
chmod 0755 "$R/usr/bin/sdrdsp"
install -d "$R/usr/share/sdrdsp/flowgraphs" "$R/usr/share/sdrdsp/examples"
install -m 0644 "$REPO"/gnuradio/flowgraphs/*.grc "$R/usr/share/sdrdsp/flowgraphs/"
install -m 0644 "$REPO/config/receivers.example.toml" "$REPO/config/tx-bands.example.toml" \
  "$REPO/config/sharing.example.toml" "$R/usr/share/sdrdsp/examples/"
stage_doc "$R" sdrdsp
install -m 0644 "$REPO/gnuradio/README.md" "$R/usr/share/doc/sdrdsp/README.md"
# VOLK profiled per CPU at boot, and the profile's path for shells and desktops
# (sdrdsp volk, docs/acceleration.md).
install -D -m 0644 "$REPO/systemd/sdrdsp-volk.service" "$R/usr/lib/systemd/system/sdrdsp-volk.service"
install -D -m 0644 "$REPO/system/profile-sdrdsp-volk.sh" "$R/etc/profile.d/sdrdsp-volk.sh"
install -D -m 0644 "$REPO/system/environment-sdrdsp-volk.conf" "$R/usr/lib/environment.d/60-sdrdsp-volk.conf"
build sdrdsp "$R"

# ------------------------------------------------------------------ sdr-box
R="$WORK/sdr-box"
install -D -m 0644 "$REPO/system/modprobe-sdr-box-blacklist.conf" "$R/usr/lib/modprobe.d/sdr-box-blacklist.conf"
install -D -m 0644 "$REPO/systemd/sdr-healthcheck.service" "$R/usr/lib/systemd/system/sdr-healthcheck.service"
install -D -m 0644 "$REPO/systemd/sdr-healthcheck.timer" "$R/usr/lib/systemd/system/sdr-healthcheck.timer"
stage_doc "$R" sdr-box
build sdr-box "$R"

if [[ $INSTALL == 1 ]]; then
  SUDO=(); [[ $EUID == 0 ]] || SUDO=(sudo)
  # _apt cannot read packages under a private home directory. Only copy
  # files produced in this run, including Vulkan only if actually built.
  STAGE=$(mktemp -d /tmp/sdr-box-debs.XXXXXX)
  trap 'rm -rf -- "$WORK" "$STAGE"' EXIT
  install -m 0644 "${BUILT[@]}" "$STAGE/"
  chmod 0755 "$STAGE"
  STAGED=("$STAGE"/*.deb)
  info "Installing ${STAGED[*]##*/}"
  note_downgrades "${STAGED[@]}"
  # This checkout's build is what was asked for, even if older than what is
  # installed (another branch, an older scheme): apt refuses that under -y.
  # KEEP_CONFFILES: an edited /etc/sdrbox/stations.yaml is kept, no prompt.
  "${SUDO[@]}" apt-get install -y --allow-downgrades "${KEEP_CONFFILES[@]}" "${STAGED[@]}"
  verify_installed_debs "${STAGED[@]}"
  if [[ ! -e /etc/sdrbox/openwebrx-login &&
        $(docker inspect -f '{{.State.Running}}' openwebrx 2>/dev/null) == true ]]; then
    info "OpenWebRX+ has no login for sdrbox, so freeing a radio restarts it and drops every listener. Create one: sudo ./scripts/12-openwebrx.sh"
  fi
  exit 0
fi
if [[ "$OUT" == "$REPO/dist" ]]; then
  info "Install with: $0 --install (or sudo apt install ${BUILT[*]})"
fi
