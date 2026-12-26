#!/usr/bin/env bash
# CI only: make a job ride out outages of the outside services it pulls
# from (Debian and Ubuntu mirrors, Docker Hub). Every CI job runs it right
# after checkout, through .github/actions/harden; it needs root (sudo is used
# on a runner). Never run it on a real box: it rewrites apt's sources and
# Docker's daemon settings.
#
#   scripts/ci/harden.sh                apt retries + the apt-get wrapper
#   scripts/ci/harden.sh --docker       also pull Docker Hub images through
#                                       mirror.gcr.io (falls back to the Hub)
#   scripts/ci/harden.sh --use-fallback switch apt to the second mirror now
#                                       (the wrapper does this itself on the
#                                       third try, or at once when a mirror is
#                                       too slow; CI also uses it to prove the
#                                       fallback mirrors work)
#
# apt: Acquire::Retries for single files, and scripts/ci/apt-retry.sh as
# /usr/local/sbin/apt-get, which repeats a whole run that failed on a mirror
# or network error or was too slow (see its header). Fallback mirrors are
# other official hosts of the same signed archives, so apt's signature checks
# still apply:
#   archive.ubuntu.com, security.ubuntu.com -> azure.archive.ubuntu.com
#   azure.archive.ubuntu.com (runners)      -> archive.ubuntu.com
#   deb.debian.org, security.debian.org     -> cdn-aws.deb.debian.org
# ports.ubuntu.com (Ubuntu arm64) has no second host; it gets retries only.
# GitHub's own Ubuntu runners name no host in their sources but a list,
# "mirror+file:/etc/apt/apt-mirrors.txt": Azure's mirror first, then the main
# archive. apt leaves the first one only when it fails, so the switch moves it
# to the end of that list.
set -euo pipefail

# SDRBOX_APT_ETC points the fallback switch at a copy of /etc/apt (tests).
APT_ETC="${SDRBOX_APT_ETC:-/etc/apt}"
if [[ "$(id -u)" != 0 && -z "${SDRBOX_APT_ETC:-}" ]]; then exec sudo --preserve-env=GITHUB_ACTIONS "$0" "$@"; fi

HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
LIBDIR=/usr/local/lib/sdrbox-ci
DOCKER=0
FALLBACK=0
for a in "$@"; do
  case "$a" in
    --docker) DOCKER=1 ;;
    --use-fallback) FALLBACK=1 ;;
    *) echo "usage: $0 [--docker] [--use-fallback]" >&2; exit 2 ;;
  esac
done

# The mirror lists that the sources name ("mirror+file:/etc/apt/..."), if any.
mirror_lists() {
  local f
  while read -r f; do
    f="${f#mirror+file:}"
    f="$APT_ETC${f#/etc/apt}"
    [[ -f "$f" ]] && printf '%s\n' "$f"
  done < <(source_files | xargs -r grep -hoE 'mirror\+file:/etc/apt/[^] ]+' | sort -u)
  return 0
}

source_files() {
  local f
  for f in "$APT_ETC"/sources.list "$APT_ETC"/sources.list.d/*.list "$APT_ETC"/sources.list.d/*.sources; do
    [[ -f "$f" ]] && printf '%s\n' "$f"
  done
  return 0
}

use_fallback() {
  local marker="$APT_ETC/.sdrbox-ci-fallback" f
  [[ -e "$marker" ]] && { echo "apt already uses the fallback mirrors"; return 0; }
  while read -r f; do
    sed -i -E \
      -e 's#://azure\.archive\.ubuntu\.com/#://@SDRBOX_ARCHIVE@/#g' \
      -e 's#://(archive|security)\.ubuntu\.com/#://azure.archive.ubuntu.com/#g' \
      -e 's#://@SDRBOX_ARCHIVE@/#://archive.ubuntu.com/#g' \
      -e 's#://(deb|security)\.debian\.org/#://cdn-aws.deb.debian.org/#g' \
      "$f"
  done < <(source_files)
  while read -r f; do
    sed -i -E 's/^([^#]*[[:space:]]priority:)1([[:space:]]|$)/\199\2/' "$f"
  done < <(mirror_lists)
  touch "$marker"
  echo "apt now uses the fallback mirrors:"
  { source_files; mirror_lists; } | xargs -r grep -hoE 'https?://[^[:space:]]+([[:space:]]+priority:[0-9]+)?' | sort -u | sed 's/^/  /'
}

harden_apt() {
  command -v apt-get >/dev/null || return 0
  cat >/etc/apt/apt.conf.d/80sdrbox-ci-retries <<'EOF'
// CI only (scripts/ci/harden.sh): retry single downloads, time out stalls.
Acquire::Retries "5";
Acquire::http::Timeout "30";
Acquire::https::Timeout "30";
EOF
  install -d "$LIBDIR"
  install -m 0755 "$HERE/harden.sh" "$LIBDIR/harden.sh"
  install -m 0755 "$HERE/apt-retry.sh" /usr/local/sbin/apt-get
  hash -r
  echo "apt-get now retries mirror and network errors and leaves slow mirrors ($(command -v apt-get))"
}

harden_docker() {
  command -v docker >/dev/null || { echo "no Docker here; skipping the registry mirror"; return 0; }
  if [[ -e /.dockerenv ]]; then echo "inside a container; the runner's Docker is not ours to change"; return 0; fi
  local conf=/etc/docker/daemon.json tmp
  tmp="$(mktemp)"
  if [[ -s "$conf" ]]; then cp "$conf" "$tmp"; else echo '{}' >"$tmp"; fi
  jq '."registry-mirrors" = ((."registry-mirrors" // []) + ["https://mirror.gcr.io"] | unique)' "$tmp" >"$tmp.new"
  install -D -m 0644 "$tmp.new" "$conf"
  rm -f "$tmp" "$tmp.new"
  systemctl restart docker
  for _ in $(seq 30); do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info --format 'Docker Hub pulls go through: {{.RegistryConfig.Mirrors}}'
}

if ((FALLBACK)); then use_fallback; exit 0; fi
harden_apt
if ((DOCKER)); then harden_docker; fi
