#!/usr/bin/env bash
# CI: the documented OpenWebRX+ user command works in the pinned container.
#   docker exec -it openwebrx openwebrx admin adduser operator   (docs/install.md)
# Runs openwebrx/docker-compose.yml on a runner with Docker, adds a user
# without prompts, checks every band sdrbox can write against OpenWebRX+'s own
# device descriptions and tests the bridge against disposable settings.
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
# openwebrx_apply checks the fixed container name. Never use an existing
# installation, its project, ports, settings directory, USB devices or users.
if [[ ${GITHUB_ACTIONS:-} != true || ${RUNNER_ENVIRONMENT:-} != github-hosted || ! -d ${RUNNER_TEMP:-} ]]; then
  echo "SKIP: the OpenWebRX+ smoke test requires a disposable GitHub-hosted runner"
  exit 0
fi
if docker container inspect openwebrx >/dev/null 2>&1; then
  echo "Refusing to touch an existing OpenWebRX+ installation" >&2
  exit 1
fi
data=$(mktemp -d "$RUNNER_TEMP/owrx-ci-XXXXXXXX")
export COMPOSE_PROJECT_NAME="owrx-ci-$RANDOM-$$"
compose=(docker compose -f "$data/compose.yml")
cleanup() {
  "${compose[@]}" down -v >/dev/null 2>&1 || true
  sudo rm -rf -- "$data"
}
trap cleanup EXIT
sed -e '/device_cgroup_rules:/,+1d' -e '\#- /dev/bus/usb:/dev/bus/usb#d' \
  -e '\#- /usr/.*/Nuand/bladeRF:#d' \
  -e 's|- /var/lib/openwebrx:/var/lib/openwebrx|- ./state:/var/lib/openwebrx|' \
  -e 's/"8073:8073"/"127.0.0.1::8073"/' docker-compose.yml > "$data/compose.yml"
"${compose[@]}" config --format json | jq -e --arg state "$data/state" '
  (.services | keys == ["openwebrx"]) and (.services.openwebrx |
  (.image | contains("@sha256:")) and (.devices == null) and (.device_cgroup_rules == null)
  and (.privileged != true) and (.volumes | length == 1) and .volumes[0].source == $state
  and .volumes[0].target == "/var/lib/openwebrx" and (.ports | length == 1)
  and .ports[0].host_ip == "127.0.0.1" and .ports[0].target == 8073)' >/dev/null
# Pull first, with retries (anonymously after a refused login). The image
# lives only on Docker Hub: when the Hub refuses this runner outright, the
# check cannot run and says so in a warning instead of failing the build.
# Any other pull error (a digest that does not exist, say) still fails.
if ! pull_log=$(RETRY_ON_FAIL="docker logout" "$REPO/scripts/ci/retry.sh" \
  "${compose[@]}" pull --quiet 2>&1); then
  printf '%s\n' "$pull_log" >&2
  if grep -qE 'toomanyrequests|too many failed login|unauthorized: incorrect username|503 Service Unavailable|TLS handshake timeout' <<<"$pull_log"; then
    echo "::warning::Docker Hub refused the pinned OpenWebRX+ image on this runner; the user and live bridge checks did not run. Re-run this job later."
    exit 0
  fi
  exit 1
fi
printf '%s\n' "$pull_log"
# The bridge imports the controller's stations parser.
if ! /usr/bin/python3 -c 'import yaml' 2>/dev/null; then
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends python3-yaml
fi
fixture() {
  PYTHONPATH="$REPO/sdrbox/src" /usr/bin/python3 "$REPO/scripts/ci/owrx-bridge-test.py" "$data" "$@"
}
fixture seed
"${compose[@]}" up -d --quiet-pull
id=$("${compose[@]}" ps -q openwebrx)
[[ -n $id && $id == "$(docker inspect -f '{{.Id}}' openwebrx)" ]]
for _ in $(seq 30); do docker exec "$id" sh -c 'command -v openwebrx' && break; sleep 2; done
docker exec "$id" sh -c 'command -v openwebrx' >/dev/null
OWRX_PASSWORD=$(<"$data/login") docker exec -e OWRX_PASSWORD "$id" openwebrx admin --noninteractive adduser ci-user
docker exec "$id" openwebrx admin listusers | tee /dev/stderr | grep -w ci-user >/dev/null
docker exec "$id" openwebrx admin hasuser ci-user
echo "OK: openwebrx admin adduser works in the pinned image"

# OpenWebRX+ ignores a field, rate or step it does not know without a word.
PYTHONPATH="$REPO/sdrbox/src" /usr/bin/python3 "$REPO/scripts/ci/owrx-profiles.py" render > "$data/sdrs.json"
docker cp "$REPO/scripts/ci/owrx-profiles.py" "$id:/tmp/owrx-profiles.py"
docker exec -i "$id" python3 /tmp/owrx-profiles.py check < "$data/sdrs.json"

# 01-install.sh's openwebrx_apply (lib.sh) must recognise the container it
# would make as unchanged and leave it running, untouched (#116).
started=$(docker inspect -f '{{.State.StartedAt}}' openwebrx)
# shellcheck source=scripts/lib.sh
apply_log=$(source "$REPO/scripts/lib.sh" && openwebrx_apply "$data/compose.yml")
printf '%s\n' "$apply_log"
grep -q 'OpenWebRX+ unchanged' <<<"$apply_log"
[[ $(docker inspect -f '{{.State.StartedAt}}' openwebrx) == "$started" ]] \
  || { echo "openwebrx_apply restarted an unchanged container" >&2; exit 1; }
echo "OK: an unchanged OpenWebRX+ container is left running"

fixture "$("${compose[@]}" port openwebrx 8073)"
[[ $(docker inspect -f '{{.State.StartedAt}}' "$id") == "$started" ]] \
  || { echo "The container restarted during live removal" >&2; exit 1; }
echo "OK: the pinned server removed just the synthetic bridge device without restarting"
