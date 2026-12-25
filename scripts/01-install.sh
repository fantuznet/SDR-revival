#!/usr/bin/env bash
# SDR box base install for Ubuntu 26.04 LTS and Debian 13 (trixie).
# Installs drivers, SoapySDR modules, tools, the bladeRF x115 FPGA image,
# kernel-module blacklists, udev access and Docker for OpenWebRX+.
# Safe to re-run. Touches no device firmware.
#
# Usage: sudo ./01-install.sh [--no-docker] [--no-gui] [--with-debs] [--gpu] [--nvidia] [--edge]
#                              [--no-extras] [--skip-extras ID,ID] [--rebuild|--no-rebuild]
#        ./01-install.sh --dry-run | --check   [same options]
#   --edge       Raspberry Pi edge node (Pi 3 / Pi 4, Raspberry Pi OS or Ubuntu
#                arm64): the slim config/packages/edge.list, no desktop tools or
#                Docker, the SoapyRemote server (sdr-soapyremote.service) that
#                lends the radios to the main box, usbfs limit lifted at boot.
#                With --with-debs the sdrbox package; sdrdsp and GNU Radio come
#                as a component (below). See docs/raspberry-pi.md.
#   --with-debs  also build and install the sdr-box, sdrbox and sdrdsp packages
#                (scripts/build-debs.sh): controller, dashboard, first-boot setup;
#                the packages then own the blacklist, udev rule and health timer.
#   --gpu        optional GPU acceleration: Vulkan loader and Mesa drivers
#                (config/packages/gpu.list); with --with-debs also builds and
#                installs sdrdsp-vulkan. NVIDIA cards need NVIDIA's driver too
#                (docs/gpu.md). Check afterwards with: sdrdsp accel
#   --nvidia     implies --gpu; also NVIDIA's own driver on the branch that
#                supports the card (580 for a GTX 745/750 and other Maxwell,
#                Pascal, Volta cards), pinned below 590 (08-nvidia.sh,
#                docs/nvidia.md). Does nothing without an NVIDIA card.
#   Components: then everything the shared table sdrbox/src/sdrbox/components.txt
#                marks as default for this platform (pc, or pi with --edge):
#                sdrdsp, decoders, ADS-B on every radio, AIS/ACARS, more
#                decoders, desktop apps (scripts/components.sh install-defaults).
#                The same table drives the live and Pi images. Add others later
#                with: sudo sdrbox extras install <id>   (docs/platforms.md)
#   --no-extras  base install only, no components
#   --skip-extras ID,ID  leave these components out (also SDRBOX_SKIP_EXTRAS)
#   --no-rebuild  keep decoders built from source (readsb, AIS-catcher, acarsdec)
#                that are older than this release wants. An update builds them
#                again; on a Pi, which needs much longer, only with --rebuild
#   --dry-run    show what an install would add or change; changes nothing,
#                needs no sudo
#   --check      the same comparison, exit 1 if anything is missing (for after
#                an install, or in monitoring)
# Undo: ./uninstall.sh
#   On Debian without sudo: su -c 'SDRBOX_USER=<you> ./01-install.sh' 
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

WANT_DOCKER=1; WANT_GUI=1; WANT_DEBS=0; WANT_EDGE=0; WANT_GPU=0; WANT_NVIDIA=0; MODE=install
REBUILD=(); WANT_EXTRAS=1; SKIP_EXTRAS="${SDRBOX_SKIP_EXTRAS:-}"; next_skip=0
for a in "$@"; do
  if [[ $next_skip == 1 ]]; then
    [[ $a != -* ]] || die "--skip-extras needs a list of component ids before $a (e.g. --skip-extras adsb,desktop)"
    SKIP_EXTRAS="${SKIP_EXTRAS:+$SKIP_EXTRAS,}$a"; next_skip=0; continue
  fi
  case "$a" in
    --no-extras) WANT_EXTRAS=0 ;;
    --rebuild|--no-rebuild) REBUILD=("$a") ;;
    --skip-extras) next_skip=1 ;;
    --skip-extras=*) SKIP_EXTRAS="${SKIP_EXTRAS:+$SKIP_EXTRAS,}${a#*=}" ;;
    --no-docker) WANT_DOCKER=0 ;;
    --no-gui)    WANT_GUI=0 ;;
    --with-debs) WANT_DEBS=1 ;;
    --edge)      WANT_EDGE=1 ;;
    --gpu)       WANT_GPU=1 ;;
    --nvidia)    WANT_GPU=1; WANT_NVIDIA=1 ;;
    --dry-run)   MODE=dry-run ;;
    --check)     MODE=check ;;
    -h|--help)   sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a" ;;
  esac
done
[[ $next_skip == 0 ]] || die "--skip-extras needs a list of component ids (e.g. --skip-extras adsb,desktop)"

# The edge node has no desktop and no Docker (no OpenWebRX+ on a Pi).
if [[ $WANT_EDGE == 1 ]]; then WANT_GUI=0; WANT_DOCKER=0; LIST=edge; else LIST=base; fi
# Full .deb set (sdr-box metapackage owns the blacklist and health timer) only on the PC.
FULL_DEBS=0; [[ $WANT_DEBS == 1 && $WANT_EDGE == 0 ]] && FULL_DEBS=1
# Components (components.txt): this script brings Docker and the desktop itself.
PLATFORM=pc; [[ $WANT_EDGE == 1 ]] && PLATFORM=pi
[[ ${#REBUILD[@]} -gt 0 ]] || { [[ $PLATFORM == pi ]] && REBUILD=(--no-rebuild) || REBUILD=(--rebuild); }
SKIP_EXTRAS="openwebrx${SKIP_EXTRAS:+,$SKIP_EXTRAS}"
[[ $WANT_GUI == 1 ]] || SKIP_EXTRAS="$SKIP_EXTRAS,desktop"
# The user may not exist yet: the Pi images create it with cloud-init at first boot.
user_exists() { id "$1" >/dev/null 2>&1; }

# The bladeRF x115 FPGA image. Both distributions package v0.14.0, which stops a
# bladeRF 1 receiving within a second (docs/bladerf.md), so sdrbox puts a checked
# one in /usr/etc/Nuand/bladeRF, where libbladeRF looks first.
FPGA_INSTALL=(sdrbox firmware install bladerf-hosted --size x115)
fpga_problem() {  # prints what is wrong with the image this PC would load; nothing when it is fine
  local says
  if have sdrbox; then
    says=$("${FPGA_INSTALL[@]}" --if-needed --dry-run 2>/dev/null) || says="not checked, this sdrbox is older than the script"
    [[ $says == "Nothing to do"* ]] || echo "${says#Needed: }; run: sudo ${FPGA_INSTALL[*]}"
  elif [[ -e /usr/etc/Nuand/bladeRF/hostedx115.rbf ]]; then return 0
  elif compgen -G '/usr/share/Nuand/bladeRF/hostedx115*.rbf' >/dev/null; then
    echo "the distribution's image can stop a bladeRF 1 receiving; --with-debs installs sdrbox, which replaces it"
  else echo "none on this PC: https://www.nuand.com/fpga_images/"; fi
}

if [[ $MODE != install ]]; then
  # Compare the system with what an install would leave; change nothing.
  detect_distro
  info "Target: ${PRETTY_NAME:-unknown} ($([[ $DISTRO_SUPPORTED == 1 ]] && echo supported || echo 'not a tested release'))"
  MISSING=0
  have_file() { local f; for f in "$@"; do [[ -e $f ]] && return 0; done; return 1; }
  item() {  # item <0 if present> <description>
    if [[ $1 == 0 ]]; then ok "$2"
    else MISSING=$((MISSING + 1)); if [[ $MODE == check ]]; then fail "$2"; else warn "would add: $2"; fi; fi
  }
  chk() {  # chk <description> <command...>: present when the command succeeds
    local d=$1; shift
    if "$@"; then item 0 "$d"; else item 1 "$d"; fi
  }
  in_plugdev() { id -nG "$1" 2>/dev/null | tr ' ' '\n' | grep -x plugdev >/dev/null; }
  lists=("$LIST"); [[ $WANT_GUI == 1 ]] && lists+=(desktop); [[ $WANT_GPU == 1 ]] && lists+=(gpu)
  for l in "${lists[@]}"; do
    mapfile -t PKGS < <(pkglist "$l")
    absent=(); for p in "${PKGS[@]}"; do package_installed "$p" || absent+=("$p"); done
    item "${#absent[@]}" "packages ($l.list): ${#PKGS[@]} listed${absent:+, not installed: ${absent[*]}}"
  done
  case "$DISTRO" in
    debian) chk "Debian contrib component (bladeRF FPGA/FX3)" grep -rqs contrib /etc/apt/sources.list /etc/apt/sources.list.d/
            [[ $DISTRO_SUPPORTED == 1 ]] && \
              chk "${CODENAME:-trixie}-backports source (SDR++)" have_file /etc/apt/sources.list.d/sdr-box-backports.sources ;;
    ubuntu) chk "Ubuntu universe component" grep -rqsE '(^|\s)universe' /etc/apt/sources.list /etc/apt/sources.list.d/ ;;
  esac
  chk "kernel driver blacklist" have_file /etc/modprobe.d/sdr-box-blacklist.conf /usr/lib/modprobe.d/sdr-box-blacklist.conf
  chk "blacklist covers the Airspy V4L2 driver" grep -qs '^blacklist airspy' /etc/modprobe.d/sdr-box-blacklist.conf /usr/lib/modprobe.d/sdr-box-blacklist.conf
  chk "no kernel SDR driver loaded (airspy, hackrf, dvb_usb_rtl28xxu)" \
    bash -c '! grep -qE "^(airspy|hackrf|dvb_usb_rtl28xxu|rtl2832_sdr) " /proc/modules'
  chk "udev rule (radios for group plugdev)" have_file /etc/udev/rules.d/60-sdr-box.rules /usr/lib/udev/rules.d/60-sdr-box.rules
  TARGET_USER="$(target_user)"
  chk "$TARGET_USER in group plugdev" in_plugdev "$TARGET_USER"
  chk "daily health check timer" have_file /etc/systemd/system/sdr-healthcheck.timer /usr/lib/systemd/system/sdr-healthcheck.timer
  if [[ $WANT_DOCKER == 1 ]]; then
    chk "Docker (for OpenWebRX+)" have docker
    chk "docker compose (Compose v2)" bash -c 'docker compose version >/dev/null 2>&1'
  fi
  if [[ $FULL_DEBS == 1 ]]; then
    for p in sdr-box sdrbox sdrdsp; do chk "package $p" package_installed "$p"; done
    [[ $WANT_GPU == 1 ]] && chk "package sdrdsp-vulkan" package_installed sdrdsp-vulkan
  elif [[ $WANT_DEBS == 1 ]]; then
    chk "package sdrbox" package_installed sdrbox
  fi
  if [[ $WANT_EDGE == 0 ]]; then
    # The distribution's SoapySDRServer, as root on every interface: lends the
    # radios to anyone on the LAN. Intentional sharing uses the guarded unit.
    chk "distribution SoapySDRServer off (radios not lent to the LAN)" \
      bash -c '! systemctl is-enabled --quiet soapyremote-server.service 2>/dev/null && ! systemctl is-enabled --quiet SoapySDRServer.service 2>/dev/null'
  fi
  if [[ $WANT_EDGE == 1 ]]; then
    chk "SoapyRemote server unit (edge node)" have_file /etc/systemd/system/sdr-soapyremote.service
    chk "SoapyRemote exact-peer activation guard" have_file /usr/lib/sdr-box/scripts/soapyremote-guard.sh
    chk "SoapyRemote disabled, or enabled only behind its dedicated firewall policy" bash -c \
      '! systemctl is-enabled --quiet sdr-soapyremote.service 2>/dev/null || /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet'
    chk "distribution SoapyRemote units disabled" bash -c \
      '! systemctl is-enabled --quiet soapyremote-server.service 2>/dev/null && ! systemctl is-enabled --quiet SoapySDRServer.service 2>/dev/null'
    chk "usbfs limit lifted at boot (edge node)" have_file /etc/tmpfiles.d/sdr-edge.conf
  fi
  if [[ $WANT_NVIDIA == 1 ]]; then
    if [[ $MODE == check ]]; then chk "NVIDIA driver (08-nvidia.sh --check)" ./08-nvidia.sh --check
    else ./08-nvidia.sh --dry-run || true; fi
  fi
  if [[ $WANT_EXTRAS == 1 ]]; then
    while read -r id lv st; do
      [[ $lv == base ]] || continue
      [[ ",$SKIP_EXTRAS," == *",$id,"* ]] && continue
      if [[ $st == update && ${REBUILD[0]} == --no-rebuild ]]; then
        warn "component $id has an update (not counted): sudo sdrbox extras install $id"; continue
      fi
      d="component $id (sudo sdrbox extras install $id)"; [[ $st != update ]] || d="newer version of $d"
      chk "$d" test "$st" = installed
    done < <(./components.sh status "$PLATFORM" || true)
  fi
  # The install only warns about this one too (the image comes from nuand.com).
  FPGA_BAD=$(fpga_problem)
  if [[ -z $FPGA_BAD ]]; then ok "bladeRF x115 FPGA image"
  else warn "bladeRF x115 FPGA image (not counted): $FPGA_BAD"; fi
  echo
  if [[ $MISSING == 0 ]]; then ok "Nothing to do: the install is complete."; exit 0; fi
  if [[ $MODE == check ]]; then fail "$MISSING item(s) missing; run: sudo $0"; exit 1; fi
  info "$MISSING item(s) would be added by: sudo $0 ${*/--dry-run/}"
  exit 0
fi

need_root

TARGET_USER="$(target_user)"
detect_distro
if [[ $DISTRO_SUPPORTED != 1 ]]; then
  warn "Tested on Ubuntu 26.04 and Debian 13; this is ${PRETTY_NAME:-unknown}. Package names may differ."
  confirm "Continue anyway?" || exit 1
fi
info "Target: $PRETTY_NAME"

setup_repos

info "Installing SDR packages ($LIST.list)"
mapfile -t PKGS < <(pkglist "$LIST")
install_each "${PKGS[@]}"
if [[ $WANT_GUI == 1 ]]; then
  info "Installing desktop tools"
  install_desktop
fi
if [[ $WANT_GPU == 1 ]]; then
  info "Installing Vulkan for GPU acceleration (gpu.list)"
  mapfile -t GPU_PKGS < <(pkglist gpu)
  install_each "${GPU_PKGS[@]}"
  if [[ $WANT_NVIDIA == 1 ]]; then
    info "NVIDIA driver for the card (08-nvidia.sh)"
    NV_ARGS=(); [[ $WANT_GUI == 1 ]] || NV_ARGS=(--headless)
    ./08-nvidia.sh "${NV_ARGS[@]}"
  elif have lspci && lspci -nn | grep -Ei '(vga|3d).*nvidia' >/dev/null && ! [[ -e /proc/driver/nvidia/version ]]; then
    warn "NVIDIA card without NVIDIA's driver: Vulkan uses nouveau/NVK (slow, or none on Debian 13 for Maxwell-Volta)."
    warn "Add it with: sudo $0 --nvidia (or scripts/08-nvidia.sh). See docs/nvidia.md."
  fi
fi

# Containers and chroots have no running systemd or udev: skip the live steps there.
booted() { [[ -d /run/systemd/system ]]; }

info "Blacklisting kernel drivers that grab the SDRs"
if [[ $FULL_DEBS == 0 ]]; then
  # With --with-debs the sdr-box package installs it to /usr/lib/modprobe.d
  # (and an sdr-box package from an earlier run is not shadowed).
  install_unpackaged 0644 ../system/modprobe-sdr-box-blacklist.conf /etc/modprobe.d/sdr-box-blacklist.conf \
    /usr/lib/modprobe.d/sdr-box-blacklist.conf
fi
for m in dvb_usb_rtl28xxu rtl2832_sdr rtl2832 e4000 hackrf airspy; do
  modprobe -r "$m" 2>/dev/null || true
done

info "Giving $TARGET_USER access to the SDRs (plugdev group)"
getent group plugdev >/dev/null || groupadd plugdev
if user_exists "$TARGET_USER"; then usermod -aG plugdev "$TARGET_USER"
else warn "User $TARGET_USER does not exist yet; add it to group plugdev when it is created"; fi
[[ $WANT_DEBS == 1 ]] || install_unpackaged 0644 ../system/udev-60-sdr-box.rules /etc/udev/rules.d/60-sdr-box.rules \
  /usr/lib/udev/rules.d/60-sdr-box.rules
if [[ -d /run/udev ]]; then
  udevadm control --reload-rules
  udevadm trigger
fi

if [[ $WANT_DOCKER == 1 ]]; then
  info "Installing Docker for OpenWebRX+"
  # Compose v2 is docker-compose-v2 on Ubuntu and docker-compose on Debian (lib.sh).
  install_docker
  if have docker; then
    if booted; then systemctl enable --now docker || warn "Could not start docker.service"
    else systemctl enable docker >/dev/null 2>&1 || true; fi
    if getent group docker >/dev/null && user_exists "$TARGET_USER"; then usermod -aG docker "$TARGET_USER"; fi
  fi
fi

if [[ $WANT_EDGE == 0 ]]; then
  # soapyremote-server enables itself on install: SoapySDRServer as root on
  # every interface, so anyone on the LAN can open (and hold) the radios the
  # box is using. Enforce this on every run: an OS package upgrade must not
  # silently restore the unauthenticated listener after an earlier marker.
  info "Keeping the distribution's unguarded SoapySDRServer off"
  systemctl disable soapyremote-server.service SoapySDRServer.service >/dev/null 2>&1 || true
  if booted; then
    systemctl stop soapyremote-server.service SoapySDRServer.service >/dev/null 2>&1 || true
  fi
  install -d /var/lib/sdr-box && touch /var/lib/sdr-box/soapyremote-server-off
  ok "Unguarded SoapySDRServer off; use sdr-soapyremote.service and its exact-peer policy for intentional remote access"
fi

if [[ $WANT_EDGE == 1 ]]; then
  info "Edge node: guarded SoapyRemote server, firewall and USB settings"
  # Stop every unguarded server before replacing units or applying policy. A
  # failed install therefore cannot leave port 55132 open as root.
  systemctl disable sdr-soapyremote.service soapyremote-server.service SoapySDRServer.service >/dev/null 2>&1 || true
  if booted; then
    systemctl stop sdr-soapyremote.service soapyremote-server.service SoapySDRServer.service >/dev/null 2>&1 || true
  fi
  [[ -f /etc/sdr-box.conf ]] || install -m 0644 ../config/sdr-box.conf /etc/sdr-box.conf
  install_unpackaged 0644 ./lib.sh /usr/lib/sdr-box/scripts/lib.sh
  install_unpackaged 0755 ./firewall.sh /usr/lib/sdr-box/scripts/firewall.sh
  install_unpackaged 0755 ./soapyremote-guard.sh /usr/lib/sdr-box/scripts/soapyremote-guard.sh
  install_unpackaged 0644 ../systemd/sdr-box-firewall.service /etc/systemd/system/sdr-box-firewall.service \
    /usr/lib/systemd/system/sdr-box-firewall.service
  install -D -m 0644 ../systemd/sdr-soapyremote.service /etc/systemd/system/sdr-soapyremote.service
  install -D -m 0644 ../system/sysctl-sdr-soapyremote.conf /etc/sysctl.d/60-sdr-soapyremote.conf
  install -D -m 0644 ../system/tmpfiles-sdr-edge.conf /etc/tmpfiles.d/sdr-edge.conf
  systemctl enable sdr-box-firewall.service >/dev/null
  if booted; then
    systemctl daemon-reload
    sysctl -q -p /etc/sysctl.d/60-sdr-soapyremote.conf || true
    systemd-tmpfiles --create /etc/tmpfiles.d/sdr-edge.conf || true
    systemctl restart sdr-box-firewall.service
  fi
  if /usr/lib/sdr-box/scripts/soapyremote-guard.sh --quiet --require-peer; then
    systemctl enable sdr-soapyremote.service >/dev/null
    if booted; then systemctl restart sdr-soapyremote.service; fi
    ok "SoapyRemote enabled for the exact peers in SDR_SOAPYREMOTE_NETS"
  else
    systemctl disable sdr-soapyremote.service >/dev/null 2>&1 || true
    warn "SoapyRemote remains disabled. Set exact /32 or /128 management/VPN peers in SDR_SOAPYREMOTE_NETS, then rerun this install or enable the service."
  fi
  # mDNS, so the main box finds the node as <hostname>.local.
  systemctl enable avahi-daemon.service >/dev/null 2>&1 || true
  ok "SoapyRemote unit installed; guarded port 55132 is loopback-only unless exact peers are configured"
fi

if [[ $WANT_DEBS == 1 ]]; then
  info "Building and installing the sdr-box packages"
  # Build in a fresh directory. dist/ is an archive and can contain any
  # number of older, newer or unrelated packages from previous runs.
  DEB_DIR=$(mktemp -d /tmp/sdr-box-debs.XXXXXX)
  trap 'rm -rf -- "$DEB_DIR"' EXIT
  if [[ $WANT_GPU == 1 && $FULL_DEBS == 1 ]]; then ./build-debs.sh --out "$DEB_DIR" --vulkan
  else ./build-debs.sh --out "$DEB_DIR" --no-vulkan; fi
  mkdir -p ../dist
  install -m 0644 "$DEB_DIR"/*.deb ../dist/
  # The edge installer only needs the controller. Grant _apt read access.
  if [[ $FULL_DEBS == 1 ]]; then DEBS=("$DEB_DIR"/*.deb)
  else DEBS=("$DEB_DIR"/sdrbox_*_all.deb); fi
  chmod 0755 "$DEB_DIR"
  note_downgrades "${DEBS[@]}"
  # Install this checkout's build even when an older-sorting version is all
  # it is (a build from another branch or an older version scheme).
  # KEEP_CONFFILES: an edited /etc/sdrbox/stations.yaml is kept without a prompt.
  if ! apt-get install -y -qq --allow-downgrades "${KEEP_CONFFILES[@]}" "${DEBS[@]}"; then
    # Usually a recommended firmware downloader that could not reach nuand.com:
    # drop it and install without it (re-run later: dpkg-reconfigure <package>).
    mapfile -t BROKEN < <(drop_broken)
    [[ ${#BROKEN[@]} -gt 0 ]] || die "Package install failed"
    warn "Skipping what failed to install: ${BROKEN[*]}"
    apt-get install -y -qq --allow-downgrades "${KEEP_CONFFILES[@]}" "${DEBS[@]}" "${BROKEN[@]/%/-}"
  fi
  verify_installed_debs "${DEBS[@]}"
  # Copies an earlier install without --with-debs left in /etc would hide
  # the packaged blacklist, udev rule and units (and their updates).
  drop_script_shadows
  ok "Installed: ${DEBS[*]##*/} (dashboard after first boot with radios: https://$(hostname):8080)"
fi
info "Checking the bladeRF x115 FPGA image"
if have sdrbox && ! "${FPGA_INSTALL[@]}" --if-needed; then
  warn "The checked image did not install (it comes from nuand.com); the rest of the setup goes on."
fi
FPGA_BAD=$(fpga_problem)
if [[ -z $FPGA_BAD ]]; then ok "bladeRF x115 FPGA image (libbladeRF loads it when a program opens the radio)"
else warn "bladeRF x115 FPGA image: $FPGA_BAD"; fi

if [[ $FULL_DEBS == 0 ]]; then
  info "Installing the daily health check"
  # Same path as the sdrbox package, so the unit file is shared.
  install -d -m 0755 /opt/sdr-box /usr/lib/sdr-box/scripts
  install -d -m 2775 -g plugdev "$SDRBOX_LOG_DIR"
  # The sdrbox package (edge node with --with-debs) already ships these scripts.
  if [[ $WANT_DEBS == 0 ]]; then
    for f in lib.sh 02-check-devices.sh record-iq.sh; do
      install_unpackaged 0755 "$f" "/usr/lib/sdr-box/scripts/$f"
    done
  fi
  for f in sdr-healthcheck.service sdr-healthcheck.timer; do
    install_unpackaged 0644 "../systemd/$f" "/etc/systemd/system/$f" "/usr/lib/systemd/system/$f"
  done
  if booted; then systemctl daemon-reload; fi
  systemctl enable sdr-healthcheck.timer
fi

# An update can change openwebrx/docker-compose.yml (image, USB access):
# apply it to a container made from it, but only when something it is made
# from changed; settings and users stay in /var/lib/openwebrx (lib.sh).
if [[ $WANT_DOCKER == 1 ]] && booted && have docker \
   && [[ -n $(docker ps -aq --filter name='^openwebrx$' --filter label=com.docker.compose.project 2>/dev/null) ]]; then
  info "Checking the OpenWebRX+ container against openwebrx/docker-compose.yml"
  openwebrx_apply ../openwebrx/docker-compose.yml \
    || warn "Could not update the OpenWebRX+ container; by hand: sudo ./scripts/12-openwebrx.sh"
  openwebrx_bridge_login
fi

# The same for the aircraft map (06-adsb.sh starts it, when it is wanted).
if [[ $WANT_DOCKER == 1 ]] && booted && have docker \
   && [[ -n $(docker ps -aq --filter name='^tar1090$' --filter label=com.docker.compose.project 2>/dev/null) ]]; then
  info "Checking the aircraft map against adsb/docker-compose.yml"
  adsb_map_apply ../adsb || warn "Could not update the aircraft map; by hand: sudo ./scripts/06-adsb.sh"
fi

if [[ $WANT_EXTRAS == 1 ]]; then
  info "Components for the $PLATFORM platform (sdrbox/src/sdrbox/components.txt)"
  # Best effort: a component that fails (a download, say) is reported, the
  # install still finishes; add it later with: sudo sdrbox extras install <id>
  SDRBOX_IN_INSTALL=1 ./components.sh install-defaults --skip "$SKIP_EXTRAS" "${REBUILD[@]}" "$PLATFORM" \
    || warn "Some components did not install; see above (retry: sudo sdrbox extras install <id>)"
fi

echo
ok "Base install done."
echo "Next:"
echo "  1. Reboot (applies the blacklist and group membership)."
echo "  2. Plug in ONE device at a time and run ./02-check-devices.sh <device>."
echo "  3. When all pass, run ./02-check-devices.sh all --together"
