#!/usr/bin/env bash
# Install the SDR box packages in a clean Debian 13 or Ubuntu 26.04 system and
# check that they work, then purge them and check that nothing is left.
# Run as root in a throwaway container; CI runs it on every pull request:
#
#   docker run --rm -v "$PWD:/src" -w /src debian:trixie scripts/ci/install-test.sh
#   docker run --rm -v "$PWD:/src" -w /src ubuntu:26.04  scripts/ci/install-test.sh installer
#
# Modes:
#   debs       (default) build dist/*.deb, apt install them, check, purge
#   postrm     exercise managed/operator TLS purge policy only (no apt install)
#   installer  run scripts/01-install.sh --no-docker --no-gui --with-debs, check,
#              then 01-install.sh --check and uninstall.sh --packages
#   upgrade    install the previous packages, change config and state, upgrade
#              to this tree's packages, check nothing was lost. "Previous" is
#              the latest GitHub release (SDRBOX_PREVIOUS=latest, needs
#              network) or, with no release yet, this tree built as an older
#              version (SDRBOX_PREVIOUS=self, the default).
#
# No radios are needed: every check that talks to devices uses --simulate demo.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# shellcheck source=../lib.sh
source "$REPO/scripts/lib.sh"
need_root
export DEBIAN_FRONTEND=noninteractive
MODE="${1:-debs}"
PORT="${SDRBOX_TEST_PORT:-18080}"
FAILS=0

check() { # check <description> <command...>
  local what="$1"; shift
  if "$@" >/tmp/check.out 2>&1; then ok "$what"
  else fail "$what"; sed 's/^/    /' /tmp/check.out | tail -n 30; FAILS=$((FAILS + 1)); fi
}
absent() { [[ ! -e "$1" && ! -L "$1" ]]; }

postrm_tls_purge_test() (
  set -euo pipefail
  local root tls victim
  root=$(mktemp -d)
  trap 'rm -rf "$root"' EXIT
  tls="$root/etc/sdrbox/tls"

  # Exact material produced by `sdrbox certificate` is package-managed and is
  # removed on purge, including its otherwise-empty configuration directory.
  install -d -m 0755 "$root/etc/sdrbox"
  install -d -m 0750 "$tls"
  printf '%s\n' '{"key_spki_sha256":"00","managed_by":"sdrbox","version":1}' > "$tls/.sdrbox-managed-certificate.json"
  chmod 0600 "$tls/.sdrbox-managed-certificate.json"
  install -m 0644 /dev/null "$tls/server.crt"
  install -m 0640 /dev/null "$tls/server.key"
  install -m 0600 /dev/null "$tls/.sdrbox-certificate.lock"
  # So are the login token and the keys of paired boxes (docs/fleet.md).
  install -d -m 0755 "$root/etc/sdrbox/fleet"
  install -m 0640 /dev/null "$root/etc/sdrbox/token"
  install -m 0640 /dev/null "$root/etc/sdrbox/fleet.key"
  install -m 0640 /dev/null "$root/etc/sdrbox/transmitters.json"
  install -m 0640 /dev/null "$root/etc/sdrbox/fleet/attic.key"
  DPKG_ROOT="$root" sh "$REPO/packaging/deb/sdrbox/postrm" purge
  absent "$root/etc/sdrbox"

  # Markerless operator material is not package-owned and must survive.
  install -d -m 0755 "$root/etc/sdrbox"
  install -d -m 0750 "$tls"
  printf '%s\n' operator-certificate > "$tls/server.crt"
  printf '%s\n' operator-key > "$tls/server.key"
  chmod 0644 "$tls/server.crt"
  chmod 0640 "$tls/server.key"
  DPKG_ROOT="$root" sh "$REPO/packaging/deb/sdrbox/postrm" purge
  grep -qx operator-certificate "$tls/server.crt"
  grep -qx operator-key "$tls/server.key"

  # A marker symlink is never followed and cannot opt operator files into
  # deletion, even when its target contains otherwise-valid marker JSON.
  victim="$root/operator-marker"
  printf '%s\n' '{"managed_by":"sdrbox","version":1}' > "$victim"
  ln -s "$victim" "$tls/.sdrbox-managed-certificate.json"
  DPKG_ROOT="$root" sh "$REPO/packaging/deb/sdrbox/postrm" purge
  grep -qx operator-certificate "$tls/server.crt"
  grep -qx operator-key "$tls/server.key"
  test -f "$victim"
)

detect_distro
info "Install test ($MODE) on $PRETTY_NAME"

if [[ "$MODE" == postrm ]]; then
  check "postrm removes only marker-qualified managed TLS" postrm_tls_purge_test
  [[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
  ok "All postrm checks passed ($PRETTY_NAME)"
  exit 0
fi

# The radio firmware/FPGA packages download from nuand.com in their postinst;
# keep CI independent of that site in the package test.
no_downloaders() {
  local p
  for p in bladerf-firmware-fx3 bladerf-fpga-hostedx115; do
    apt-cache show "$p" >/dev/null 2>&1 && printf '%s- ' "$p"
  done
  return 0
}

case "$MODE" in
  debs)
    setup_repos
    "$REPO/scripts/build-debs.sh" --out "$REPO/dist"
    VERSION=$(dpkg-deb -f "$REPO"/dist/sdrbox_*_all.deb Version)
    info "apt install ./dist/*.deb"
    # shellcheck disable=SC2046  # word splitting of the exclusion list is wanted
    apt-get install -y -q "$REPO"/dist/sdr-box_*.deb "$REPO"/dist/sdrbox_*.deb \
      "$REPO"/dist/sdrdsp_*.deb $(no_downloaders) >/tmp/apt.log 2>&1 \
      || { tail -n 60 /tmp/apt.log; die "apt install failed"; }
    ok "apt install ($(grep -c '^Setting up' /tmp/apt.log) packages set up)"
    ;;
  installer)
    # Reproduce a reused checkout. This invalid old package must never
    # reach apt and must not be deleted to make the install succeed.
    mkdir -p "$REPO/dist"
    STALE=$(mktemp "$REPO/dist/sdrbox_0.8.0+XXXXXX_all.deb")
    printf 'old local build\n' >"$STALE"
    # ADS-B and AIS/ACARS have their own CI jobs (they build from source).
    SDRBOX_YES=1 "$REPO/scripts/01-install.sh" --no-docker --no-gui --with-debs --skip-extras adsb,ais-acars
    check "installer preserved prior packages" grep -qx 'old local build' "$STALE"
    rm -f -- "$STALE"
    VERSION=$(dpkg-deb -f "$REPO"/dist/sdrbox_*_all.deb Version)
    if [[ -e /usr/etc/Nuand/bladeRF/hostedx115.rbf ]]; then
      check "x115 FPGA image that keeps receiving, before the distribution's" bash -c \
        "sdrbox firmware install bladerf-hosted --size x115 --if-needed --dry-run | grep '^Nothing to do: /usr/etc/'"
    else warn "nuand.com did not answer: the x115 FPGA image was not checked"; fi
    check "blacklist installed by the sdr-box package" test -f /usr/lib/modprobe.d/sdr-box-blacklist.conf
    check "blacklist keeps the kernel Airspy and HackRF drivers off" \
      bash -c 'grep -qx "blacklist airspy" /usr/lib/modprobe.d/sdr-box-blacklist.conf && grep -qx "blacklist hackrf" /usr/lib/modprobe.d/sdr-box-blacklist.conf'
    check "health-check timer enabled" test -L /etc/systemd/system/timers.target.wants/sdr-healthcheck.timer
    check "rtl_test, hackrf_info, airspy_info, bladeRF-cli on PATH" \
      bash -c 'command -v rtl_test && command -v hackrf_info && command -v airspy_info && command -v bladeRF-cli'
    check "the PC's default components (components.txt) are installed" \
      sdrbox extras check --platform pc --skip adsb,ais-acars,desktop,openwebrx
    check "every extra decoder installed (both distros ship them)" \
      bash -c 'sdrbox extras list --json | python3 -c "import json,sys; r={c[\"id\"]: c for c in json.load(sys.stdin)[\"components\"]}; m=r[\"more-decoders\"]; print(m); sys.exit(m[\"state\"] != \"installed\")"'
    ;;
  upgrade)
    setup_repos
    apt-get install -y -qq --no-install-recommends curl ca-certificates jq >/dev/null
    PREV_DIR=/tmp/prev-debs; mkdir -p "$PREV_DIR"
    if [[ "${SDRBOX_PREVIOUS:-self}" == latest ]]; then
      api="https://api.github.com/repos/${GITHUB_REPOSITORY:-fantuznet/sdr-revival}/releases/latest"
      if urls=$(curl -fsSL --retry 5 --retry-all-errors "$api" | jq -r '.assets[].browser_download_url | select(endswith("_all.deb"))') \
         && [[ -n "$urls" ]]; then
        while read -r u; do curl -fsSL --retry 5 --retry-all-errors -o "$PREV_DIR/$(basename "$u")" "$u"; done <<<"$urls"
        info "Previous: latest release ($(basename "$(head -n1 <<<"$urls")"))"
      else
        warn "No release to upgrade from yet; using this tree built as an older version"
      fi
    fi
    if ! compgen -G "$PREV_DIR/sdrbox_*.deb" >/dev/null; then
      "$REPO/scripts/build-debs.sh" --out "$PREV_DIR" --version-suffix "~0prev"
    fi
    PREV_VERSION=$(dpkg-deb -f "$PREV_DIR"/sdrbox_*_all.deb Version)
    # shellcheck disable=SC2046
    apt-get install -y -q "$PREV_DIR"/sdr-box_*.deb "$PREV_DIR"/sdrbox_*.deb \
      "$PREV_DIR"/sdrdsp_*.deb $(no_downloaders) >/tmp/apt.log 2>&1 \
      || { tail -n 60 /tmp/apt.log; die "installing $PREV_VERSION failed"; }
    ok "installed previous version $PREV_VERSION"

    # What a person changes between versions: the stations file, state.
    sdrbox setup --firstboot --simulate demo >/dev/null
    echo "# edited by the admin" >> /etc/sdrbox/stations.yaml
    cp /etc/sdrbox/stations.yaml /tmp/stations.before
    echo kept > /var/lib/sdrbox/upgrade-marker

    # "+ci" sorts after a release of the same version (the tree right after a tag).
    "$REPO/scripts/build-debs.sh" --out "$REPO/dist" --version-suffix "+ci"
    VERSION=$(dpkg-deb -f "$REPO"/dist/sdrbox_*_all.deb Version)
    check "new version $VERSION sorts after $PREV_VERSION" dpkg --compare-versions "$VERSION" gt "$PREV_VERSION"
    # As on a box that was set up by hand and then follows docs/apt-repository.md:
    # both files from the repository, `apt upgrade` for the rest. The key is made here.
    apt-get install -y -qq --no-install-recommends gnupg >/dev/null
    export GNUPGHOME; GNUPGHOME=$(mktemp -d)
    gpg --batch --quiet --passphrase "" --quick-gen-key "CI" ed25519 sign never
    gpg --armor --export > /tmp/ci-key.asc
    install -D -t "/tmp/released/v${VERSION%%[~+]*}" "$REPO"/dist/*.deb
    APT_SIGNING_KEY=$(gpg --armor --export-secret-keys) python3 "$REPO/scripts/ci/apt_repo.py" build \
      --debs /tmp/released --public-key /tmp/ci-key.asc --out /tmp/website/apt
    python3 -m http.server --bind 127.0.0.1 --directory /tmp/website 18099 >/tmp/website.log 2>&1 &
    WEBSITE=$!
    SOURCE=/etc/apt/sources.list.d/sdr-box.sources
    KEYRING=/usr/share/keyrings/sdr-box-archive-keyring.asc
    curl -fsS --retry 10 --retry-connrefused -o "$KEYRING" http://127.0.0.1:18099/apt/sdr-box-archive-keyring.asc
    curl -fsS http://127.0.0.1:18099/apt/sdr-box.sources |
      sed 's|^URIs: .*|URIs: http://127.0.0.1:18099/apt|' > "$SOURCE"
    apt-get update -qq --error-on=any
    check "apt offers $VERSION from the repository" bash -c \
      "apt-cache policy sdrbox | grep -qx '  Candidate: $VERSION'"
    apt-get upgrade -y -q --with-new-pkgs -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
      >/tmp/apt.log 2>&1 || { tail -n 60 /tmp/apt.log; die "upgrade failed"; }
    kill "$WEBSITE"
    check "all three came along" bash -c \
      "[[ \$(dpkg-query -W -f='\${Version}\n' sdr-box sdrbox sdrdsp | sort -u) == '$VERSION' ]]"
    check "the package brings the project's key" cmp "$KEYRING" "$REPO/packaging/apt/sdr-box-archive-keyring.asc"
    check "the source of the package is the published one" cmp /usr/share/sdrbox/sdr-box.sources /tmp/website/apt/sdr-box.sources
    rm -f "$SOURCE"
    check "upgrade ran (dpkg: Unpacking over the old version)" grep -q "over (${PREV_VERSION})" /tmp/apt.log
    check "installed version is $VERSION" bash -c "[[ \$(dpkg-query -W -f='\${Version}' sdrbox) == '$VERSION' ]]"
    check "the admin's stations file survived" cmp /etc/sdrbox/stations.yaml /tmp/stations.before
    check "state in /var/lib/sdrbox survived" grep -qx kept /var/lib/sdrbox/upgrade-marker
    check "configured box stays configured" test -f /etc/sdrbox/.configured

    # Reinstalling a checkout whose build sorts lower than what is installed
    # (a build from another branch, an older version scheme) must still work:
    # build-debs.sh --install and 01-install.sh --with-debs allow downgrades.
    echo 'APT::Install-Recommends "false";' > /etc/apt/apt.conf.d/99ci-no-recommends  # no nuand.com downloads
    DOWN_DIR=$(mktemp -d)
    # A matching filename can survive a previous GPU-enabled build.
    STALE_GPU="$DOWN_DIR/sdrdsp-vulkan_${VERSION%+ci}~down_$(dpkg --print-architecture).deb"
    printf 'previous Vulkan build\n' >"$STALE_GPU"
    "$REPO/scripts/build-debs.sh" --out "$DOWN_DIR" --version-suffix "~down" --no-vulkan --install >/tmp/apt.log 2>&1 \
      || { tail -n 60 /tmp/apt.log; die "reinstalling an older-sorting build failed"; }
    rm -f /etc/apt/apt.conf.d/99ci-no-recommends
    check "no Vulkan install without a fresh build" grep -qx 'previous Vulkan build' "$STALE_GPU"
    DOWN_VERSION=$(dpkg-deb -f "$DOWN_DIR"/sdrbox_*_all.deb Version)
    check "an older-sorting build of this checkout installs over $VERSION" \
      bash -c "[[ \$(dpkg-query -W -f='\${Version}' sdrbox) == '$DOWN_VERSION' ]]"
    check "the installer said it was going back" grep -q "newer than this checkout's $DOWN_VERSION" /tmp/apt.log
    check "the admin's stations file survived going back" cmp /etc/sdrbox/stations.yaml /tmp/stations.before
    if (verify_installed_debs "$REPO"/dist/sdrbox_*_all.deb) >/tmp/version-mismatch.log 2>&1; then
      die "verified the wrong installed version after downgrade"
    fi
    check "version mismatch identifies installed build" grep -Fq "installed $DOWN_VERSION" /tmp/version-mismatch.log
    ;;
  *) die "Unknown mode: $MODE (debs, installer or upgrade)" ;;
esac

info "Files and users"
for f in /usr/bin/sdrbox /usr/bin/sdrdsp /usr/bin/sdr-record /usr/bin/sdr-check \
         /usr/lib/python3/dist-packages/sdrbox/cli.py /usr/lib/python3/dist-packages/sdrbox/static/index.html \
         /usr/lib/python3/dist-packages/sdrbox/hamlocal.py /usr/lib/python3/dist-packages/sdrbox/hamdownlinks.py \
         /usr/lib/python3/dist-packages/sdrbox/hamfeed.py /usr/lib/python3/dist-packages/sdrdsp/rfmap/hearham.py \
         /usr/lib/python3/dist-packages/sdrbox/static/hamwx.js \
         /usr/lib/python3/dist-packages/sdrbox/static/login.js /usr/lib/python3/dist-packages/sdrdsp/rfmap/repeaters.py \
         /usr/lib/python3/dist-packages/sdrbox/static/gnss.js /usr/lib/python3/dist-packages/sdrbox/static/rfmap.js \
         /usr/lib/python3/dist-packages/sdrbox/dmr.py /usr/lib/python3/dist-packages/sdrbox/static/dmr.js \
         /usr/lib/python3/dist-packages/sdrdsp/dmr/recording.py /usr/lib/python3/dist-packages/sdrdsp/dmr/networks.py \
         /usr/lib/python3/dist-packages/sdrbox/static/calls.js /usr/lib/python3/dist-packages/sdrdsp/calls/dmr.py \
         /usr/lib/sdr-box/scripts/13-voice-codecs.sh \
         /usr/lib/python3/dist-packages/sdrdsp/__main__.py /usr/lib/sdr-box/scripts/record-iq.sh /usr/lib/sdr-box/scripts/direwolf-rx.conf \
         /usr/lib/systemd/system/sdrbox.service /usr/lib/systemd/system/sdrbox-firstboot.service \
         /usr/lib/systemd/system/sdr-healthcheck.service /usr/lib/systemd/system/sdr-healthcheck.timer \
         /usr/lib/systemd/system/sdr-box-firewall.service /usr/lib/sdr-box/scripts/firewall.sh /usr/lib/sdr-box/scripts/soapyremote-guard.sh \
         /usr/lib/systemd/system/sdrbox-archive.socket /usr/lib/systemd/system/sdrbox-archive@.service \
         /usr/lib/systemd/system/sdrbox-backup.service /usr/lib/systemd/system/sdrbox-backup.timer \
         /usr/lib/systemd/system/sdrbox-profile.service /usr/lib/systemd/system/sdrbox-profile-packages.service \
         /usr/lib/systemd/system/sdr-box-storage@.service /usr/lib/udev/rules.d/61-sdr-box-storage.rules \
         /usr/lib/systemd/zram-generator.conf.d/50-sdr-box.conf \
         /usr/lib/systemd/system/sdrbox-openwebrx-restart.path /usr/lib/systemd/system/sdrbox-openwebrx-restart.service \
         /usr/lib/systemd/system/sdrbox-suite-restart.path /usr/lib/systemd/system/sdrbox-suite-restart.service /usr/lib/sdr-box/scripts/suite-restart.sh \
         /usr/lib/systemd/system/sdrbox-find-radios.path \
         /usr/lib/systemd/system/sdrbox-gpu.service /usr/lib/sysctl.d/60-sdr-box.conf /etc/default/sdrbox-gpu \
         /usr/lib/systemd/system/sdrbox-clean.service /usr/lib/systemd/system/sdrbox-clean.timer \
         /usr/lib/sysusers.d/sdrbox.conf /usr/lib/tmpfiles.d/sdrbox.conf /usr/lib/tmpfiles.d/sdr-box.conf \
         /usr/lib/udev/rules.d/60-sdr-box.rules /usr/lib/modprobe.d/sdr-box-blacklist.conf \
         /etc/sdrbox/stations.yaml /etc/logrotate.d/sdr-box /usr/share/sdrdsp/flowgraphs/record_sigmf.grc; do
  check "$f" test -e "$f"
done
check "stations.yaml is a conffile" grep -qx /etc/sdrbox/stations.yaml /var/lib/dpkg/info/sdrbox.conffiles
check "user sdr exists, in group plugdev" bash -c 'id -nG sdr | grep -qw plugdev'
check "/var/lib/sdrbox owned by sdr" bash -c '[[ $(stat -c %U /var/lib/sdrbox) == sdr ]]'
check "profile spool is private and root-owned" \
  bash -c '[[ $(stat -c %U:%G:%a /var/lib/sdrbox-profile) == root:root:700 ]]'
check "/var/log/sdr-box and /srv/sdr/decoded writable by group plugdev" \
  bash -c '[[ $(stat -c %G:%a /var/log/sdr-box) == plugdev:2775 && $(stat -c %G /srv/sdr/decoded) == plugdev ]]'
check "a root-only health.log becomes 0664 group plugdev (tmpfiles z)" \
  bash -c 'install -m 0600 /dev/null /var/log/sdr-box/health.log && systemd-tmpfiles --create sdr-box.conf >/dev/null 2>&1; [[ $(stat -c %G:%a /var/log/sdr-box/health.log) == plugdev:664 ]]'
check "logrotate accepts the group-writable log folder" \
  bash -c '! command -v logrotate >/dev/null || ! logrotate -d /etc/logrotate.d/sdr-box 2>&1 | grep -q "insecure permissions"'
if [[ "$MODE" == upgrade ]]; then
  # Configured before the upgrade: the first-boot unit stays inert because
  # /etc/sdrbox/.configured exists (checked above).
  check "first-boot unit skips a configured box" \
    grep -q '^ConditionPathExists=!/etc/sdrbox/.configured' /usr/lib/systemd/system/sdrbox-firstboot.service
else
  check "firstboot unit enabled, sdrbox.service waits for it" \
    bash -c 'test -L /etc/systemd/system/multi-user.target.wants/sdrbox-firstboot.service &&
             ! test -e /etc/systemd/system/multi-user.target.wants/sdrbox.service'
fi
check "OpenWebRX+ folder writable by group plugdev, restart unit enabled" \
  bash -c 'install -d -m 0755 /var/lib/openwebrx && chown root:root /var/lib/openwebrx && systemd-tmpfiles --create sdrbox.conf >/dev/null 2>&1; [[ $(stat -c %G:%a /var/lib/openwebrx) == plugdev:2775 ]] &&
           test -L /etc/systemd/system/multi-user.target.wants/sdrbox-openwebrx-restart.path &&
           test -L /etc/systemd/system/multi-user.target.wants/sdrbox-suite-restart.path &&
           test -L /etc/systemd/system/multi-user.target.wants/sdrbox-find-radios.path'
check "restart requests work without a reboot: postinst starts the path units" \
  bash -c 'grep -q "deb-systemd-invoke start .sdrbox-openwebrx-restart.path. .sdrbox-suite-restart.path. .sdrbox-find-radios.path." /var/lib/dpkg/info/sdrbox.postinst &&
           { ! test -d /run/systemd/system ||
             { systemctl is-active --quiet sdrbox-openwebrx-restart.path && systemctl is-active --quiet sdrbox-suite-restart.path &&
               systemctl is-active --quiet sdrbox-find-radios.path; }; }'
check "boot-time profile units enabled" \
  bash -c 'test -L /etc/systemd/system/multi-user.target.wants/sdrbox-profile.service &&
           test -L /etc/systemd/system/multi-user.target.wants/sdrbox-profile-packages.service'
check "sdrbox profile export + show (no secrets inside)" bash -c \
  'sdrbox profile export /tmp/p.tar.gz >/dev/null && sdrbox profile show /tmp/p.tar.gz | grep -q "^name:" &&
   ! tar tzf /tmp/p.tar.gz | grep -q "/token$"'
check "housekeeping timer enabled" test -L /etc/systemd/system/timers.target.wants/sdrbox-clean.timer
check "sdrbox clean hands a root-made cache back to sdr" bash -c \
  'install -d -o root -g root /var/lib/sdrbox/context && touch /var/lib/sdrbox/context/x &&
   sdrbox clean >/dev/null; rc=$?; [[ ( $rc == 0 || $rc == 3 ) && $(stat -c %U /var/lib/sdrbox/context/x) == sdr ]] &&
   sdrbox clean --last | grep -q owners_fixed'
check "sdrbox storage status" sdrbox storage status
check "GPU unit enabled, inert without NVIDIA's driver" bash -c \
  'test -L /etc/systemd/system/multi-user.target.wants/sdrbox-gpu.service &&
   grep -q "^ConditionPathExists=/usr/bin/nvidia-smi" /usr/lib/systemd/system/sdrbox-gpu.service'
check "sdrbox gpu status without a GPU" bash -c 'sdrbox gpu status | grep -q "No NVIDIA GPU"'
check "sdrbox tune lists the limits" bash -c 'sdrbox tune | grep -q usbfs && sdrbox tune --json | python3 -c "import json,sys; assert len(json.load(sys.stdin)) >= 10"'
check "sdrbox.service limits" grep -q '^LimitNOFILE=65536' /usr/lib/systemd/system/sdrbox.service
check "sdrbox.service keeps a hardware-compatible security sandbox" \
  bash -c 'unit=/usr/lib/systemd/system/sdrbox.service
           for setting in NoNewPrivileges=yes ProtectSystem=full ProtectKernelTunables=yes ProtectKernelModules=yes ProtectControlGroups=yes ProtectClock=yes ProtectHostname=yes RestrictSUIDSGID=yes LockPersonality=yes; do
             grep -qx "$setting" "$unit" || exit 1
           done
           grep -qx "ReadWritePaths=/etc/sdrbox" "$unit" &&
           grep -q "^UnsetEnvironment=.*LD_PRELOAD.*PYTHONPATH" "$unit"'
check "sdrbox.service prepares token and TLS before its HTTPS LAN listener" \
  bash -c 'unit=/usr/lib/systemd/system/sdrbox.service
           grep -qx "ExecStartPre=+/usr/bin/sdrbox token --if-missing --quiet" "$unit" &&
           grep -qx "ExecStartPre=+/usr/bin/sdrbox certificate --if-missing --quiet" "$unit" &&
           grep -q -- "--ssl-certfile /etc/sdrbox/tls/server.crt --ssl-keyfile /etc/sdrbox/tls/server.key" "$unit" &&
           id -nG sdr | grep -qw sdrbox-tls'
check "python bytecode compiled" test -d /usr/lib/python3/dist-packages/sdrbox/__pycache__

info "Commands"
check "sdrbox --version = $VERSION" bash -c "sdrbox --version | grep -qx 'sdrbox ${VERSION%%[~+]*}'"
check "importlib.metadata sees sdrbox" python3 -c 'import importlib.metadata as m; print(m.version("sdrbox"))'
check "sdrbox check (packaged example config)" sdrbox check
check "sdrbox --simulate demo status" sdrbox --simulate demo status
check "sdrbox --simulate demo devices" sdrbox --simulate demo devices
check "sdr-record prints its usage" bash -c 'sdr-record 2>&1 | grep -q "Usage: sdr-record"'
check "sdrdsp --help" sdrdsp --help
check "VOLK unit enabled, profile path for shells" bash -c \
  'test -L /etc/systemd/system/multi-user.target.wants/sdrdsp-volk.service &&
   test -f /etc/profile.d/sdrdsp-volk.sh && test -f /usr/lib/environment.d/60-sdrdsp-volk.conf'
check "sdrdsp volk profile (quick) writes this CPU's profile and the current link" bash -c \
  'sdrdsp volk profile --iterations 5 --link && sdrdsp volk status &&
   test -f /var/lib/sdrdsp/volk/current/volk/volk_config'
check "sdrdsp cpu reports the CPU level and VOLK" bash -c \
  'sdrdsp cpu --json --no-gpu | python3 -c "import json,sys; r=json.load(sys.stdin); assert r[\"cpu\"][\"level\"] and r[\"volk\"][\"profiled\"]"'
check "sdrdsp testsignal (GNU Radio, no radio)" sdrdsp testsignal /tmp/sdrdsp-test --seconds 1
check "sdrdsp invent demo all (inventions, numpy only)" sdrdsp invent demo all
check "sdrdsp hub sources" sdrdsp hub sources
check "sharing example installed" test -f /usr/share/sdrdsp/examples/sharing.example.toml
check "sdrbox bench --simulate demo: every radio PASS" \
  bash -c 'sdrbox --simulate demo bench --seconds 1 --carrier 100.1M --report-dir /tmp/bench | grep -q "Overall: \*\*PASS\*\*" && ls /tmp/bench/bench-*.json'
check "sdrbox backup and restore round trip" \
  bash -c 'sdrbox backup -o /tmp/sdrbox-backup.tar.gz && sdrbox restore /tmp/sdrbox-backup.tar.gz --root /tmp/restored &&
           cmp /etc/sdrbox/stations.yaml /tmp/restored/etc/sdrbox/stations.yaml &&
           [[ $(stat -c %a /tmp/sdrbox-backup.tar.gz) == 600 ]]'
check "firewall.sh renders the nftables table" \
  bash -c '/usr/lib/sdr-box/scripts/firewall.sh render | grep -q "hook prerouting priority -150"'
check "packaged firewall keeps SoapyRemote loopback-only by default" \
  bash -c '/usr/lib/sdr-box/scripts/firewall.sh render | grep -q "dport 55132 counter drop"'
check "firewall service drops loader, Python and shell injection variables" \
  grep -q '^UnsetEnvironment=.*LD_PRELOAD.*LD_AUDIT.*PYTHONPATH.*BASH_ENV.*GCONV_PATH' \
  /usr/lib/systemd/system/sdr-box-firewall.service
check "firewall service retains only the capability needed for nftables" \
  bash -c 'unit=/usr/lib/systemd/system/sdr-box-firewall.service
           for setting in NoNewPrivileges=yes CapabilityBoundingSet=CAP_NET_ADMIN ProtectSystem=strict ProtectKernelTunables=yes ProtectKernelModules=yes ProtectControlGroups=yes ProtectClock=yes ProtectHostname=yes RestrictSUIDSGID=yes LockPersonality=yes; do
             grep -qx "$setting" "$unit" || exit 1
           done'
check "package upgrades disable legacy unguarded SoapyRemote units" \
  bash -c 'grep -q "BindsTo=sdr-box-firewall.service" /var/lib/dpkg/info/sdrbox.postinst &&
           grep -q "disabled legacy unguarded" /var/lib/dpkg/info/sdrbox.postinst'
check "PC package always disables both distribution SoapyRemote unit names" \
  bash -c 'grep -q "disable soapyremote-server.service SoapySDRServer.service" /var/lib/dpkg/info/sdr-box.postinst &&
           ! systemctl is-enabled --quiet soapyremote-server.service 2>/dev/null &&
           ! systemctl is-enabled --quiet SoapySDRServer.service 2>/dev/null'
check "SoapyRemote lifecycle is bound to its firewall" \
  bash -c 'unit=/etc/systemd/system/sdr-soapyremote.service
           test -f "$unit" || unit=/usr/lib/systemd/system/sdr-soapyremote.service
           test ! -f "$unit" || { grep -qx "BindsTo=sdr-box-firewall.service" "$unit" && grep -qx "PartOf=sdr-box-firewall.service" "$unit"; }'

if [[ "$MODE" != upgrade ]]; then  # the upgraded box is configured already
info "First-boot wizard"
check "sdrbox setup --yes --simulate demo writes a valid file" \
  bash -c 'sdrbox --config /tmp/setup.yaml setup --yes --simulate demo && sdrbox --config /tmp/setup.yaml check'
check "setup over /etc/sdrbox/stations.yaml shows a diff and keeps a backup" \
  bash -c 'sdrbox setup --yes --simulate demo --xb200 --no-spyverter | grep -q "^Changes:" &&
           ls /etc/sdrbox/stations.yaml.*.bak && sdrbox check'
check "setup --firstboot marks the box configured" \
  bash -c 'sdrbox setup --firstboot --simulate demo; test -f /etc/sdrbox/.configured'
check "setup --firstboot does nothing the second time" \
  bash -c 'sdrbox setup --firstboot --simulate demo | grep -q "Already configured"'
fi

info "systemd units"
if have systemd-analyze; then
  # Units that start other programs need them on PATH (docker is optional).
  check "systemd-analyze verify" systemd-analyze verify \
    /usr/lib/systemd/system/sdrbox.service /usr/lib/systemd/system/sdrbox-firstboot.service \
    /usr/lib/systemd/system/sdr-healthcheck.timer /usr/lib/systemd/system/sdr-box-firewall.service \
    /usr/lib/systemd/system/sdrbox-backup.timer /usr/lib/systemd/system/sdrbox-archive.socket \
    /usr/lib/systemd/system/sdrbox-archive@.service
else
  warn "systemd-analyze not installed; unit check skipped"
fi

check "private dashboard backup service starts disabled" \
  absent /etc/systemd/system/sockets.target.wants/sdrbox-archive.socket
check "installed archive worker serves only metadata to the sdr account" \
  /usr/bin/python3 -I "$REPO/scripts/ci/backup-service-test.py"

info "Dashboard (as user sdr, --simulate demo)"
runuser -u sdr -- sdrbox --simulate demo serve --port "$PORT" --host 127.0.0.1 >/tmp/serve.log 2>&1 &
SERVE=$!
check "GET /api/status answers with the demo stations" python3 - "$PORT" <<'PY'
import json, sys, time, urllib.request
url = f"http://127.0.0.1:{sys.argv[1]}/api/status"
for _ in range(60):
    try:
        data = json.load(urllib.request.urlopen(url, timeout=2))
        break
    except OSError:
        time.sleep(0.5)
else:
    sys.exit(f"no answer from {url}")
text = json.dumps(data)
assert "adsb" in text and "rtlsdr" in text, text[:500]
print(text[:300])
PY
check "dashboard page served" python3 -c "import urllib.request; assert b'<html' in urllib.request.urlopen('http://127.0.0.1:$PORT/').read().lower()"
kill "$SERVE" 2>/dev/null || true; wait "$SERVE" 2>/dev/null || true
[[ $FAILS == 0 ]] || sed 's/^/    serve: /' /tmp/serve.log | tail -n 20

info "Dashboard login token"
check "systemd token preparation is quiet, idempotent and root:plugdev 0640" \
  bash -c 'out=$(sdrbox token --if-missing --quiet) && test -z "$out" &&
           before=$(cat /etc/sdrbox/token) && sdrbox token --if-missing --quiet &&
           [[ $(cat /etc/sdrbox/token) == "$before" ]] &&
           [[ $(stat -c %G:%a /etc/sdrbox/token) == plugdev:640 ]]'
check "systemd TLS preparation is quiet, idempotent and restricts the key" \
  bash -c 'out=$(sdrbox certificate --if-missing --quiet) && test -z "$out" &&
           before=$(sha256sum /etc/sdrbox/tls/server.crt /etc/sdrbox/tls/server.key) &&
           sdrbox certificate --if-missing --quiet &&
           [[ $(sha256sum /etc/sdrbox/tls/server.crt /etc/sdrbox/tls/server.key) == "$before" ]] &&
           [[ $(stat -c %G:%a /etc/sdrbox/tls/server.key) == sdrbox-tls:640 ]] &&
           openssl x509 -in /etc/sdrbox/tls/server.crt -noout -checkend 86400 >/dev/null'
runuser -u sdr -- sdrbox --simulate demo serve --port "$PORT" --host 127.0.0.1 \
  --ssl-certfile /etc/sdrbox/tls/server.crt --ssl-keyfile /etc/sdrbox/tls/server.key \
  >/tmp/serve.log 2>&1 &
SERVE=$!
check "API refuses without the token, answers with it" python3 - "$PORT" <<'PY'
import ssl, sys, time, urllib.error, urllib.request
base = f"https://127.0.0.1:{sys.argv[1]}"
context = ssl.create_default_context(cafile="/etc/sdrbox/tls/server.crt")
token = open("/etc/sdrbox/token").read().strip()
for _ in range(60):
    try:
        urllib.request.urlopen(base + "/api/auth", timeout=2, context=context)
        break
    except OSError:
        time.sleep(0.5)
try:
    urllib.request.urlopen(base + "/api/status", timeout=2, context=context)
    sys.exit("status answered without a token")
except urllib.error.HTTPError as e:
    assert e.code == 401, e.code
req = urllib.request.Request(base + "/api/status", headers={"Authorization": f"Bearer {token}"})
assert b"adsb" in urllib.request.urlopen(req, timeout=2, context=context).read()
req = urllib.request.Request(base + "/metrics", headers={"Authorization": f"Bearer {token}"})
assert b"sdrbox_device_present" in urllib.request.urlopen(req, timeout=2, context=context).read()
PY
kill "$SERVE" 2>/dev/null || true; wait "$SERVE" 2>/dev/null || true
rm -f /etc/sdrbox/token

info "Diagnostics"
check "sdrbox doctor writes a report" \
  bash -c 'cd /tmp && sdrbox doctor -o /tmp/doctor.md && grep -q "^## Summary" /tmp/doctor.md && grep -q "^## USB devices" /tmp/doctor.md'

if [[ "$MODE" == debs ]]; then
  check "postrm removes only marker-qualified managed TLS" postrm_tls_purge_test
  if [[ "${SDRBOX_LINTIAN:-1}" == 1 ]]; then
    info "lintian"
    apt-get install -y -qq --no-install-recommends lintian >/dev/null
    # Expected for a local, upstream-built package: no man pages yet, no
    # Debian source package, and the Python files are installed by hand.
    check "lintian: no errors" lintian --fail-on error --tag-display-limit 0 \
      --suppress-tags no-manual-page,initial-upload-closes-no-bugs,changelog-file-missing-in-native-package,debian-changelog-file-missing-or-wrong-name \
      "$REPO"/dist/*.deb
    sed 's/^/    /' /tmp/check.out | head -n 40
  fi

  info "Purge"
  # As docs/security.md tells the admin to: purge must not leave their links behind.
  # (the links `systemctl enable` makes; systemctl itself may be missing here).
  check "admin enables the firewall and the backup timer" bash -c \
    'install -d /etc/systemd/system/multi-user.target.wants /etc/systemd/system/timers.target.wants &&
     ln -sf /usr/lib/systemd/system/sdr-box-firewall.service /etc/systemd/system/multi-user.target.wants/ &&
     install -d /etc/systemd/system/sockets.target.wants &&
     ln -sf /usr/lib/systemd/system/sdrbox-archive.socket /etc/systemd/system/sockets.target.wants/ &&
     ln -sf /usr/lib/systemd/system/sdrbox-backup.timer /etc/systemd/system/timers.target.wants/'
  install -m 0644 /usr/share/sdrbox/sdr-box.sources /etc/apt/sources.list.d/
  check "apt purge sdr-box sdrbox sdrdsp" apt-get purge -y -q sdr-box sdrbox sdrdsp
  for f in /usr/bin/sdrbox /usr/bin/sdrdsp /usr/lib/python3/dist-packages/sdrbox \
           /usr/lib/python3/dist-packages/sdrdsp /usr/lib/sdr-box /etc/sdrbox /var/lib/sdrbox /var/lib/sdrbox-profile \
           /usr/lib/systemd/system/sdrbox.service /etc/systemd/system/multi-user.target.wants/sdrbox-firstboot.service \
           /etc/systemd/system/timers.target.wants/sdr-healthcheck.timer /usr/lib/modprobe.d/sdr-box-blacklist.conf \
           /etc/systemd/system/multi-user.target.wants/sdr-box-firewall.service \
           /etc/systemd/system/sockets.target.wants/sdrbox-archive.socket \
           /etc/systemd/system/timers.target.wants/sdrbox-backup.timer \
           /etc/logrotate.d/sdr-box /etc/apt/sources.list.d/sdr-box.sources; do
    check "gone: $f" absent "$f"
  done
  check "dpkg knows none of the three" bash -c '! dpkg -l sdr-box sdrbox sdrdsp 2>/dev/null | grep -E "^(ii|rc)"'
fi

if [[ "$MODE" == installer ]]; then
  info "Install check and uninstall"
  check "01-install.sh --check: nothing missing" \
    "$REPO/scripts/01-install.sh" --check --no-docker --no-gui --with-debs --skip-extras adsb,ais-acars
  check "uninstall.sh --dry-run changes nothing" bash -c \
    "'$REPO/scripts/uninstall.sh' --dry-run --packages | grep -q 'packages (purge)' && dpkg -s sdrbox >/dev/null"
  check "uninstall.sh --packages --yes" "$REPO/scripts/uninstall.sh" --packages --yes
  check "packages gone" bash -c '! dpkg -l sdr-box sdrbox sdrdsp 2>/dev/null | grep -E "^(ii|rc)"'
  check "x115 FPGA image removed with sdrbox" test ! -e /usr/etc/Nuand
  check "/etc/sdrbox backed up before the purge" bash -c 'ls /root/sdrbox-etc-*.tar.gz'
  check "01-install.sh --check now reports what is missing" \
    bash -c "! '$REPO/scripts/01-install.sh' --check --no-docker --no-gui --with-debs"
  check "uninstall.sh: nothing left to remove" bash -c "'$REPO/scripts/uninstall.sh' --dry-run | grep -q 'Nothing to remove'"
fi

echo
[[ $FAILS == 0 ]] || die "$FAILS check(s) failed"
ok "All install checks passed ($MODE, $PRETTY_NAME)"
