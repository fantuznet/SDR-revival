#!/usr/bin/env bash
# OpenWebRX+, the always-on web receiver: Docker with Compose v2, then the
# pinned container from openwebrx/docker-compose.yml (port 8073, settings and
# users in /var/lib/openwebrx). Safe to re-run: an existing container is
# recreated only when the compose file or its image changed (openwebrx_apply).
# Your own changes belong in /etc/sdrbox/openwebrx.yml, a second compose file
# that is merged over the first and that updates keep.
# `sudo sdrbox extras install openwebrx` runs this (components.txt).
#
# Usage: sudo ./12-openwebrx.sh [--dry-run]
#   --dry-run   say what would be done; changes nothing, needs no sudo
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# shellcheck source=lib.sh
source ./lib.sh

DRY=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$(basename "$0")" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $a" ;;
  esac
done
COMPOSE="$(cd .. && pwd)/openwebrx/docker-compose.yml"
[[ -r $COMPOSE ]] || die "Compose file not found: $COMPOSE"

if [[ $DRY == 1 ]]; then
  if have docker && docker compose version >/dev/null 2>&1; then
    ok "Docker and Compose v2 are installed"
  else
    info "would install Docker and Compose v2 (docker.io and the distribution's Compose package)"
  fi
  info "would run: docker compose -f $COMPOSE$([[ ! -e $OWRX_LOCAL ]] || echo " -f $OWRX_LOCAL") up -d"
  exit 0
fi

need_root
# Docker needs its daemon, which needs a running systemd (not a container or
# chroot: the live and Pi image builds leave OpenWebRX+ out for this reason).
[[ -d /run/systemd/system ]] || die "OpenWebRX+ runs in Docker, which needs a booted system with systemd"

if ! have docker || ! docker compose version >/dev/null 2>&1; then
  info "Installing Docker for OpenWebRX+"
  detect_distro
  setup_repos
  install_docker
fi
have docker || die "Docker did not install"
docker compose version >/dev/null 2>&1 || die "docker compose (Compose v2) is missing; see docs/install.md, \"Docker and Compose\""
systemctl enable --now docker >/dev/null || die "Could not start docker.service"
TARGET_USER="$(target_user)"
if getent group docker >/dev/null && id "$TARGET_USER" >/dev/null 2>&1; then usermod -aG docker "$TARGET_USER"; fi

# The settings folder with the owner sdrbox expects (group plugdev, so sdrbox
# can write the device list), before Docker would create it as root.
if [[ -f /usr/lib/tmpfiles.d/sdrbox.conf ]]; then systemd-tmpfiles --create sdrbox.conf >/dev/null 2>&1 || true; fi

if [[ -n $(docker ps -aq --filter 'name=^openwebrx$' --filter label=com.docker.compose.project 2>/dev/null) ]]; then
  # Already there: recreate only when the compose file or image changed (#116).
  info "Checking the OpenWebRX+ container against $COMPOSE"
  openwebrx_apply "$COMPOSE" || die "docker compose could not update the OpenWebRX+ container"
else
  info "Starting OpenWebRX+ ($COMPOSE)"
  openwebrx_files "$COMPOSE" || die "OpenWebRX+ was not started"
  docker compose "${OWRX_FILES[@]}" up -d --remove-orphans
fi
[[ -n $(docker ps -aq --filter 'name=^openwebrx$') ]] || die "No container named openwebrx after docker compose up"
ok "OpenWebRX+ is up on port 8073"
openwebrx_bridge_login
echo "Next: docker exec -it openwebrx openwebrx admin adduser operator"
echo "      then http://$(hostname):8073 , log in, Settings > SDR devices (docs/openwebrx-devices.md)"
