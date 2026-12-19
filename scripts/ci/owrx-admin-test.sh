#!/usr/bin/env bash
# CI: the documented OpenWebRX+ user command works in the pinned container.
#   docker exec -it openwebrx openwebrx admin adduser operator   (docs/install.md)
# Runs openwebrx/docker-compose.yml on a runner with Docker, adds a user
# without prompts (same command, --noninteractive) and lists it back.
set -euo pipefail
REPO="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"
# Check the copyable examples before downloading or starting the container.
for guide in README.md docs/install.md; do
  if ! grep -Eq '^docker exec -it openwebrx openwebrx admin adduser operator([[:space:]]+#.*)?$' "$REPO/$guide"; then
    echo "Missing OpenWebRX+ admin command in $guide" >&2
    exit 1
  fi
done
cd "$REPO/openwebrx"
data=$(mktemp -d)
cleanup() {
  docker compose logs --no-color --tail 30 openwebrx >&2 || true
  docker compose down -v >/dev/null 2>&1 || true
  sudo rm -rf "$data" /var/lib/openwebrx 2>/dev/null || rm -rf "$data"
}
trap cleanup EXIT
# The runner has no SDRs: drop the USB passthrough for the test.
# (the cgroup rule and its value, and the /dev/bus/usb bind mount).
sed -e '/device_cgroup_rules:/,+1d' -e '\#- /dev/bus/usb:/dev/bus/usb#d' docker-compose.yml > "$data/compose.yml"
grep -v '^\s*#' "$data/compose.yml" | grep 'bus/usb\|189' >/dev/null && { echo "USB passthrough left in the test compose file" >&2; exit 1; }
# Pull first, with retries (anonymously after a refused login). The image
# lives only on Docker Hub: when the Hub refuses this runner outright, the
# check cannot run and says so in a warning instead of failing the build.
# Any other pull error (a digest that does not exist, say) still fails.
if ! pull_log=$(RETRY_ON_FAIL="docker logout" "$REPO/scripts/ci/retry.sh" \
  docker compose -f "$data/compose.yml" --project-directory . pull --quiet 2>&1); then
  printf '%s\n' "$pull_log" >&2
  if grep -qE 'toomanyrequests|too many failed login|unauthorized: incorrect username|503 Service Unavailable|TLS handshake timeout' <<<"$pull_log"; then
    echo "::warning::Docker Hub refused the pinned OpenWebRX+ image on this runner; the user-command check did not run. Re-run this job later."
    trap - EXIT
    rm -rf "$data"
    exit 0
  fi
  exit 1
fi
printf '%s\n' "$pull_log"
docker compose -f "$data/compose.yml" --project-directory . up -d --quiet-pull
for _ in $(seq 30); do docker exec openwebrx sh -c 'command -v openwebrx' && break; sleep 2; done
docker exec openwebrx sh -c 'command -v openwebrx' >/dev/null
docker exec -e OWRX_PASSWORD=ci-test-password openwebrx openwebrx admin --noninteractive adduser ci-user
docker exec openwebrx openwebrx admin listusers | tee /dev/stderr | grep -w ci-user >/dev/null
docker exec openwebrx openwebrx admin hasuser ci-user
echo "OK: openwebrx admin adduser works in the pinned image"

# 01-install.sh's openwebrx_apply (lib.sh) must recognise the container it
# would make as unchanged and leave it running, untouched (#116).
started=$(docker inspect -f '{{.State.StartedAt}}' openwebrx)
# shellcheck source=scripts/lib.sh
apply_log=$(source "$REPO/scripts/lib.sh" && COMPOSE_PROJECT_NAME=openwebrx openwebrx_apply "$data/compose.yml")
printf '%s\n' "$apply_log"
grep -q 'OpenWebRX+ unchanged' <<<"$apply_log"
[[ $(docker inspect -f '{{.State.StartedAt}}' openwebrx) == "$started" ]] \
  || { echo "openwebrx_apply restarted an unchanged container" >&2; exit 1; }
echo "OK: an unchanged OpenWebRX+ container is left running"
